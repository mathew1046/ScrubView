"""HTTP mutations on independent API workers, observed from a third PG connection."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from time import monotonic, sleep

import pytest
from sqlalchemy import text


def counts(observer):
    with observer.connect() as connection:
        return connection.exec_driver_sql("""
            SELECT (SELECT count(*) FROM sessions), (SELECT count(*) FROM case_events),
                   (SELECT count(*) FROM saved_references)
        """).one()


def conflict(response, revision, view):
    assert response.status_code == 409, response.text
    result = response.json()
    assert (result["status"], result["revision"], result["view"]) == ("conflict", revision, view)
    assert result["message"] and not result.get("evidence_id")


def test_durable_replay_precedes_revision_and_id_covers_the_entire_request(worker, observer, manifest):
    transcript = "Save this view with the note Keep Alpha’s pose!"
    manual = {"type": "SET_SLICE", "sop_instance_uid": manifest["slices"][1]["sop_instance_uid"]}
    with worker() as first:
        initial = first.begin()
        capture = first.command("capture", 0, transcript)
        move = first.action("move", 1, manual)
        assert capture.status_code == move.status_code == 200
        assert capture.json()["revision"] == 1 and capture.json()["evidence_id"]
        assert move.json()["revision"] == 2
        current = move.json()["view"]
        assert current != initial
        cookies = dict(first.cookies)

    with worker(cookies=cookies) as second:
        for retry, original in ((second.command("capture", 0, transcript), capture),
                                (second.action("move", 1, manual), move)):
            assert retry.status_code == 200 and retry.json() == original.json()
        # Change just one input field; even identical parsed actions are not
        # identical requests. A current-revision collision cannot be dismissed
        # simply because of the ordinary stale-revision check.
        for response in (
            second.command("capture", 0, transcript + "!"),
            second.command("capture", 2, transcript, rendered_revision=0),
            second.command("capture", 0, transcript, rendered_revision=1),
            second.action("move", 1, {"type": "SET_WINDOW", "preset_id": "wide"}),
            second.action("capture", 2, manual), second.command("move", 2, "Save this view"),
            second.command("new-but-stale", 1, "Show Beta"),
            second.command("render-behind", 2, "Save this view", rendered_revision=1),
            second.command("render-ahead", 2, "Save this view", rendered_revision=3),
        ):
            conflict(response, 2, current)
        state = second.state()
        assert (state["revision"], state["view"]) == (2, current)
        assert state["report"] == second.report()
        entry, = state["report"]["entries"]
        assert entry["evidence_id"] == capture.json()["evidence_id"]
    assert counts(observer) == (1, 2, 1)
    with observer.connect() as connection:
        row = connection.exec_driver_sql("""
            SELECT r.id, r.captured_revision, r.payload, r.note, e.request, e.action, e.outcome,
                   e.resulting_revision, e.request_hash
            FROM saved_references r JOIN case_events e ON (e.session_id, e.id) = (r.session_id, r.event_id)
            WHERE e.command_id = 'capture'
        """).mappings().one()
        assert str(row["id"]) == entry["evidence_id"]
        assert (row["captured_revision"], row["resulting_revision"]) == (0, 1)
        assert row["note"] == entry["note"] == "Keep Alpha’s pose!"
        assert row["request"]["transcript"] == transcript and row["request_hash"]
        assert row["action"]["type"] == "CAPTURE_VIEW"
        assert row["outcome"] == capture.json()
        assert row["payload"]["view"] == initial  # Including an explicit null selection.
        for key in ("series_uid", "frame_of_reference_uid"):
            assert row["payload"][key] == manifest[key]


def wait_for_two_lock_waiters(observer, app_name):
    # Read a fresh PG statistics snapshot on each iteration. A start barrier
    # alone can let both requests run serially and make a broken service pass.
    query = text("""
        SELECT count(*) FROM pg_stat_activity
        WHERE datname = current_database() AND application_name = :name AND wait_event_type = 'Lock'
    """)
    deadline = monotonic() + 8
    with observer.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        while monotonic() < deadline:
            if connection.scalar(query, {"name": app_name}) == 2:
                return
            sleep(0.02)
    pytest.fail("Both HTTP workers must reach the database concurrently while the session row is locked.")


@pytest.mark.parametrize("duplicate_id", [True, False], ids=["identical-captures", "distinct-captures"])
def test_concurrent_captures_commit_one_event_and_its_reference(worker, observer, postgres_url, duplicate_id):
    from app.parser import parse_command

    parsed = Barrier(3, timeout=10)
    resume = Event()

    def parse(transcript, case):
        action = parse_command(transcript, case)
        parsed.wait()
        assert resume.wait(12), "Timed out waiting to race capture commits"
        return action

    ids = ("save-a", "save-a" if duplicate_id else "save-b")
    with worker(parse=parse) as a, worker(parse=parse) as b, ThreadPoolExecutor(2) as threads:
        initial = a.begin()
        b.cookies.update(a.cookies)
        futures = [threads.submit(client.command, key, 0, f"Save this view with the note {key}")
                   for client, key in zip((a, b), ids, strict=True)]
        try:
            parsed.wait()  # Both have already parsed the same displayed revision.
            with observer.begin() as gate:
                gate.exec_driver_sql("SELECT id FROM sessions FOR UPDATE NOWAIT").scalar_one()
                resume.set()
                wait_for_two_lock_waiters(observer, postgres_url.query["application_name"])
                # Exiting releases both writers to race on PostgreSQL's row lock.
        finally:
            resume.set()
        responses = [future.result(timeout=12) for future in futures]
        if duplicate_id:
            assert [r.status_code for r in responses] == [200, 200]
            assert responses[0].json() == responses[1].json()
        else:
            assert sorted(r.status_code for r in responses) == [200, 409]
            conflict(next(r for r in responses if r.status_code == 409), 1, initial)
        winner = next(i for i, r in enumerate(responses) if r.status_code == 200)
        result = responses[winner].json()
        assert (result["status"], result["revision"], result["view"]) == ("applied", 1, initial)
        entry, = a.report()["entries"]
        assert (entry["evidence_id"], entry["note"]) == (result["evidence_id"], ids[winner])
        assert a.state() == b.state()
        assert a.state()["revision"] == 1
    assert counts(observer) == (1, 1, 1)


def test_slow_parse_holds_no_transaction_and_cannot_capture_a_later_revision(worker, observer, postgres_url, manifest):
    from app.parser import parse_command

    entered, resume = Event(), Event()

    def delayed(transcript, case):
        entered.set()
        assert resume.wait(12), "Timed out waiting for the other worker's move"
        return parse_command(transcript, case)

    with worker(parse=delayed) as saving, worker() as moving, ThreadPoolExecutor(1) as thread:
        initial = saving.begin()
        moving.cookies.update(saving.cookies)
        pending = thread.submit(saving.command, "in-flight", 0, "Save this view with the note Old screen")
        try:
            assert entered.wait(10), "Capture did not reach the parser"
            with observer.begin() as connection:
                # A lock-free read transaction left open during remote parsing is
                # also a bug. NOWAIT alone would not detect one.
                open_transactions = connection.execute(text("""
                    SELECT pid, state FROM pg_stat_activity WHERE datname = current_database()
                      AND application_name = :name AND xact_start IS NOT NULL
                """), {"name": postgres_url.query["application_name"]}).all()
                assert not open_transactions, open_transactions
                connection.exec_driver_sql("SELECT id FROM sessions FOR UPDATE NOWAIT").scalar_one()
            uid = manifest["slices"][-1]["sop_instance_uid"]
            moved = moving.action("move", 0, {"type": "SET_SLICE", "sop_instance_uid": uid})
            assert moved.status_code == 200 and moved.json()["revision"] == 1
            current = moved.json()["view"]
            assert current != initial and current["sop_instance_uid"] == uid
            assert not pending.done()
        finally:
            resume.set()
        conflict(pending.result(timeout=12), 1, current)
        state = saving.state()
        assert (state["revision"], state["view"], state["report"]) == (1, current, {"entries": []})
    assert counts(observer) == (1, 1, 0)


def test_failed_evidence_insert_rolls_back_view_event_and_idempotency_key(worker, observer):
    with worker(raise_server_exceptions=False) as client:
        client.begin()
        before = client.state()
        with observer.begin() as connection:
            connection.exec_driver_sql("ALTER TABLE saved_references ADD CONSTRAINT reject_test_evidence CHECK (false)")
        failure = client.command("save", 0, "Save this view")
        assert failure.status_code >= 500 or (failure.status_code == 200 and failure.json()["status"] == "unavailable")
        assert counts(observer) == (1, 0, 0)
        assert client.state() == before
        with observer.begin() as connection:
            connection.exec_driver_sql("ALTER TABLE saved_references DROP CONSTRAINT reject_test_evidence")
        retry = client.command("save", 0, "Save this view")
        assert retry.status_code == 200 and retry.json()["status"] == "applied"
        assert retry.json()["revision"] == 1 and retry.json()["evidence_id"]
        assert counts(observer) == (1, 1, 1)
