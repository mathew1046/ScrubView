import json
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from http.cookies import SimpleCookie
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient


def applied(response, revision):
    assert response.status_code == 200, response.text
    result = response.json()
    assert (result["status"], result["revision"]) == ("applied", revision), result
    assert result["message"]
    return result


def _restore_in_new_process(cookies, evidence_id, revision):
    # Spawn (not fork): neither the previous ASGI app nor its connection pool or
    # in-memory caches exist here. The fixture supplies the isolated DB/case env.
    from app.main import app

    with TestClient(app, base_url="https://scrubview.test") as restarted:
        restarted.cookies.update(cookies)
        state = restarted.get("/api/session")
        report = restarted.get("/api/session/report")
        state.raise_for_status()
        report.raise_for_status()
        restored = restarted.post("/api/session/view-actions", json={
            "command_id": "restore-after-restart", "expected_revision": revision, "rendered_revision": revision,
            "action": {"type": "OPEN_REFERENCE", "evidence_id": evidence_id},
        })
        return state.json(), report.json(), applied(restored, revision + 1)


def test_captured_ct_marker_and_full_camera_survive_process_restart(worker, manifest):
    note = "Alpha’s pose:  δύο planes — reviewed!"
    with worker() as original:
        initial = original.begin()
        alpha = applied(original.command("show", 0, "Show target Alpha"), 1)["view"]
        assert alpha["sop_instance_uid"] == manifest["slices"][1]["sop_instance_uid"]
        assert alpha["marker"] == {"id": "alpha", "lps_mm": [18.4, -50.4, 10]}
        assert alpha["camera"]["target"] == [18.4, 10, 50.4]
        orbit = applied(original.command("orbit", 1, "Rotate 30 degrees right"), 2)["view"]
        assert orbit["camera"]["target"] == alpha["camera"]["target"]
        assert orbit["camera"]["position"] != alpha["camera"]["position"]
        assert (orbit["sop_instance_uid"], orbit["marker"]) == (alpha["sop_instance_uid"], alpha["marker"])

        # Pan off the landmark and change fields that cannot be reconstructed from
        # the target ID. Keep the orbit position as part of the saved evidence.
        camera = {**orbit["camera"], "target": [22, 12, 47], "up": [0, 0, 1], "zoom": 1.6,
                  "fov_deg": 36, "visible_mesh_ids": ["alpha"]}
        posed = applied(original.action("pan", 2, {"type": "SET_CAMERA", "camera": camera}), 3)["view"]
        assert posed["camera"] == camera
        snapshot = applied(original.command("window", 3, "Use the wide window"), 4)["view"]
        assert snapshot["ct_voi"] == {"lower": -1024, "upper": 1024}
        capture = applied(original.command("save", 4, f"Add this view to the report with the note {note}"), 5)
        evidence_id = capture["evidence_id"]
        assert evidence_id and not capture.get("restored_evidence_id")
        assert capture["view"] == snapshot

        beta = applied(original.command("away", 5, "Show Beta"), 6)["view"]
        assert beta["sop_instance_uid"] != snapshot["sop_instance_uid"]
        assert beta["marker"]["id"] == "beta"
        applied(original.command("soft", 6, "Use the soft-tissue window"), 7)
        moved = applied(original.action("reset", 7, {"type": "SET_CAMERA", "camera": initial["camera"]}), 8)["view"]
        assert moved["ct_voi"] != snapshot["ct_voi"]
        cookies = dict(original.cookies)

    with ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn")) as process:
        state, report, restored = process.submit(_restore_in_new_process, cookies, evidence_id, 8).result(timeout=45)
    assert (state["revision"], state["view"], state["asset_revision"]) == (8, moved, manifest["asset_revision"])
    assert state["report"] == report
    entry, = report["entries"]
    assert (entry["evidence_id"], entry["note"]) == (evidence_id, note)
    assert datetime.fromisoformat(entry["created_at"]).utcoffset() is not None
    assert restored["view"] == snapshot
    assert restored["restored_evidence_id"] == evidence_id and not restored.get("evidence_id")
    with worker(cookies=cookies) as reload:
        assert (reload.state()["revision"], reload.state()["view"]) == (9, snapshot)
        assert reload.report() == report


def test_cookie_required_even_with_unknown_or_disclosed_session_id(client):
    for endpoint in ("/api/session", "/api/session/report"):
        assert client.get(endpoint).status_code == 404
    response = client.post("/api/demo-sessions")
    response.raise_for_status()
    session_id = response.json()["session_id"]
    token = SimpleCookie(response.headers["set-cookie"])["scrubview_session"]
    assert token["httponly"] and token["samesite"].lower() == "lax"
    assert isinstance(session_id, str) and session_id and session_id != token.value

    client.headers["X-ScrubView-Session"] = session_id
    client.cookies.clear()
    assert client.command("no-cookie", 0, "Save this view").status_code == 404
    # The public concurrency guard must not be usable as a bearer token.
    client.cookies.set("scrubview_session", session_id)
    assert client.get("/api/session").status_code == 404
    assert client.get("/api/session/report").status_code == 404


