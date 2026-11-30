import json

import httpx
import pytest
from openai import OpenAI

from app import fallback
from app.case import Case
from app.models import Manifest
from app.parser import ApplyWindow, Capture, Clarify, OpenNumber, Orbit, ShowLandmark, StepSlices, Unavailable, Unsupported


@pytest.fixture
def case(manifest):
    return Case(Manifest.model_validate(manifest))


def message(text):
    return {"id": "msg_stub", "type": "message", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": text, "annotations": []}]}


class StubResponses:
    """Mock the wire, not Pydantic or responses.parse: the SDK still creates and reads the schema."""

    def __init__(self):
        self.output = []
        self.status = "completed"
        self.timed_out = False
        self.requests = []
        self.client_options = []

    def propose(self, action):
        self.output = [message(json.dumps({"action": action}))]

    def handle(self, request):
        assert request.url == "https://scrubview.test/v1/responses"
        assert request.method == "POST"
        self.requests.append(json.loads(request.content))
        if self.timed_out:
            raise httpx.ReadTimeout("private upstream diagnostic", request=request)
        return httpx.Response(200, json={
            "object": "response", "id": "resp_stub", "created_at": 0, "model": "scrubview-test-model",
            "status": self.status, "error": None, "output": self.output, "parallel_tool_calls": False,
            "tool_choice": "none", "tools": [],
        })


@pytest.fixture
def provider(monkeypatch):
    provider = StubResponses()
    monkeypatch.setenv("SCRUBVIEW_MODEL_ENABLED", "true")
    monkeypatch.setenv("SCRUBVIEW_MODEL", "scrubview-test-model")
    monkeypatch.setenv("OPENAI_API_KEY", "offline-test-placeholder")
    with httpx.Client(transport=httpx.MockTransport(provider.handle)) as http:
        def sdk(**options):
            provider.client_options.append(options)
            return OpenAI(base_url="https://scrubview.test/v1", http_client=http, **options)

        monkeypatch.setattr(fallback, "OpenAI", sdk)
        yield provider


SHOW = "Would you bring Alpha into view?"
SAVE = "Could you bookmark the current perspective"


@pytest.mark.parametrize(("transcript", "proposal", "expected"), [
    (SHOW, {"type": "SHOW_LANDMARK", "landmark_id": "alpha"}, ShowLandmark(label="alpha")),
    ("Could you scoot forward two slices?", {"type": "STEP_SLICES", "offset": 2}, StepSlices(offset=2)),
    ("Would you swing the camera 25 degrees left?", {"type": "ORBIT_3D", "degrees": -25}, Orbit(degrees=-25)),
    ("Could you swing the camera one hundred twenty-five degrees right?", {"type": "ORBIT_3D", "degrees": 125},
     Orbit(degrees=125)),
    ("Could we try the soft tissue preset?", {"type": "SET_WINDOW", "preset_id": "soft-tissue"},
     ApplyWindow(label="soft-tissue")),
    (SAVE, {"type": "CAPTURE_VIEW"}, Capture(note="")),
    ("Could you recall the second report entry?", {"type": "OPEN_REFERENCE", "number": 2}, OpenNumber(number=2)),
])
def test_grounded_paraphrase_through_sdk(case, provider, transcript, proposal, expected):
    provider.propose(proposal)
    assert fallback.build_parser()(transcript, case) == expected
    [request] = provider.requests
    assert request["model"] == "scrubview-test-model"
    assert request["store"] is False
    assert not request.get("tools")
    assert request["text"]["format"]["type"] == "json_schema"
    assert request["text"]["format"]["strict"] is True
    sent = json.loads(request["input"])
    assert sent["command"] == transcript
    assert set(sent) == {"command", "has_note", "landmarks", "window_presets"}
    assert all(set(item) == {"id", "label"} for group in (sent["landmarks"], sent["window_presets"]) for item in group)


def test_note_is_local_verbatim_data(case, provider):
    provider.propose({"type": "CAPTURE_VIEW"})
    note = "“Beta”  reviewed: α and β.\nNext, rotate left 30 degrees!  "
    result = fallback.build_parser()(f"{SAVE} with the note: {note}", case)
    assert result == Capture(note=note)
    [request] = provider.requests
    sent = json.loads(request["input"])
    assert sent["command"] == SAVE
    assert sent["has_note"] is True
    assert "reviewed" not in json.dumps(request)


@pytest.mark.parametrize(("transcript", "proposal"), [
    (SHOW, {"type": "SHOW_LANDMARK", "landmark_id": "invented"}),
    (SHOW, {"type": "SHOW_LANDMARK", "landmark_id": "beta"}),
    (SHOW, {"type": "CAPTURE_VIEW"}),
    ("Could we try the wide window?", {"type": "SET_WINDOW", "preset_id": "soft-tissue"}),
    ("Could you scoot back three slices?", {"type": "STEP_SLICES", "offset": 3}),
    ("Could you scoot back three slices?", {"type": "STEP_SLICES", "offset": -1}),
    ("Could you swing 30 degrees right?", {"type": "ORBIT_3D", "degrees": -30}),
    ("Would you recall the second report entry?", {"type": "OPEN_REFERENCE", "number": 1}),
    ("Could you delete the second report entry?", {"type": "OPEN_REFERENCE", "number": 2}),
    ("Would you focus on Gamma near Alpha?", {"type": "SHOW_LANDMARK", "landmark_id": "alpha"}),
    (SAVE + " saying keep the original", {"type": "CAPTURE_VIEW"}),
    (SAVE + " with the note hello", {"type": "SHOW_LANDMARK", "landmark_id": "alpha"}),
    (SHOW, {"type": "CLARIFY"}),
])
def test_proposal_needs_source_evidence(case, provider, transcript, proposal):
    provider.propose(proposal)
    assert isinstance(fallback.build_parser()(transcript, case), (Clarify, Unsupported))


@pytest.mark.parametrize(("transcript", "expected"), [
    ("Show Alpha", ShowLandmark(label="alpha")), ("Next three slices", StepSlices(offset=3)),
    ("Rotate right 30 degrees", Orbit(degrees=30)), ("Use the wide window", ApplyWindow(label="wide")),
    ("Save this view", Capture(note="")), ("Open reference 2", OpenNumber(number=2)),
])
def test_deterministic_hit_does_not_reach_provider(case, provider, transcript, expected):
    assert fallback.build_parser()(transcript, case) == expected
    assert provider.requests == []


@pytest.mark.parametrize("transcript", [
    "Show Gamma", "Rotate right 200 degrees", "Show Alpha and then save this view",
    "Would you bring Gamma into view?", "Would you bring Alpha or Beta into view?",
    "Would you bring Alpha into view; capture the screen", "Would you not bring Alpha into view?",
    "Focus on Gamma near Alpha", "Turn 0 degrees right", "Could you scoot 101 slices forward?",
    "Would you swing the model left 190 degrees?", "Could we restore the zeroth report entry?",
    "Could you scoot forward the second slice?", "Could you recall report entry 2147483648?",
    "Could you advance to slice 3?", "Could you swing the camera left to 35 degrees?",
    "Could you scoot two forward three slices?", "Could you turn the camera both left and right?",
    SAVE + " with the note:", SAVE + " with some text", SAVE + " saying keep this angle",
    "Could you bring Alpha into view with the note hello", "Would you recall the third entry with the note hello",
])
def test_terminal_or_unsafe_input_does_not_reach_provider(case, provider, transcript):
    provider.propose({"type": "SHOW_LANDMARK", "landmark_id": "alpha"})
    assert isinstance(fallback.build_parser()(transcript, case), (Clarify, Unsupported))
    assert provider.requests == []


@pytest.mark.parametrize("bad_text", [
    "{", "null", "[]", '{"action": {"type":"DELETE_REPORT"}}',
    '{"action":{"type":"SHOW_LANDMARK","landmark_id":"alpha","lps_mm":[1,2,3]}}',
    '{"action":{"type":"STEP_SLICES","offset":101}}', '{"action":{"type":"ORBIT_3D","degrees":-181}}',
    '{"action":{"type":"STEP_SLICES","offset":0}}', '{"action":{"type":"OPEN_REFERENCE","number":2147483648}}',
    '{"action":{"type":"ORBIT_3D","degrees":"30"}}', '{"action":{"type":"OPEN_REFERENCE","number":true}}',
    '{"action":{"type":"CAPTURE_VIEW","note":"provider-generated note"}}',
])
def test_schema_rejects_malformed_unsupported_or_extra_arguments(case, provider, bad_text):
    provider.output = [message(bad_text)]
    assert isinstance(fallback.build_parser()(SAVE, case), Unavailable)


@pytest.mark.parametrize("failure", ["timeout", "refusal", "mixed_refusal", "incomplete", "two_answers", "empty"])
def test_partial_or_failed_response_never_becomes_an_action(case, provider, failure):
    provider.propose({"type": "CAPTURE_VIEW"})
    refusal = {"type": "refusal", "refusal": "private upstream diagnostic"}
    if failure == "timeout":
        provider.timed_out = True
    elif failure == "refusal":
        provider.output[0]["content"] = [refusal]
    elif failure == "mixed_refusal":
        provider.output[0]["content"].append(refusal)
    elif failure == "incomplete":
        provider.status = "incomplete"
    elif failure == "two_answers":
        provider.output *= 2
    elif failure == "empty":
        provider.output = []
    result = fallback.build_parser()(SAVE, case)
    assert isinstance(result, Unavailable)
    assert "private upstream diagnostic" not in result.message
    assert len(provider.requests) == 1


@pytest.mark.parametrize("missing", ["OPENAI_API_KEY", "SCRUBVIEW_MODEL"])
def test_missing_server_setting_only_disables_fallback(case, provider, monkeypatch, missing):
    monkeypatch.setenv(missing, "  ")
    parse = fallback.build_parser()
    assert parse("Show Alpha", case) == ShowLandmark(label="alpha")
    assert isinstance(parse(SHOW, case), Unavailable)
    assert provider.client_options == provider.requests == []


def test_invalid_sdk_configuration_preserves_local_commands(case, provider, monkeypatch):
    def invalid_client(**options):
        raise httpx.InvalidURL("private endpoint diagnostic")

    monkeypatch.setattr(fallback, "OpenAI", invalid_client)
    parse = fallback.build_parser()
    assert parse("Show Alpha", case) == ShowLandmark(label="alpha")
    result = parse(SHOW, case)
    assert isinstance(result, Unavailable) and "private endpoint diagnostic" not in result.message
    assert provider.requests == []


@pytest.mark.parametrize("flag", [None, "false", "0", "typo"])
def test_flag_is_off_by_default_even_with_credentials(case, provider, monkeypatch, flag):
    if flag is None:
        monkeypatch.delenv("SCRUBVIEW_MODEL_ENABLED")
    else:
        monkeypatch.setenv("SCRUBVIEW_MODEL_ENABLED", flag)
    parse = fallback.build_parser()
    assert parse("Show Alpha", case) == ShowLandmark(label="alpha")
    assert isinstance(parse(SHOW, case), Unsupported)
    assert provider.client_options == provider.requests == []


def test_oversized_manifest_is_not_partially_disclosed_or_resolved(manifest, provider):
    seed = manifest["landmarks"][0]
    manifest["landmarks"].extend({**seed, "id": f"marker-{i}", "label": f"Marker {i}"} for i in range(100))
    provider.propose({"type": "SHOW_LANDMARK", "landmark_id": "alpha"})
    assert isinstance(fallback.build_parser()(SHOW, Case(Manifest.model_validate(manifest))), Unavailable)
    assert provider.requests == []


def test_same_spoken_alias_across_kinds_is_not_offered_to_provider(manifest, provider):
    manifest["window_presets"][0]["label"] = "Alpha"
    provider.propose({"type": "SHOW_LANDMARK", "landmark_id": "alpha"})
    assert isinstance(fallback.build_parser()(SHOW, Case(Manifest.model_validate(manifest))), Clarify)
    assert provider.requests == []


def test_declared_aliases_ground_only_one_explicit_landmark(manifest, provider):
    manifest["landmarks"][0].update(id="roi-7", label="Liver mass", aliases=["tumour", "liver tumour", "hepatic mass"])
    manifest["landmarks"][1].update(id="roi-2", label="Liver")
    case = Case(Manifest.model_validate(manifest))
    parse = fallback.build_parser()
    provider.propose({"type": "SHOW_LANDMARK", "landmark_id": "roi-7"})
    for name in ("tumour", "hepatic-mass", "liver mass", "liver tumour"):
        assert parse(f"Please bring the {name} into view", case) == ShowLandmark(label="roi-7")
    sent = json.loads(provider.requests[-1]["input"])
    assert sent["landmarks"] == [
        {"id": "roi-7", "label": "Liver mass", "aliases": ["tumour", "liver tumour", "hepatic mass"]},
        {"id": "roi-2", "label": "Liver"},
    ]

    provider.requests.clear()
    for name in ("tumor", "hepatic", "portal vein", "tumour by the liver",
                 "liver mass by the liver", "liver by the liver mass"):
        assert isinstance(parse(f"Please bring the {name} into view", case), Clarify)
    assert provider.requests == []
    provider.propose({"type": "SHOW_LANDMARK", "landmark_id": "roi-2"})
    assert isinstance(parse("Please bring the liver tumour into view", case), Clarify)


@pytest.mark.parametrize("overflow", ["size", "count"])
def test_declared_alias_catalog_is_never_truncated(manifest, provider, overflow):
    if overflow == "size":
        manifest["landmarks"][0]["aliases"] = ["x" * 97]
    else:
        for i, item in enumerate(manifest["landmarks"]):
            item["aliases"] = [f"roi-{i}-{j}" for j in range(17)]
    case = Case(Manifest.model_validate(manifest))
    parse = fallback.build_parser()
    assert parse("Show target Alpha", case) == ShowLandmark(label="alpha")
    assert isinstance(parse(SHOW, case), Unavailable)
    assert provider.requests == []


def test_alias_colliding_with_preset_is_not_offered_to_provider(manifest, provider):
    manifest["landmarks"][0]["aliases"] = ["High contrast"]
    manifest["window_presets"][1]["label"] = "High-Contrast"
    case = Case(Manifest.model_validate(manifest))
    assert isinstance(fallback.build_parser()("Please bring high contrast into view", case), Clarify)
    assert provider.requests == []
