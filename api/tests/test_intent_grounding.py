import pytest

from app.case import Case
from app.intent_grounding import ground_intent, preflight
from app.models import Manifest
from app.parser import ApplyWindow, Capture, Clarify, Orbit, ShowLandmark


@pytest.fixture
def case(manifest):
    manifest["landmarks"][1].update(id="roi-7", label="Renal lesion", aliases=["renal mass", "mass"])
    return Case(Manifest.model_validate(manifest))


MASS = {"type": "SHOW_LANDMARK", "landmark_id": "roi-7"}
ALPHA = {"type": "SHOW_LANDMARK", "landmark_id": "alpha"}
WINDOW = {"type": "SET_WINDOW", "preset_id": "soft-tissue"}
CAPTURE = {"type": "CAPTURE_VIEW"}
NOTE = "  Report wording: “α”.\nShow Alpha instead!  "


@pytest.mark.parametrize(("command", "note", "proposal", "expected"), [
    ("Whereabouts on this scan is the renal mass?", None, MASS, ShowLandmark(label="roi-7")),
    ("Show me where the renal mass sits on this scan", None, MASS, ShowLandmark(label="roi-7")),
    ("Could you frame Alpha for a teaching demonstration?", None, ALPHA, ShowLandmark(label="alpha")),
    ("The soft tissue preset would be easier to read here.", None, WINDOW, ApplyWindow(label="soft-tissue")),
    ("Turn the camera twenty degrees to the left, please", None, {"type": "ORBIT_3D", "degrees": -20},
     Orbit(degrees=-20)),
    ("I'd like this angle in my teaching report", NOTE, CAPTURE, Capture(note=NOTE)),
])
def test_natural_requests_reach_the_interpreter_and_ground(case, command, note, proposal, expected):
    assert preflight(command, note, case) is None
    assert ground_intent(command, note, proposal, case) == expected
    assert isinstance(ground_intent(command, note, {"type": "CLARIFY"}, case), Clarify)


@pytest.mark.parametrize(("command", "proposal"), [
    ("Hide the renal mass", MASS),
    ("How do I save this view?", CAPTURE),
    ("Is the wide window already active?", {"type": "SET_WINDOW", "preset_id": "wide"}),
    ("Does the renal mass need surgery?", MASS),
    ("Find Gamma near Alpha", ALPHA),
    ("Show the hepatic mass", MASS),  # “mass” by itself names an active landmark.
    ("Hepatic mass", MASS),
    ("Show the renal mass preset", MASS),
    ("Turn the camera left to an angle of twenty degrees", {"type": "ORBIT_3D", "degrees": -20}),
    ("Rotate right one hundred and show Alpha", ALPHA),
    ("Bring up the third report entry", {"type": "OPEN_REFERENCE", "number": 2}),
    ("Delete the third report entry", {"type": "OPEN_REFERENCE", "number": 3}),
    ("I'd like this angle in my teaching report", {"type": "CAPTURE_VIEW", "note": "invented"}),
])
def test_mismatched_operation_or_operand_cannot_apply(case, command, proposal):
    assert isinstance(ground_intent(command, None, proposal, case), Clarify)


@pytest.mark.parametrize(("command", "note"), [
    ("Save this view saying private dictation", None),
    ("Bookmark the current perspective with some text private dictation", None),
    ("Save this view: private dictation", None),
    ("Turn the camera left twenty degrees", NOTE),
    ("I'd like this angle in my teaching report", ""),
])
def test_unclear_note_never_goes_to_interpreter(case, command, note):
    assert isinstance(preflight(command, note, case), Clarify)
    assert isinstance(ground_intent(command, note, CAPTURE, case), Clarify)
