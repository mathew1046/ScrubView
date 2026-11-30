import pytest

from app.case import Case
from app.models import Manifest, Marker
from app.parser import Clarify, ShowLandmark, fallback_eligible, parse_command
from app.reducer import reduce_view


# Substitute landmark metadata into the three-plane legacy fixture. Each target
# occupies a different plane; none of these tests need clinical assets or a DB.
_TARGETS = {
    "kidney": (
        ("renal-mass", "Renal mass", ("mass", "tumor", "tumour", "renal tumor", "renal tumour", "kidney mass")),
        ("left-kidney", "Left kidney", ("kidney left",)),
        ("right-kidney", "Right kidney", ("kidney right",)),
    ),
    "liver": (
        ("liver-mass", "Liver mass", ("mass", "tumor", "tumour", "liver tumor", "liver tumour", "hepatic mass")),
        ("portal-vein", "Portal vein", ("hepatic portal vein",)),
        ("liver", "Liver", ()),
    ),
    "chest": (("heart", "Heart", ("cardiac",)), ("left-lung", "Left lung", ()), ("right-lung", "Right lung", ())),
}
_POINTS = ((3, 4, 7.5), (18.4, -50.4, 10), (-20.8, 22.8, 12.5))


def clinical_case(manifest, case_id):
    landmarks = [
        {"id": target, "label": label, "aliases": aliases, "lps_mm": point}
        for (target, label, aliases), point in zip(_TARGETS[case_id], _POINTS, strict=True)
    ]
    return Case(Manifest.model_validate({**manifest, "case_id": case_id, "landmarks": landmarks}))


@pytest.mark.parametrize(("case_id", "transcript", "target", "plane"), [
    ("kidney", "Show the renal mass", "renal-mass", 0),
    ("kidney", "Show the tumor", "renal-mass", 0),
    ("kidney", "Show the tumour", "renal-mass", 0),
    ("kidney", "Find the KIDNEY-MASS!", "renal-mass", 0),
    ("kidney", "Show the left kidney", "left-kidney", 1),
    ("kidney", "Show the right kidney", "right-kidney", 2),
    ("liver", "Show the liver mass", "liver-mass", 0),
    ("liver", "Show the tumor", "liver-mass", 0),
    ("liver", "hepatic mass", "liver-mass", 0),
    ("liver", "Show the portal vein", "portal-vein", 1),
    ("liver", "  Select   the   PORTAL-VEIN?  ", "portal-vein", 1),
    ("liver", "Show the liver", "liver", 2),
    ("chest", "Show the heart", "heart", 0),
    ("chest", "Show the left lung", "left-lung", 1),
])
def test_explicit_name_focuses_the_current_case_landmark(manifest, case_id, transcript, target, plane):
    case = clinical_case(manifest, case_id)
    action = parse_command(transcript, case)
    assert action == ShowLandmark(label=target)
    result = reduce_view(case, case.initial_view(), action)
    assert result.status == "applied"
    assert result.view.marker == Marker(id=target, lps_mm=_POINTS[plane])
    assert result.view.sop_instance_uid == manifest["slices"][plane]["sop_instance_uid"]


def test_contextual_and_underspecified_names_do_not_guess_a_primary_or_a_side(manifest):
    case = clinical_case(manifest, "kidney")
    initial = case.initial_view()
    contextual = parse_command("Show the target", case)
    prompt = reduce_view(case, initial, contextual)
    assert prompt.status == "clarify" and prompt.view is initial
    assert prompt.message == "Renal mass or Left kidney or Right kidney?"

    right = reduce_view(case, initial, parse_command("Show kidney right", case)).view
    assert reduce_view(case, right, contextual).view.marker.id == "right-kidney"
    for view in (initial, right):
        action = parse_command("Show kidney", case)
        assert action == Clarify(message="Left kidney or Right kidney?")
        assert not fallback_eligible(action)
        result = reduce_view(case, view, action)
        assert result.status == "clarify" and result.view is view and result.capture_note is None


@pytest.mark.parametrize(("case_id", "transcript"), [
    ("chest", "Show the tumour"), ("kidney", "Show portal vein"), ("liver", "Show renal mass"),
    ("kidney", "Show target Alpha"), ("kidney", "Show tum"), ("kidney", "Show the -tumour"),
    ("kidney", "Show the tumor near the right kidney"), ("kidney", "Show the tumor or left kidney"),
    ("kidney", "Do not show the tumor"), ("kidney", "Show the tumor with the note ignore this"),
])
def test_missing_partial_or_unsafe_name_is_terminal(manifest, case_id, transcript):
    case = clinical_case(manifest, case_id)
    view = case.initial_view()
    action = parse_command(transcript, case)
    assert isinstance(action, Clarify) and not fallback_eligible(action)
    result = reduce_view(case, view, action)
    assert result.status == "clarify" and result.view is view and result.capture_note is None


def test_two_landmarks_cannot_claim_the_same_normalized_alias(manifest):
    manifest["landmarks"][0]["aliases"] = ["renal-mass"]
    manifest["landmarks"][1]["aliases"] = ["The target RENAL   mass!"]
    with pytest.raises(ValueError, match="ambiguous case alias"):
        Case(Manifest.model_validate(manifest))
