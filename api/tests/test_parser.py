import pytest
from pydantic import TypeAdapter, ValidationError

from app.case import Case
from app.models import Manifest
from app.parser import (
    Capture, Clarify, OpenNumber, Orbit, ShowLandmark, SpokenAction, StepSlices, Unavailable,
    Unsupported, extract_note, fallback_eligible, normalize, parse_command,
)


@pytest.fixture
def case(manifest):
    return Case(Manifest.model_validate(manifest))


# Includes the distinct utterances from the PR1 browser corpus. Session-dependent
# results (selected landmark and existence of numbered entries) belong to the reducer.
# These labels specify the complete parser payload independently of its grammars.
@pytest.mark.parametrize(("transcript", "expected"), [
    ("Show the target", {"type": "SHOW_LANDMARK", "label": "target"}),
    ("Show target Alpha", {"type": "SHOW_LANDMARK", "label": "alpha"}),
    ("Find Beta", {"type": "SHOW_LANDMARK", "label": "beta"}),
    ("Jump to the target Alpha", {"type": "SHOW_LANDMARK", "label": "alpha"}),
    ("Find target Beta", {"type": "SHOW_LANDMARK", "label": "beta"}),
    ("Show Alpha", {"type": "SHOW_LANDMARK", "label": "alpha"}),
    ("Show Beta", {"type": "SHOW_LANDMARK", "label": "beta"}),
    ("Select the target beta?", {"type": "SHOW_LANDMARK", "label": "beta"}),
    ("  ALPHA!  ", {"type": "SHOW_LANDMARK", "label": "alpha"}),
    ("show it", {"type": "SHOW_LANDMARK", "label": "target"}),
    ("find the mark", {"type": "SHOW_LANDMARK", "label": "target"}),
    ("Next slice", {"type": "STEP_SLICES", "offset": 1}),
    ("Go to the next three slices", {"type": "STEP_SLICES", "offset": 3}),
    ("Previous two slices", {"type": "STEP_SLICES", "offset": -2}),
    ("Back one slice", {"type": "STEP_SLICES", "offset": -1}),
    ("Next 100 slices", {"type": "STEP_SLICES", "offset": 100}),
    ("Previous 100 slices", {"type": "STEP_SLICES", "offset": -100}),
    ("Previous slice", {"type": "STEP_SLICES", "offset": -1}),
    ("Go to next five slices", {"type": "STEP_SLICES", "offset": 5}),
    ("Previous ten slices", {"type": "STEP_SLICES", "offset": -10}),
    ("Go to the back ninety-nine slices", {"type": "STEP_SLICES", "offset": -99}),
    ("Rotate right 30 degrees", {"type": "ORBIT_3D", "degrees": 30}),
    ("Rotate 15 degrees left", {"type": "ORBIT_3D", "degrees": -15}),
    ("Rotate left 45 degrees", {"type": "ORBIT_3D", "degrees": -45}),
    ("Rotate 90 degrees right", {"type": "ORBIT_3D", "degrees": 90}),
    ("Rotate right 180 degrees", {"type": "ORBIT_3D", "degrees": 180}),
    ("Rotate one hundred eighty degrees left", {"type": "ORBIT_3D", "degrees": -180}),
    ("Rotate left one degree", {"type": "ORBIT_3D", "degrees": -1}),
    ("Use the wide window", {"type": "SET_WINDOW", "label": "wide"}),
    ("Use wide window", {"type": "SET_WINDOW", "label": "wide"}),
    ("Use soft-tissue window", {"type": "SET_WINDOW", "label": "soft-tissue"}),
    ("Use the soft tissue window", {"type": "SET_WINDOW", "label": "soft-tissue"}),
    ("Save this view", {"type": "CAPTURE_VIEW", "note": ""}),
    ("Save the current view!", {"type": "CAPTURE_VIEW", "note": ""}),
    ("Add this view to report", {"type": "CAPTURE_VIEW", "note": ""}),
    ("Add this view to the report with the note Alpha, reviewed!", {"type": "CAPTURE_VIEW", "note": "Alpha, reviewed!"}),
    ("Save this view with the note Beta.", {"type": "CAPTURE_VIEW", "note": "Beta."}),
    ("Save this view with note:OK?", {"type": "CAPTURE_VIEW", "note": "OK?"}),
    ("Open reference 1", {"type": "OPEN_REFERENCE", "number": 1}),
    ("Open reference 3", {"type": "OPEN_REFERENCE", "number": 3}),
    ("Restore report entry 2", {"type": "OPEN_REFERENCE", "number": 2}),
    ("Open saved reference 4", {"type": "OPEN_REFERENCE", "number": 4}),
    ("Restore saved report entry #12", {"type": "OPEN_REFERENCE", "number": 12}),
    ("Open reference nine", {"type": "OPEN_REFERENCE", "number": 9}),
    ("Find target Gamma", {"type": "CLARIFY", "message": "Choose a named target from this case."}),
    ("Use the unknown window", {"type": "CLARIFY", "message": "Choose a display preset from this case."}),
    ("Next 0 slices", {"type": "UNSUPPORTED", "message": "Choose a slice count between 1 and 100."}),
    ("Rotate right 0 degrees", {"type": "UNSUPPORTED", "message": "Choose a rotation between 1 and 180 degrees."}),
    ("Rotate left 181 degrees", {"type": "UNSUPPORTED", "message": "Choose a rotation between 1 and 180 degrees."}),
    ("Annotate this scan", {"type": "UNSUPPORTED", "message": "Try showing a named target, rotating right 30 degrees, or saving this view."}),
])
def test_labeled_commands(case, transcript, expected):
    assert parse_command(transcript, case).model_dump() == expected