def test_session_owned_report_ids_and_ordered_numbered_restore(worker):
    with worker() as a, worker() as b:
        empty = a.begin()
        first = applied(a.command("shared-id", 0, "Save this view with the note First."), 1)["evidence_id"]
        alpha = applied(a.command("alpha", 1, "Show Alpha"), 2)["view"]
        second = applied(a.command("second", 2, "Save this view with the note Second."), 3)["evidence_id"]
        rows = a.report()["entries"]
        assert [(r["evidence_id"], r["note"]) for r in rows] == [(first, "First."), (second, "Second.")]
        assert a.state()["report"]["entries"] == rows
        for revision, number, key, expected in ((3, 1, first, empty), (4, 2, second, alpha)):
            restored = applied(a.command(f"open-{number}", revision, f"Open report entry {number}"), revision + 1)
            assert restored["view"] == expected
            assert restored["restored_evidence_id"] == key and not restored.get("evidence_id")
        assert a.report()["entries"] == rows

        b.begin()
        assert b.state()["report"] == b.report() == {"entries": []}
        own = applied(b.command("shared-id", 0, "Save this view with the note Only B."), 1)["evidence_id"]
        assert own not in {first, second}
        baseline = b.state()
        other = b.action("open-foreign", 1, {"type": "OPEN_REFERENCE", "evidence_id": first})
        assert other.status_code == 200 and other.json()["status"] == "clarify"
        assert b.state() == baseline
        assert [e["note"] for e in b.report()["entries"]] == ["Only B."]
        assert a.report()["entries"] == rows


def test_shared_cookie_stale_tab_guard_precedes_parsing_and_disclosure(worker, observer):
    from app.parser import parse_command

    parse = Mock(side_effect=parse_command)
    with worker(parse=parse) as old_tab, worker(parse=parse) as new_tab:
        old_id = old_tab.post("/api/demo-sessions").json()["session_id"]
        old_tab.headers["X-ScrubView-Session"] = old_id
        applied(old_tab.command("old-note", 0, "Save this view with the note Old tab."), 1)
        old_state = old_tab.state()
        # Both tabs share the browser's cookie. B starts another demo; A still
        # displays its old session ID and revision, which happens to equal B's.
        new_tab.cookies.update(old_tab.cookies)
        new_id = new_tab.post("/api/demo-sessions").json()["session_id"]
        assert new_id != old_id and new_tab.cookies != old_tab.cookies
        new_tab.headers["X-ScrubView-Session"] = new_id
        secret_note = "Visible only in the newly opened case."
        saved = applied(new_tab.command("new-note", 0, f"Save this view with the note {secret_note}"), 1)
        new_state = new_tab.state()
        old_tab.cookies.update(new_tab.cookies)
        parse.reset_mock()
        for denied in (
            old_tab.command("stale-tab", 1, "Save this view with the note Wrong recipient!"),
            old_tab.action("stale-pan", 1, {"type": "SET_CAMERA", "camera": old_state["view"]["camera"]}),
            old_tab.get("/api/session/report"),
        ):
            assert denied.status_code == 412, denied.text
            assert secret_note not in denied.text and saved["evidence_id"] not in denied.text
        parse.assert_not_called()
        assert new_tab.state() == new_state
        assert len(new_state["report"]["entries"]) == 1
        with observer.connect() as connection:
            assert connection.exec_driver_sql("SELECT count(*) FROM case_events").scalar_one() == 2
            assert connection.exec_driver_sql("SELECT count(*) FROM saved_references").scalar_one() == 2
        del old_tab.headers["X-ScrubView-Session"]
        assert old_tab.state() == new_state  # Cookie-only GET recovers the canonical session.


def test_manual_pick_tie_and_clamped_scroll_keep_the_original_lps(client, manifest):
    client.begin()
    point = [18.4, -50.4, 8.75]  # Midway between the 7.5 and 10 mm planes.
    picked = applied(client.action("pick", 0, {"type": "SELECT_POINT", "lps_mm": point}), 1)["view"]
    assert picked["sop_instance_uid"] == manifest["slices"][0]["sop_instance_uid"]
    assert picked["marker"] == {"id": "picked", "lps_mm": point}
    assert picked["camera"]["target"] == [18.4, 8.75, 50.4]
    stepped = applied(client.command("scroll", 1, "Go to the next three slices"), 2)["view"]
    assert stepped["sop_instance_uid"] == manifest["slices"][-1]["sop_instance_uid"]
    assert stepped["marker"] == picked["marker"]
    assert stepped["camera"] == picked["camera"]


