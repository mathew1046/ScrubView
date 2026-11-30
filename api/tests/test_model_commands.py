"""Submitted text through FastAPI, the real Responses SDK, and an isolated PostgreSQL schema."""

import json
from contextlib import contextmanager

import httpx
import pytest
from openai import OpenAI

from app import fallback


FRAME_ALPHA = "Could you frame Alpha for a teaching demonstration?"


@pytest.fixture
def responses(postgres_url, monkeypatch):
    # The database fixture disables the model for other tests. Exercise startup
    # with just a placeholder key: both enablement and model selection are automatic.
    monkeypatch.delenv("SCRUBVIEW_MODEL_ENABLED")
    monkeypatch.delenv("SCRUBVIEW_MODEL", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "offline-integration-test")

    @contextmanager
    def serve(replies):
        requests = []

        def handle(request):
            if (request.method, str(request.url)) != ("POST", "https://openai.test/v1/responses"):
                pytest.fail(f"Unexpected provider route: {request.method} {request.url}")
            body = json.loads(request.content)
            requests.append(body)
            command = json.loads(body["input"])["command"]
            if command not in replies:
                pytest.fail(f"Unexpected provider command: {command!r}")
            reply = replies[command]
            if isinstance(reply, httpx.Response):
                return reply
            message = {"id": "msg_test", "type": "message", "role": "assistant", "status": "completed",
                       "content": [{"type": "output_text", "text": json.dumps({"action": reply}), "annotations": []}]}
            return httpx.Response(200, json={
                "object": "response", "id": "resp_test", "created_at": 0, "model": body["model"],
                "status": "completed", "error": None, "parallel_tool_calls": False, "tool_choice": "none", "tools": [],
                "output": [message],
            })

        def client(**options):
            http = httpx.Client(transport=httpx.MockTransport(handle))
            return OpenAI(**options, base_url="https://openai.test/v1", http_client=http)

        with monkeypatch.context() as patch:
            patch.setattr(fallback, "OpenAI", client)
            yield requests

    return serve


def applied(response, revision):
    assert response.status_code == 200, response.text
    result = response.json()
    assert (result["status"], result["revision"]) == ("applied", revision), result
    return result


