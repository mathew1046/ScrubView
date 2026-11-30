import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


CASE = "X-ScrubView-Case"
SESSION = "X-ScrubView-Session"
SLUGS = ("kidney", "liver", "chest", "demo-001")


@pytest.fixture
def case_root(tmp_path, manifest):
    # Each alternate has a target only its own parser/reducer can resolve. The
    # regression case keeps the original three-plane manifest and Alpha/Beta.
    for slug in SLUGS:
        data = manifest if slug == "demo-001" else {
            **manifest, "case_id": slug, "asset_revision": f"{slug}-v1",
            "landmarks": [{**manifest["landmarks"][0], "id": f"{slug}-focus", "label": f"{slug} focus"}],
        }
        directory = tmp_path / slug
        directory.mkdir()
        (directory / "manifest.json").write_text(json.dumps(data), encoding="utf-8")
    return tmp_path


@pytest.fixture
def cases(worker, monkeypatch, case_root):
    monkeypatch.delenv("SCRUBVIEW_CASE_DIR")
    monkeypatch.setenv("SCRUBVIEW_CASES_DIR", str(case_root))
    with worker(directory=None) as browser:
        yield browser


def test_switching_cases_preserves_each_view_cookie_and_report(cases):
    states = {}
    for slug in SLUGS:
        if slug != "kidney":
            cases.headers[CASE] = slug
        assert cases.get("/api/session").status_code == 404
        assert cases.begin()["case_id"] == slug
        cases.headers[CASE] = slug  # Explicit kidney resumes the no-header session.
        target = "alpha" if slug == "demo-001" else f"{slug}-focus"
        focused = cases.command("focus", 0, f"Show {target}")
        focused.raise_for_status()
        assert focused.json()["view"]["marker"]["id"] == target

        saved = cases.command("save", 1, f"Save this view with the note {slug} only.")
        saved.raise_for_status()
        evidence_id = saved.json()["evidence_id"]
        restored = cases.action("open", 2, {"type": "OPEN_REFERENCE", "evidence_id": evidence_id})
        restored.raise_for_status()
        assert restored.json()["restored_evidence_id"] == evidence_id
        states[slug] = cases.state()
        assert states[slug]["revision"] == 3 and states[slug]["view"] == focused.json()["view"]
        entry, = states[slug]["report"]["entries"]
        assert (entry["note"], entry["evidence_id"]) == (f"{slug} only.", evidence_id)

    assert set(cases.cookies) == {
        "scrubview_session_kidney", "scrubview_session_liver", "scrubview_session_chest", "scrubview_session",
    }
    assert len({state["session_id"] for state in states.values()}) == len(SLUGS)
    for slug, state in states.items():
        cases.headers[CASE] = slug
        cases.headers[SESSION] = state["session_id"]
        assert cases.state() == state and cases.report() == state["report"]

    del cases.headers[CASE]
    cases.headers[SESSION] = states["kidney"]["session_id"]
    assert cases.report() == states["kidney"]["report"]
    liver_entry, = states["liver"]["report"]["entries"]
    foreign = cases.action("foreign", 3, {"type": "OPEN_REFERENCE", "evidence_id": liver_entry["evidence_id"]})
    foreign.raise_for_status()
    assert foreign.json()["status"] == "clarify" and cases.state() == states["kidney"]


def test_new_hidden_demo_replaces_only_that_cases_session(cases):
    cases.begin()
    kidney = cases.state()
    cases.headers[CASE] = "chest"
    cases.begin()
    chest = cases.state()
    cookies = dict(cases.cookies)
    cases.begin()
    assert cases.cookies["scrubview_session_kidney"] == cookies["scrubview_session_kidney"]
    assert cases.cookies["scrubview_session_chest"] != cookies["scrubview_session_chest"]
    cases.headers[SESSION] = chest["session_id"]
    assert cases.get("/api/session/report").status_code == 412
    assert cases.command("stale", 0, "Save this view").status_code == 412
    assert cases.action("pan", 0, {"type": "SET_CAMERA", "camera": chest["view"]["camera"]}).status_code == 412
    assert cases.state()["session_id"] != chest["session_id"]
    del cases.headers[CASE]
    cases.headers[SESSION] = kidney["session_id"]
    assert cases.state() == kidney and cases.report() == kidney["report"]