def test_rejections_leave_the_view_revision_and_report_untouched(client):
    client.begin()
    before = client.state()
    for key, text, statuses in (
        ("ambiguous", "Show the target", {"clarify"}), ("unknown", "Show target Gamma", {"clarify", "unsupported"}),
        ("reference", "Open reference 9", {"clarify"}), ("unresolved", "Show it", {"clarify", "unsupported"}),
        ("unsupported", "Compute a chess opening", {"unsupported"}),
    ):
        response = client.command(key, 0, text)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["status"] in statuses and result["message"]
        if key == "ambiguous":
            assert all(name in result["message"] for name in ("Alpha", "Beta"))
        assert (result["revision"], result["view"]) == (0, before["view"])
    for key, action in (
        ("outside", {"type": "SELECT_POINT", "lps_mm": [800, -50.4, 10]}),
        ("missing-slice", {"type": "SET_SLICE", "sop_instance_uid": "1.2.3.789"}),
        ("unknown-mesh", {"type": "SET_CAMERA", "camera": {**before["view"]["camera"], "visible_mesh_ids": ["x"]}}),
    ):
        response = client.action(key, 0, action)
        assert response.status_code == 200 and response.json()["status"] == "unsupported"
        assert response.json()["view"] == before["view"]
    assert client.action("invalid", 0, {"type": "SELECT_POINT", "lps_mm": [1, 2]}).status_code == 422
    assert client.command("missing", 0, "").status_code == 422
    assert client.state() == before
    assert client.report() == {"entries": []}


def test_unavailable_model_outcomes_never_capture(worker, monkeypatch):
    from app import fallback

    monkeypatch.setenv("SCRUBVIEW_MODEL_ENABLED", "true")
    monkeypatch.setenv("OPENAI_API_KEY", "test-only")
    monkeypatch.setenv("SCRUBVIEW_MODEL", "test-only")
    # Substitute only the network boundary. The real command pipeline receives
    # a timeout, malformed Structured Output, and a completed refusal.
    refusal = SimpleNamespace(status="completed", error=None, output=[SimpleNamespace(
        type="message", status="completed", content=[SimpleNamespace(type="refusal")],
    )], output_parsed=None)
    parse = Mock(side_effect=[TimeoutError(), ValueError("invalid structured output"), refusal])
    sdk = SimpleNamespace(responses=SimpleNamespace(parse=parse), close=Mock())
    monkeypatch.setattr(fallback, "OpenAI", lambda **_: sdk)
    with worker() as browser:
        browser.begin()
        baseline = browser.state()
        for command_id in ("timeout", "malformed", "refused"):
            response = browser.command(command_id, 0, "Please bookmark this view")
            assert response.status_code == 200, response.text
            result = response.json()
            assert result["status"] == "unavailable" and result["message"]
            assert (result["view"], result["revision"]) == (baseline["view"], 0)
            assert not result.get("evidence_id")
        assert parse.call_count == 3
        assert browser.state() == baseline and browser.report() == {"entries": []}
        sdk.close.assert_not_called()
    sdk.close.assert_called_once_with()


@pytest.mark.parametrize(("changed", "diagnostic"), [
    ("asset_revision", "asset"), ("frame_of_reference_uid", "frame"), ("series_uid", "series"),
    ("sop_instance_uid", "slice"),
])
def test_incompatible_evidence_cannot_be_restored(worker, manifest, tmp_path, changed, diagnostic):
    with worker() as before:
        before.begin()
        alpha = applied(before.command("show", 0, "Show Alpha"), 1)["view"]
        key = applied(before.command("save", 1, "Save this view"), 2)["evidence_id"]
        moved = applied(before.command("away", 2, "Show Beta"), 3)["view"]
        report = before.report()
        cookies = dict(before.cookies)

    if changed == "sop_instance_uid":
        plane = next(s for s in manifest["slices"] if s["sop_instance_uid"] == alpha["sop_instance_uid"])
        plane[changed] = "2.25.987654321"
    else:
        manifest[changed] = "replacement" if changed == "asset_revision" else "2.25.987654321"
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with worker(directory=tmp_path, cookies=cookies) as after:
        rejected = after.action("restore", 3, {"type": "OPEN_REFERENCE", "evidence_id": key})
        assert rejected.status_code == 200, rejected.text
        result = rejected.json()
        assert result["status"] == "unsupported" and diagnostic in result["message"].lower()
        assert (result["revision"], result["view"]) == (3, moved)
        assert not result.get("restored_evidence_id")
        assert (after.state()["revision"], after.state()["view"]) == (3, moved)
        assert after.report() == report