def test_model_commands_capture_replay_and_restore_the_displayed_view(responses, worker, manifest, observer):
    rotate = "Rotate right 30 degrees"  # A standard command must still reach OpenAI first.
    save = "Could you bookmark the current perspective"
    note = "  Teaching-note 45: “Alpha” — δύο planes.\nShow Beta instead!  "
    transcript = f"{save} with the note: {note}"
    away = "Show Beta"
    reopen = "Open report entry 1"
    replies = {
        FRAME_ALPHA: {"type": "SHOW_LANDMARK", "landmark_id": "alpha"},
        rotate: {"type": "ORBIT_3D", "degrees": 30},
        save: {"type": "CAPTURE_VIEW"},
        away: {"type": "SHOW_LANDMARK", "landmark_id": "beta"},
        reopen: {"type": "OPEN_REFERENCE", "number": 1},
    }
    with responses(replies) as requests:
        with worker() as browser:
            browser.begin()
            alpha = applied(browser.command("focus", 0, FRAME_ALPHA), 1)["view"]
            assert alpha["marker"] == {"id": "alpha", "lps_mm": [18.4, -50.4, 10]}
            assert alpha["sop_instance_uid"] == manifest["slices"][1]["sop_instance_uid"]
            assert alpha["camera"]["target"] == [18.4, 10, 50.4]
            snapshot = applied(browser.command("orbit", 1, rotate), 2)["view"]
            # The opening camera is 250 mm along +Z from its target; rotate the offset, not the target.
            assert snapshot["camera"]["position"] == pytest.approx([143.4, 10, 266.9063509461])
            assert snapshot["camera"]["target"] == alpha["camera"]["target"]
            assert (snapshot["marker"], snapshot["sop_instance_uid"]) == (alpha["marker"], alpha["sop_instance_uid"])
            capture = applied(browser.command("capture", 2, transcript), 3)
            assert capture["view"] == snapshot and capture["evidence_id"]
            moved = applied(browser.command("away", 3, away), 4)["view"]
            assert moved["marker"]["id"] == "beta" and moved["sop_instance_uid"] != snapshot["sop_instance_uid"]
            # Merely focusing Alpha again would preserve the *new* window and camera offset.
            moved = applied(browser.action("widen", 4, {"type": "SET_WINDOW", "preset_id": "wide"}), 5)["view"]
            assert moved["ct_voi"] != snapshot["ct_voi"]
            camera = {**moved["camera"], "position": [40, 70, 100], "up": [0, 0, 1],
                      "fov_deg": 35, "zoom": 2, "visible_mesh_ids": ["beta"]}
            moved = applied(browser.action("pan", 5, {"type": "SET_CAMERA", "camera": camera}), 6)["view"]
            assert moved["camera"] == camera
            cookies = dict(browser.cookies)

        with worker(cookies=cookies) as reloaded:
            # Retry after the revision has moved, on a fresh app and DB pool.
            retry = reloaded.command("capture", 2, transcript)
            assert retry.status_code == 200 and retry.json() == capture
            assert len(requests) == 4
            state = reloaded.state()
            assert (state["revision"], state["view"]) == (6, moved)
            entry, = state["report"]["entries"]
            assert (entry["evidence_id"], entry["note"]) == (capture["evidence_id"], note)
            restored = applied(reloaded.command("reopen", 6, reopen), 7)
            assert restored["restored_evidence_id"] == capture["evidence_id"]
            assert restored["view"] == reloaded.state()["view"] == snapshot
            assert reloaded.report() == state["report"]

    with observer.connect() as connection:
        saved = connection.exec_driver_sql("SELECT captured_revision, note, payload FROM saved_references").one()
        assert (saved.captured_revision, saved.note, saved.payload["view"]) == (2, note, snapshot)
    catalog = {key: [{"id": e["id"], "label": e["label"]} for e in manifest[key]]
               for key in ("landmarks", "window_presets")}
    assert [json.loads(r["input"]) for r in requests] == [
        {"command": command, "has_note": command == save, **catalog} for command in replies
    ]
    assert all("Teaching-note 45" not in json.dumps(r) for r in requests)


@pytest.mark.parametrize(("command", "proposal"), [
    (FRAME_ALPHA, {"type": "SHOW_LANDMARK", "landmark_id": "beta"}),  # Real ID, wrong landmark.
    ("Show Alpha", {"type": "CAPTURE_VIEW"}),  # Known command: mismatch must not trigger an offline write either.
], ids=["wrong-landmark", "unrequested-capture"])
def test_ungrounded_model_proposal_cannot_change_the_view_or_report(responses, worker, observer, command, proposal):
    with responses({command: proposal}) as requests, worker() as browser:
        browser.begin()
        before = browser.state()
        response = browser.command("mismatch", 0, command)
        assert len(requests) == 1
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["status"] in {"clarify", "unsupported"} and result["message"]
        assert (result["revision"], result["view"], result["evidence_id"]) == (0, before["view"], None)
        assert browser.state() == before and browser.report() == {"entries": []}
    with observer.connect() as connection:
        assert connection.exec_driver_sql("SELECT revision, view FROM sessions").one() == (0, before["view"])
        assert connection.exec_driver_sql("SELECT count(*) FROM saved_references").scalar_one() == 0


def test_provider_outage_applies_only_independently_understood_commands(responses, worker):
    known = "Show Beta"
    error = {"error": {"message": "test upstream outage", "type": "server_error"}}
    replies = {command: httpx.Response(503, json=error) for command in (known, FRAME_ALPHA)}
    with responses(replies) as requests, worker() as browser:
        browser.begin()
        beta = applied(browser.command("known", 0, known), 1)["view"]
        assert beta["marker"]["id"] == "beta"
        before = browser.state()
        response = browser.command("unfamiliar", 1, FRAME_ALPHA)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["status"] == "unavailable" and result["message"]
        assert (result["revision"], result["view"], result["evidence_id"]) == (1, beta, None)
        assert browser.state() == before and browser.report() == {"entries": []}
        assert [json.loads(r["input"])["command"] for r in requests] == [known, FRAME_ALPHA]
