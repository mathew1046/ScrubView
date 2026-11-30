import json

import httpx
import pytest
from openai import OpenAI

from app import fallback
from app.case import Case
from app.models import Manifest
from app.parser import (
    ApplyWindow, Capture, Clarify, OpenNumber, Orbit, ShowLandmark, StepSlices, Unavailable, Unsupported,
)
from app.reducer import reduce_view


DEFAULT_MODEL = "gpt-6-luna"
TEST_KEY = "offline-test-placeholder"
DIAGNOSTIC = "private upstream diagnostic"
PRIVATE_NOTE = "note-only-canary"
SHOW = "Would you bring Alpha into view?"
FRAME = "Could you frame Alpha for a teaching demonstration?"
SAVE = "Could you bookmark the current perspective"
ALPHA = {"type": "SHOW_LANDMARK", "landmark_id": "alpha"}
CAPTURE = {"type": "CAPTURE_VIEW"}
CLARIFY = {"type": "CLARIFY"}
PHANTOM_CATALOG = {
    "landmarks": [{"id": "alpha", "label": "Alpha"}, {"id": "beta", "label": "Beta"}],
    "window_presets": [{"id": "soft-tissue", "label": "Soft tissue"}, {"id": "wide", "label": "Wide"}],
}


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
        self.error = None
        self.http_status = 200
        self.transport_error = None
        self.requests = []
        self.client_options = []

    def propose(self, action):
        self.output = [message(json.dumps({"action": action}))]

    def handle(self, request):
        assert request.url == "https://scrubview.test/v1/responses"
        assert request.method == "POST"
        body = json.loads(request.content)
        self.requests.append(body)
        if self.transport_error:
            raise self.transport_error(DIAGNOSTIC, request=request)
        if self.http_status != 200:
            return httpx.Response(self.http_status, json={"error": self.error})
        return httpx.Response(200, json={
            "object": "response", "id": "resp_stub", "created_at": 0, "model": body["model"],
            "status": self.status, "error": self.error, "output": self.output, "parallel_tool_calls": False,
            "tool_choice": "none", "tools": [],
        })