@pytest.mark.parametrize("transcript", [
    "", "  ", "show", "jump to", "show Alpha Beta", "show Gamma", "show the the Alpha", "show -Alpha",
    "use tissue window", "use bone window", "use wide- window",
    "capture this image saying hello", "save the current view: no delimiter", "save this view with a note hello",
    "save this view with note:", "save this view with note   ", "save this view with the note!",
    "save this view with note one with the note two", "save this view with note:with note:two",
    "save this view with\x00note: hello",
    "show Alpha with the note save this view", "rotate right 15 degrees with note: keep",
    "next slice with note testing", "use wide window with note hello", "open reference 2 with note no",
    "please show Alpha then save this view", "show Alpha & Beta", "show Alpha or Beta", "show Alpha; save this view",
    "show Beta. Open reference 2", "rotate left 15 degrees and right 30 degrees", "if Alpha then show Beta",
    "don't show Alpha", "do not save the current view", "could you not bring Beta into view?",
    "next -3 slices", "previous - 2 slices", "back negative three slices", "Next 101 slices",
    "next two or three slices", "next one two slices", "next 1.5 slices", "next half a slice", "next Ⅳ slices",
    "rotate right -3 degrees", "rotate 90 degrees left right", "rotate left 30 degrees 15 degrees",
    "rotate threedegrees left", "rotate ninetydegreesright",
    "rotate left", "open report entry", "open reference 0", "open reference #−3", "open reference 2147483648",
    "open reference 1e2", "open reference " + "9" * 6000, "find target 18, -50, 10",
])
def test_ambiguous_unknown_or_malformed_is_terminal(case, transcript):
    result = parse_command(transcript, case)
    assert isinstance(result, (Unsupported, Clarify))
    assert not fallback_eligible(result)


def test_note_is_literal_and_not_another_instruction(case):
    note = '“ബീറ്റ: α, β?!”  e\u0301 / β.\nThen rotate left; or show Beta?\t  '
    for delimiter in (" with the note ", " WITH  NOTE: ", " with the note :"):
        transcript = "  Add this view to the report" + delimiter + note
        assert extract_note(transcript) == note
        assert parse_command(transcript, case) == Capture(note=note)
    assert extract_note("Save the current view") is None
    indented = "   indented.  \r\n"
    for delimiter in (" with note ", " with the note: ", " with note:\r\n"):
        transcript = "Save this view" + delimiter + indented
        assert extract_note(transcript) == indented
        assert parse_command(transcript, case) == Capture(note=indented)
    for invalid in ("with note: alone", "bookmark this view with note:", "save this view with note   \n",
                    "save this view with note first with the note second"):
        with pytest.raises(ValueError):
            extract_note(invalid)


def test_names_come_from_the_active_manifest(manifest):
    manifest["landmarks"][0].update(id="loc-32", label="Target Ibis")
    manifest["window_presets"][0].update(id="p-2", label="High contrast")
    other = Case(Manifest.model_validate(manifest))
    for name in ("LOC-32", "loc 32", "Ibis", "the Target IBIS"):
        assert parse_command(f"find {name}", other) == ShowLandmark(label="loc-32")
    for name in ("P-2", "p 2", "High-Contrast"):
        assert parse_command(f"use the {name} window", other).model_dump() == {"type": "SET_WINDOW", "label": "p-2"}
    for missing in ("show Alpha", "use soft tissue window", "find Ib", "use high window"):
        assert isinstance(parse_command(missing, other), Clarify)
    assert normalize("  HIGH-Tissue?  ") == "high tissue"


def test_sole_landmark_is_not_invented_for_malformed_context(manifest):
    manifest["landmarks"] = manifest["landmarks"][:1]
    case = Case(Manifest.model_validate(manifest))
    assert parse_command("show the target", case) == ShowLandmark(label="target")
    for text in ("the target", "the mark", "show target target", "show -target", "show target Gamma"):
        assert isinstance(parse_command(text, case), (Clarify, Unsupported))


def test_fallback_boundary_and_wire_tags(case):
    adapter = TypeAdapter(SpokenAction)
    paraphrase = parse_command("Would you bring Alpha into view?", case)
    assert isinstance(paraphrase, Unsupported) and fallback_eligible(paraphrase)
    assert paraphrase.model_dump()["type"] == "UNSUPPORTED"
    for action in (parse_command("next slice", case), parse_command("show Gamma", case),
                   Unsupported(message="Terminal"), Unavailable(message="Unavailable")):
        assert not fallback_eligible(action)
        assert adapter.validate_json(action.model_dump_json()) == action
    # Deserializing UNSUPPORTED cannot re-enable the fallback.
    assert not fallback_eligible(adapter.validate_json(paraphrase.model_dump_json()))
    for action, payload in ((StepSlices, {"offset": 0}), (StepSlices, {"offset": True}), (Orbit, {"degrees": "15"}),
                            (Orbit, {"degrees": -181}), (OpenNumber, {"number": 0}), (Capture, {"note": 2}),
                            (ShowLandmark, {"label": "alpha", "coordinates": [1, 2, 3]})):
        with pytest.raises(ValidationError):
            action(**payload)