def test_legacy_phantom_report_survives_creating_default_kidney(cases, worker):
    with worker() as legacy:
        legacy.begin()
        saved = legacy.command("save", 0, "Save this view with the note Legacy phantom.")
        saved.raise_for_status()
        original = legacy.state()
        cases.cookies.update(legacy.cookies)

    assert set(cases.cookies) == {"scrubview_session"}
    assert cases.get("/api/session").status_code == 404
    assert cases.begin()["case_id"] == "kidney"
    kidney = cases.state()
    assert kidney["report"] == {"entries": []}

    cases.headers[CASE] = "demo-001"
    cases.headers[SESSION] = original["session_id"]
    assert cases.state() == original and cases.report() == original["report"]
    restored = cases.command("restore", 1, "Open report entry 1")
    restored.raise_for_status()
    assert restored.json()["restored_evidence_id"] == saved.json()["evidence_id"]
    del cases.headers[CASE]
    assert cases.state() == kidney


@pytest.mark.parametrize("change_owner", [
    "UPDATE sessions SET case_id = 'liver'",
    "UPDATE sessions SET view = view || '{\"case_id\":\"liver\"}'::jsonb",
], ids=["session-row", "stored-view"])
def test_mismatched_case_cannot_disclose_report_mutate_or_replay(cases, observer, change_owner):
    cases.begin()
    capture = cases.command("capture", 0, "Save this view")
    capture.raise_for_status()
    with observer.begin() as connection:
        connection.exec_driver_sql(change_owner)
    assert cases.get("/api/session").status_code == 404
    cases.headers[SESSION] = capture.json()["session_id"]
    assert cases.get("/api/session/report").status_code == 404
    assert cases.command("capture", 0, "Save this view").status_code == 404
    assert cases.action("new", 1, {"type": "SET_WINDOW", "preset_id": "wide"}).status_code == 404
    with observer.connect() as connection:
        assert connection.exec_driver_sql("SELECT count(*) FROM case_events").scalar_one() == 1


def test_unknown_and_ambiguous_selectors_rejected_before_manifest_lookup(case_root, observer, monkeypatch):
    from app.main import create_app

    # An extra directory, even with a valid manifest, isn't a registered case.
    extra = case_root / "unlisted"
    extra.mkdir()
    (extra / "manifest.json").write_bytes((case_root / "kidney" / "manifest.json").read_bytes())
    with TestClient(create_app(case_root=case_root, engine=observer)) as client:
        monkeypatch.setattr(Path, "read_bytes", lambda _: pytest.fail("Invalid selector triggered a manifest read"))
        for headers in (
            {CASE: "unlisted"}, {CASE: "kidney/../liver"}, {CASE: "../demo-001"}, {CASE: "KIDNEY"}, {CASE: ""},
            [(CASE, "kidney"), (CASE, "liver")],
        ):
            body = {"command_id": "unused", "expected_revision": 0, "rendered_revision": 0}
            for response in (
                client.post("/api/demo-sessions", headers=headers), client.get("/api/session", headers=headers),
                client.get("/api/session/report", headers=headers),
                client.post("/api/session/commands", headers=headers, json={**body, "transcript": "Save this view"}),
                client.post("/api/session/view-actions", headers=headers, json={
                    **body, "action": {"type": "SET_WINDOW", "preset_id": "wide"},
                }),
            ):
                assert response.status_code == 400 and "set-cookie" not in response.headers
    with observer.connect() as connection:
        assert connection.exec_driver_sql("SELECT count(*) FROM sessions").scalar_one() == 0


def test_single_case_env_override_keeps_generic_cookie(worker, case_root, monkeypatch):
    monkeypatch.setenv("SCRUBVIEW_CASES_DIR", str(case_root))
    monkeypatch.setenv("SCRUBVIEW_CASE_DIR", str(case_root / "liver"))
    with worker(directory=None) as browser:
        assert browser.begin()["case_id"] == "liver"
        assert set(browser.cookies) == {"scrubview_session"}
        browser.headers[CASE] = "liver"
        assert browser.state()["view"]["case_id"] == "liver"
        browser.headers[CASE] = "kidney"
        assert browser.post("/api/demo-sessions").status_code == 400