@pytest.fixture
def provider(monkeypatch):
    provider = StubResponses()
    monkeypatch.delenv("SCRUBVIEW_MODEL_ENABLED", raising=False)
    monkeypatch.delenv("SCRUBVIEW_MODEL", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", TEST_KEY)
    with httpx.Client(transport=httpx.MockTransport(provider.handle)) as http:
        def sdk(**options):
            provider.client_options.append(options)
            return OpenAI(base_url="https://scrubview.test/v1", http_client=http, **options)

        monkeypatch.setattr(fallback, "OpenAI", sdk)
        yield provider


def assert_request(request, command, *, has_note=False, catalog=PHANTOM_CATALOG):
    assert json.loads(request["input"]) == {"command": command, "has_note": has_note, **catalog}
    assert request["store"] is False
    assert not request.get("tools") and not request.get("previous_response_id") and not request.get("conversation")
    fmt = request["text"]["format"]
    assert fmt["type"] == "json_schema" and fmt["strict"] is True
    assert fmt["schema"]["additionalProperties"] is False
    assert set(fmt["schema"]["properties"]) == {"action"}


@pytest.mark.parametrize(("transcript", "proposal", "expected"), [
    ("Show Alpha", ALPHA, ShowLandmark(label="alpha")),
    ("Next three slices", {"type": "STEP_SLICES", "offset": 3}, StepSlices(offset=3)),
    ("Previous slice", {"type": "STEP_SLICES", "offset": -1}, StepSlices(offset=-1)),
    ("Rotate right 30 degrees", {"type": "ORBIT_3D", "degrees": 30}, Orbit(degrees=30)),
    ("Use the wide window", {"type": "SET_WINDOW", "preset_id": "wide"}, ApplyWindow(label="wide")),
    ("Save this view", CAPTURE, Capture(note="")),
    ("Open reference 2", {"type": "OPEN_REFERENCE", "number": 2}, OpenNumber(number=2)),
    (SHOW, ALPHA, ShowLandmark(label="alpha")),
    (FRAME, ALPHA, ShowLandmark(label="alpha")),
    ("Could you scoot forward two slices?", {"type": "STEP_SLICES", "offset": 2}, StepSlices(offset=2)),
    ("Would you swing the camera 25 degrees left?", {"type": "ORBIT_3D", "degrees": -25}, Orbit(degrees=-25)),
    ("Could you swing the camera one hundred twenty-five degrees right?", {"type": "ORBIT_3D", "degrees": 125},
     Orbit(degrees=125)),
    ("Could we try the soft tissue preset?", {"type": "SET_WINDOW", "preset_id": "soft-tissue"},
     ApplyWindow(label="soft-tissue")),
    (SAVE, CAPTURE, Capture(note="")),
    ("Could you recall the second report entry?", {"type": "OPEN_REFERENCE", "number": 2}, OpenNumber(number=2)),
])
def test_key_alone_sends_canonical_commands_and_paraphrases_through_responses(case, provider, transcript, proposal, expected):
    provider.propose(proposal)
    assert fallback.build_parser()(transcript, case) == expected
    [request] = provider.requests
    assert request["model"] == DEFAULT_MODEL
    assert request["reasoning"]["effort"] == "none"
    assert_request(request, transcript)


@pytest.mark.parametrize("prefix", ["Save this view", SAVE])
def test_note_is_local_verbatim_data(case, provider, prefix):
    provider.propose(CAPTURE)
    note = f"  “Beta”  {PRIVATE_NOTE}: α and e\u0301.\r\nNext, rotate left 30 degrees!  "
    result = fallback.build_parser()(f"{prefix} with the note: {note}", case)
    assert result == Capture(note=note)
    [request] = provider.requests
    assert_request(request, prefix, has_note=True)
    assert PRIVATE_NOTE not in json.dumps(request)


@pytest.mark.parametrize(("transcript", "proposal"), [
    (SHOW, {"type": "SHOW_LANDMARK", "landmark_id": "invented"}),
    ("Show Alpha", {"type": "SHOW_LANDMARK", "landmark_id": "beta"}),
    ("Show it", ALPHA),  # No model may choose the current target on the reducer's behalf.
    ("Show Alpha", {"type": "SHOW_LANDMARK", "landmark_id": "target"}),
    (SHOW, CAPTURE),
    ("Could we try the wide window?", {"type": "SET_WINDOW", "preset_id": "soft-tissue"}),
    ("Could you scoot back three slices?", {"type": "STEP_SLICES", "offset": 3}),
    ("Could you scoot back three slices?", {"type": "STEP_SLICES", "offset": -1}),
    ("Could you swing 30 degrees right?", {"type": "ORBIT_3D", "degrees": -30}),
    ("Would you recall the second report entry?", {"type": "OPEN_REFERENCE", "number": 1}),
    ("Could you delete the second report entry?", {"type": "OPEN_REFERENCE", "number": 2}),
    ("Would you focus on Gamma near Alpha?", ALPHA),
    (SAVE + " with the note hello", ALPHA),
])
def test_proposal_needs_source_evidence(case, provider, transcript, proposal):
    provider.propose(proposal)
    assert isinstance(fallback.build_parser()(transcript, case), (Clarify, Unsupported))


def test_unrelated_request_cannot_change_a_selected_view_or_create_a_report_entry(case, provider):
    view = reduce_view(case, case.initial_view(), ShowLandmark(label="beta")).view
    provider.propose(CAPTURE)
    action = fallback.build_parser()("What is the weather tomorrow?", case)
    result = reduce_view(case, view, action)
    assert result.status in {"clarify", "unsupported"}
    assert result.view == view and result.capture_note is None


def test_model_can_clarify_the_same_canonical_command_on_its_next_submission(case, provider):
    parse = fallback.build_parser()
    provider.propose(CAPTURE)
    assert parse("Save this view", case) == Capture(note="")
    provider.propose(CLARIFY)
    assert isinstance(parse("Save this view", case), Clarify)
    assert [json.loads(r["input"])["command"] for r in provider.requests] == ["Save this view", "Save this view"]


def test_deictic_reference_keeps_selection_and_coordinates_local(case, provider):
    provider.propose({"type": "SHOW_LANDMARK", "landmark_id": "target"})
    contextual = fallback.build_parser()("Show the target", case)
    assert contextual == ShowLandmark(label="target")
    [request] = provider.requests
    assert_request(request, "Show the target")

    initial = case.initial_view()
    unresolved = reduce_view(case, initial, contextual)
    assert unresolved.status == "clarify" and unresolved.view == initial
    beta = reduce_view(case, initial, ShowLandmark(label="beta")).view
    focused = reduce_view(case, beta, contextual)
    assert focused.status == "applied" and focused.view.marker.id == "beta"


@pytest.mark.parametrize(("transcript", "proposal"), [
    ("Show Gamma", ALPHA), ("Would you bring Gamma into view?", ALPHA),
    ("Show Alpha and then save this view", CAPTURE), ("Would you bring Alpha or Beta into view?", ALPHA),
    ("Would you bring Alpha into view; capture the screen", ALPHA), ("Would you not bring Alpha into view?", ALPHA),
    ("Rotate right 200 degrees", {"type": "ORBIT_3D", "degrees": 180}),
    ("Turn 0 degrees right", {"type": "ORBIT_3D", "degrees": 1}),
    ("Would you swing the model left 190 degrees?", {"type": "ORBIT_3D", "degrees": -90}),
    ("Could you turn the camera both left and right?", {"type": "ORBIT_3D", "degrees": 30}),
    ("Could you swing the camera left to 35 degrees?", {"type": "ORBIT_3D", "degrees": -35}),
    ("Could you advance to slice 3?", {"type": "STEP_SLICES", "offset": 3}),
    ("Could you scoot forward the second slice?", {"type": "STEP_SLICES", "offset": 2}),
    ("Could you scoot two forward three slices?", {"type": "STEP_SLICES", "offset": 3}),
    ("Could you scoot 101 slices forward?", {"type": "STEP_SLICES", "offset": 100}),
    ("Next -3 slices", {"type": "STEP_SLICES", "offset": 3}),
    ("Could we restore the zeroth report entry?", {"type": "OPEN_REFERENCE", "number": 1}),
    ("Could you recall report entry 2147483648?", {"type": "OPEN_REFERENCE", "number": 2147483647}),
    (SAVE + " with the note:", CAPTURE),
    ("Could you bring Alpha into view with the note hello", ALPHA),
    ("Would you recall the third entry with the note hello", {"type": "OPEN_REFERENCE", "number": 3}),
])
def test_unsafe_or_ambiguous_command_never_applies_a_plausible_proposal(case, provider, transcript, proposal):
    provider.propose(proposal)
    assert isinstance(fallback.build_parser()(transcript, case), (Clarify, Unsupported))


@pytest.mark.parametrize("suffix", [" saying ", " with some text ", " with a note ", " with note: first with note: "])
def test_implied_or_malformed_note_is_not_disclosed_or_captured(case, provider, suffix):
    provider.propose(CAPTURE)
    result = fallback.build_parser()(SAVE + suffix + PRIVATE_NOTE, case)
    assert isinstance(result, (Clarify, Unsupported))
    assert all(PRIVATE_NOTE not in json.dumps(r) for r in provider.requests)


@pytest.mark.parametrize("bad_text", [
    "{", "null", "[]", '{"action": {"type":"DELETE_REPORT"}}',
    '{"action":{"type":"SHOW_LANDMARK"}}', '{"action":{"type":"CAPTURE_VIEW"},"other":{}}',
    '{"action":{"type":"SHOW_LANDMARK","landmark_id":"alpha","lps_mm":[1,2,3]}}',
    '{"action":{"type":"STEP_SLICES","offset":101}}', '{"action":{"type":"ORBIT_3D","degrees":-181}}',
    '{"action":{"type":"STEP_SLICES","offset":0}}', '{"action":{"type":"OPEN_REFERENCE","number":2147483648}}',
    '{"action":{"type":"ORBIT_3D","degrees":"30"}}', '{"action":{"type":"OPEN_REFERENCE","number":true}}',
    '{"action":{"type":"CAPTURE_VIEW","note":"provider-generated note"}}',
])
def test_schema_rejects_malformed_unsupported_or_extra_arguments(case, provider, bad_text):
    provider.output = [message(bad_text)]
    assert isinstance(fallback.build_parser()("Save this view", case), Unavailable)
    assert len(provider.requests) == 1


@pytest.mark.parametrize("failure", [
    "refusal", "mixed_refusal", "incomplete", "partial_message", "two_answers", "two_texts", "empty",
    "invalid_prompt", "server_error_with_output", "http_rejection", 401, 403, 404,
    # The SDK may warn while deserializing this deliberately invalid role.
    pytest.param("user_role", marks=pytest.mark.filterwarnings(r"ignore:Pydantic serializer warnings:UserWarning:pydantic\.main")),
])
def test_non_operational_failure_never_runs_even_a_known_command(case, provider, failure):
    provider.propose(CAPTURE)
    refusal = {"type": "refusal", "refusal": DIAGNOSTIC}
    access_errors = {401: "invalid_api_key", 403: "insufficient_permissions", 404: "model_not_found"}
    if failure in access_errors:
        provider.http_status, provider.error = failure, {"code": access_errors[failure], "message": DIAGNOSTIC}
    elif failure == "refusal":
        provider.output[0]["content"] = [refusal]
    elif failure == "mixed_refusal":
        provider.output[0]["content"].append(refusal)
    elif failure == "incomplete":
        provider.status = "incomplete"
    elif failure == "partial_message":
        provider.output[0]["status"] = "incomplete"
    elif failure == "user_role":
        provider.output[0]["role"] = "user"
    elif failure == "two_answers":
        provider.output *= 2
    elif failure == "two_texts":
        provider.output[0]["content"] *= 2
    elif failure == "empty":
        provider.output = []
    elif failure == "invalid_prompt":
        provider.status, provider.error, provider.output = "failed", {"code": "invalid_prompt", "message": DIAGNOSTIC}, []
    elif failure == "server_error_with_output":
        provider.status, provider.error = "failed", {"code": "server_error", "message": DIAGNOSTIC}
    elif failure == "http_rejection":
        provider.http_status, provider.error = 400, {"code": "content_policy_violation", "message": DIAGNOSTIC}
    result = fallback.build_parser()("Save this view", case)
    assert isinstance(result, Unavailable)
    assert DIAGNOSTIC not in result.message
    if failure in access_errors:
        assert access_errors[failure] not in result.message
        assert any(hint in result.message.casefold() for hint in ("setting", "configur", "credential", "key", "model"))
    assert len(provider.requests) == 1


@pytest.mark.parametrize("outage", ["timeout", "connection", "http_429", "http_503", "failed_server_error"])
def test_operational_failure_uses_only_the_independent_local_grammar(case, provider, outage):
    if outage == "timeout":
        provider.transport_error = httpx.ReadTimeout
    elif outage == "connection":
        provider.transport_error = httpx.ConnectError
    elif outage == "http_429":
        provider.http_status, provider.error = 429, {"code": "rate_limit_exceeded", "message": DIAGNOSTIC}
    elif outage == "http_503":
        provider.http_status, provider.error = 503, {"code": "server_error", "message": DIAGNOSTIC}
    else:
        provider.status, provider.error = "failed", {"code": "server_error", "message": DIAGNOSTIC}

    parse = fallback.build_parser()
    # Same model outage: a known phrase can still save its exact local note;
    # an equally clear paraphrase has no independent deterministic authorization.
    assert parse(f"Save this view with note: {PRIVATE_NOTE}", case) == Capture(note=PRIVATE_NOTE)
    result = parse(SAVE, case)
    assert isinstance(result, (Unavailable, Unsupported)) and DIAGNOSTIC not in result.message
    known, unknown = provider.requests
    assert_request(known, "Save this view", has_note=True)
    assert_request(unknown, SAVE)
    assert PRIVATE_NOTE not in json.dumps(provider.requests)

    assert isinstance(parse("Show Gamma", case), Clarify)
    assert isinstance(parse("Rotate right 300 degrees", case), (Unsupported, Clarify))


@pytest.mark.parametrize(("flag", "key"), [
    (None, None), ("auto", "   "), ("true", None), ("false", TEST_KEY), ("0", TEST_KEY), ("typo", TEST_KEY),
])
def test_unconfigured_or_disabled_uses_only_the_deterministic_parser(case, provider, monkeypatch, flag, key):
    if flag is not None:
        monkeypatch.setenv("SCRUBVIEW_MODEL_ENABLED", flag)
    if key is None:
        monkeypatch.delenv("OPENAI_API_KEY")
    else:
        monkeypatch.setenv("OPENAI_API_KEY", key)
    parse = fallback.build_parser()
    assert parse("Show Alpha", case) == ShowLandmark(label="alpha")
    assert isinstance(parse(SHOW, case), Unsupported)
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


@pytest.mark.parametrize(("flag", "setting", "model"), [
    ("auto", "  ", DEFAULT_MODEL), ("true", "scrubview-test-model", "scrubview-test-model"),
])
def test_startup_constructs_one_sdk_client_and_snapshots_settings(case, provider, monkeypatch, flag, setting, model):
    monkeypatch.setenv("SCRUBVIEW_MODEL_ENABLED", flag)
    monkeypatch.setenv("SCRUBVIEW_MODEL", setting)
    parse = fallback.build_parser()
    [options] = provider.client_options
    assert options["api_key"] == TEST_KEY and options["max_retries"] == 0
    assert provider.requests == []
    monkeypatch.setenv("SCRUBVIEW_MODEL_ENABLED", "false")
    monkeypatch.setenv("SCRUBVIEW_MODEL", "changed-after-startup")
    provider.propose(ALPHA)
    for text in ("Show Alpha", FRAME):
        assert parse(text, case) == ShowLandmark(label="alpha")
    assert len(provider.client_options) == 1
    assert [r["model"] for r in provider.requests] == [model, model]
    for request in provider.requests:
        if model == DEFAULT_MODEL:
            assert request["reasoning"]["effort"] == "none"
        else:
            assert "reasoning" not in request


def test_one_parser_discloses_and_resolves_only_the_current_cases_catalog(case, manifest, provider):
    parse = fallback.build_parser()
    beta = {"type": "SHOW_LANDMARK", "landmark_id": "beta"}
    provider.propose(beta)
    assert parse("Show Beta", case) == ShowLandmark(label="beta")
    [first] = provider.requests
    assert_request(first, "Show Beta")

    manifest["case_id"] = "active-case-canary"
    manifest["landmarks"] = [{**manifest["landmarks"][0], "aliases": ["First focus"]}]
    manifest["window_presets"] = manifest["window_presets"][:1]
    subset = Case(Manifest.model_validate(manifest))
    provider.propose(ALPHA)
    assert parse("Show First focus", subset) == ShowLandmark(label="alpha")
    _, current = provider.requests
    assert_request(current, "Show First focus", catalog={
        "landmarks": [{"id": "alpha", "label": "Alpha", "aliases": ["First focus"]}],
        "window_presets": [{"id": "soft-tissue", "label": "Soft tissue"}],
    })
    # Check the whole body, including instructions and metadata, for private case data.
    wire = json.dumps(current)
    for value in (manifest["case_id"], manifest["asset_revision"], manifest["series_uid"],
                  manifest["study_uid"], manifest["frame_of_reference_uid"], manifest["slices"][0]["sop_instance_uid"],
                  manifest["slices"][0]["url"], manifest["meshes"][0]["url"], str(manifest["landmarks"][0]["lps_mm"][0])):
        assert value not in wire

    for transcript, proposal in (("Show Beta", beta), ("Use the wide window", {"type": "SET_WINDOW", "preset_id": "wide"})):
        provider.propose(proposal)  # Valid in the previous case only.
        assert isinstance(parse(transcript, subset), (Clarify, Unsupported))


def test_oversized_catalog_stays_local_and_includes_its_last_landmark(manifest, provider):
    seed = manifest["landmarks"][0]
    manifest["landmarks"].extend({**seed, "id": f"marker-{i}", "label": f"Marker {i}"} for i in range(100))
    case = Case(Manifest.model_validate(manifest))
    parse = fallback.build_parser()
    assert parse("Show Marker 99", case) == ShowLandmark(label="marker-99")
    assert isinstance(parse(SHOW, case), Unavailable)
    assert provider.requests == []


def test_same_spoken_alias_across_kinds_cannot_select_one(manifest, provider):
    manifest["window_presets"][0]["label"] = "Alpha"
    provider.propose({"type": "SHOW_LANDMARK", "landmark_id": "alpha"})
    assert isinstance(fallback.build_parser()(SHOW, Case(Manifest.model_validate(manifest))), Clarify)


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

    for name in ("tumor", "hepatic", "portal vein", "tumour by the liver",
                 "liver mass by the liver", "liver by the liver mass"):
        assert isinstance(parse(f"Please bring the {name} into view", case), Clarify)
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


def test_alias_colliding_with_preset_cannot_select_one(manifest, provider):
    manifest["landmarks"][0]["aliases"] = ["High contrast"]
    manifest["window_presets"][1]["label"] = "High-Contrast"
    case = Case(Manifest.model_validate(manifest))
    provider.propose(ALPHA)
    assert isinstance(fallback.build_parser()("Please bring high contrast into view", case), Clarify)
