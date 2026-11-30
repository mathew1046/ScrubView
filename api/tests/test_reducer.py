from math import nextafter

import pytest

from app.case import Case
from app.models import Camera, Manifest, Marker, OpenReference, SelectPoint, SetCamera, SetSlice, SetWindow, WindowRange
from app.parser import ApplyWindow, Capture, Clarify, OpenNumber, Orbit, ShowLandmark, StepSlices, Unavailable, Unsupported
from app.reducer import EvidencePayload, reduce_view


@pytest.fixture
def case(manifest):
    return Case(Manifest.model_validate(manifest))


def evidence(case, view):
    return EvidencePayload(view=view, series_uid=case.manifest.series_uid,
                           frame_of_reference_uid=case.manifest.frame_of_reference_uid)


def assert_unchanged(result, view, status):
    assert result.status == status
    assert result.view is view
    assert result.capture_note is None


def test_initial_view_starts_on_first_when_no_interior_plane_is_free(case):
    assert case.initial_view().sop_instance_uid == case.slices[0].sop_instance_uid


def test_demo_session_chooses_only_interior_planes_away_from_fiducials(manifest, monkeypatch):
    # Same 64 physical planes and fiducials as the generated DICOM case; no web assets needed.
    manifest["slices"] = [
        {"sop_instance_uid": f"1.2.3.{i}", "image_position_lps_mm": [-51.2, -76.8, -80 + 2.5 * i],
         "url": f"./slices/{i}.dcm"} for i in reversed(range(64))
    ]
    manifest["landmarks"][1]["lps_mm"][2] = -22.5
    case = Case(Manifest.model_validate(manifest))
    expected = {f"1.2.3.{i}" for i in range(16, 48) if i not in (23, 36)}
    indices = iter([0, -1])

    def choose(options):
        assert set(options) == expected
        return options[next(indices)]

    monkeypatch.setattr("app.case.choice", choose)
    first, second = case.initial_view(), case.initial_view()
    assert first.sop_instance_uid != second.sop_instance_uid
    assert first.marker is None and second.marker is None


def test_physical_plane_order_tie_and_shared_scene_origin(manifest):
    # Rotate the patient axes so the stack advances towards *decreasing X*,
    # then reverse the file list. Neither Z, array order nor URL now gives the plane.
    def rotate(x, y, z):
        return -z, x, -y

    manifest["image_orientation_patient"] = [0, 1, 0, 0, 0, -1]
    manifest["scene_origin_lps_mm"] = [10, 4, 2]
    manifest["slices"].reverse()
    for item in manifest["slices"]:
        item["image_position_lps_mm"] = rotate(*item["image_position_lps_mm"])
    for item in manifest["landmarks"]:
        item["lps_mm"] = rotate(*item["lps_mm"])
    case = Case(Manifest.model_validate(manifest))
    first, second, third = [s.sop_instance_uid for s in case.slices]
    assert [s.rsplit(".", 1)[-1] for s in (first, second, third)] == ["36", "37", "38"]
    pick = (-11.25, 18.4, 50.4)
    view = case.initial_view()
    result = reduce_view(case, view, SelectPoint(lps_mm=pick))
    assert result.status == "applied"
    assert result.view.sop_instance_uid == second
    assert result.view.marker == Marker(id="picked", lps_mm=pick)  # not projected to the plane
    assert result.view.camera.target == pytest.approx((-21.25, 48.4, -14.4))
    assert result.view.camera.position == pytest.approx((-21.25, 48.4, 235.6))
    assert case.nearest_slice((nextafter(pick[0], -12.5), 18.4, 50.4)) == third
    assert case.nearest_slice((nextafter(pick[0], -10), 18.4, 50.4)) == second


@pytest.mark.parametrize("point", [
    (18.4, -50.4, 7.49), (18.4, -50.4, 12.51),  # below/above the stack
    (-51.61, 0, 10), (50.81, 0, 10),             # half-column edges, spacing 0.8
    (0, -77.41, 10), (0, 76.21, 10),             # half-row edges, spacing 1.2
])
def test_outside_picks_do_not_move_either_view(case, point):
    view = case.initial_view()
    assert_unchanged(reduce_view(case, view, SelectPoint(lps_mm=point)), view, "unsupported")


def test_reference_slice_footprint_accounts_for_in_plane_shift(manifest):
    manifest["slices"][-1]["image_position_lps_mm"][0] += 20
    case = Case(Manifest.model_validate(manifest))
    assert not case.contains((-45, 0, 12.5))  # inside the first slice's footprint only
    assert case.contains((60, 0, 12.5))       # inside the last slice's footprint only


def test_landmark_aliases_resolve_ids_not_display_text(manifest):
    manifest["landmarks"][0].update(id="a-01", label="Target Alpha")
    case = Case(Manifest.model_validate(manifest))
    view = case.initial_view()
    for label in ("a-01", "A 01", "the TARGET Alpha!", "alpha"):
        result = reduce_view(case, view, ShowLandmark(label=label))
        assert result.status == "applied"
        assert result.view.marker == Marker(id="a-01", lps_mm=(18.4, -50.4, 10))
        assert result.view.camera.target == pytest.approx((18.4, 10, 50.4))
        assert result.message == "Showing Target Alpha."


def test_contextual_target_uses_only_a_selected_landmark(case):
    view = case.initial_view()
    generic = ShowLandmark(label="target")
    unknown = reduce_view(case, view, generic)
    assert_unchanged(unknown, view, "clarify")
    assert unknown.message == "Alpha or Beta?"
    alpha = reduce_view(case, view, ShowLandmark(label="alpha")).view
    scrolled = reduce_view(case, alpha, StepSlices(offset=1)).view
    assert scrolled.marker is alpha.marker  # CT hides it off-plane; the 3D selection remains
    assert reduce_view(case, scrolled, generic).view == alpha

    # Even a pick at the fiducial itself is not a selection of its named ID.
    picked = reduce_view(case, view, SelectPoint(lps_mm=alpha.marker.lps_mm)).view
    assert picked.marker.id == "picked"
    assert_unchanged(reduce_view(case, picked, generic), picked, "clarify")
    assert_unchanged(reduce_view(case, alpha, ShowLandmark(label="missing")), alpha, "clarify")


def test_navigation_steps_clamp_and_window_aliases_leave_other_fields_alone(case):
    alpha = reduce_view(case, case.initial_view(), ShowLandmark(label="Alpha")).view
    for offset, index in ((-100, 0), (100, -1)):
        stepped = reduce_view(case, alpha, StepSlices(offset=offset))
        expected = alpha.model_copy(update={"sop_instance_uid": case.slices[index].sop_instance_uid})
        assert stepped.status == "applied" and stepped.view == expected
        assert reduce_view(case, alpha, SetSlice(sop_instance_uid=expected.sop_instance_uid)).view == expected
    assert_unchanged(reduce_view(case, alpha, SetSlice(sop_instance_uid="missing")), alpha, "unsupported")

    wide = reduce_view(case, alpha, SetWindow(preset_id="wide")).view
    assert wide == alpha.model_copy(update={"ct_voi": WindowRange(lower=-1024, upper=1024)})
    for label in ("soft-tissue", "SOFT   tissue"):
        result = reduce_view(case, wide, ApplyWindow(label=label))
        assert result.status == "applied" and result.view == alpha
    assert_unchanged(reduce_view(case, alpha, ApplyWindow(label="missing")), alpha, "clarify")


def test_right_then_left_orbit_about_existing_scene_target(case):
    alpha = reduce_view(case, case.initial_view(), ShowLandmark(label="Alpha")).view
    # Tilted view, nonzero target; verify the direction, unchanged height and
    # CT selection, as well as the display settings neither orbit may reset.
    camera = Camera(position=(20, 16, 40), target=(10, 12, 20), up=(0, 1, 0),
                    fov_deg=58, zoom=2.1, visible_mesh_ids=("alpha", "body"))
    base = reduce_view(case, alpha, SetCamera(camera=camera)).view
    right = reduce_view(case, base, Orbit(degrees=90)).view
    assert right.camera.position == pytest.approx((30, 16, 10))
    assert right.model_copy(update={"camera": camera}) == base
    for field in ("target", "up", "fov_deg", "zoom", "visible_mesh_ids"):
        assert getattr(right.camera, field) == getattr(camera, field)
    assert reduce_view(case, right, Orbit(degrees=-90)).view.camera.position == pytest.approx(camera.position)
    assert reduce_view(case, base, Orbit(degrees=180)).view.camera.position == pytest.approx((0, 16, 0))


@pytest.mark.parametrize("note", ["", "  Alpha, reviewed!\n unchanged.  "])
def test_capture_returns_a_verbatim_note_and_the_submission_view(case, note):
    view = case.initial_view()
    action = Capture(note=note)
    saved = reduce_view(case, view, action)
    assert saved.status == "applied" and saved.view is view and saved.capture_note == note
    assert reduce_view(case, view, action) == saved


@pytest.mark.parametrize("action", [OpenNumber(number=1), OpenReference(evidence_id="ref-id")])
@pytest.mark.parametrize("marker", [None, Marker(id="picked", lps_mm=(4, 4, 11.2)),
                                    Marker(id="alpha", lps_mm=(18.4, -50.4, 10))])
def test_restores_only_the_saved_payload_regardless_of_landmark_plane_or_preset(case, action, marker):
    camera = Camera(position=(-5, 5, 91), target=(11, 21, 30), up=(1, 2, 0),
                    fov_deg=37, zoom=2.7, visible_mesh_ids=("beta", "body"))
    saved = case.initial_view().model_copy(update={
        "marker": marker, "camera": camera, "ct_voi": WindowRange(lower=13, upper=27),
    })  # first plane even though both possible markers are nearer the second
    payload = EvidencePayload.model_validate_json(evidence(case, saved).model_dump_json())
    current = reduce_view(case, case.initial_view(), ShowLandmark(label="beta")).view
    assert_unchanged(reduce_view(case, current, action), current, "clarify")
    result = reduce_view(case, current, action, payload)
    assert result.status == "applied" and result.capture_note is None
    assert result.view is payload.view and result.view == saved


@pytest.mark.parametrize(("field", "bad"), [
    ("asset_revision", "old-revision"), ("case_id", "other-case"), ("sop_instance_uid", "other-sop"),
    ("series_uid", "other-series"), ("frame_of_reference_uid", "other-frame"),
    ("marker", {"id": "unknown", "lps_mm": [0, 0, 10]}),
    ("marker", {"id": "alpha", "lps_mm": [0, 0, 10]}),
    ("marker", {"id": "picked", "lps_mm": [0, 0, 70]}),
])
def test_bad_evidence_cannot_change_either_snapshot(case, field, bad):
    saved = reduce_view(case, case.initial_view(), ShowLandmark(label="Alpha")).view
    wire = evidence(case, saved).model_dump(mode="json")
    (wire if field in wire else wire["view"])[field] = bad
    payload = EvidencePayload.model_validate(wire)
    current = case.initial_view()
    original = current.model_dump_json()
    assert_unchanged(reduce_view(case, current, OpenNumber(number=1), payload), current, "unsupported")
    assert current.model_dump_json() == original
    assert payload.model_dump(mode="json") == wire


@pytest.mark.parametrize("bad", [{"visible_mesh_ids": ("missing",)}, {"up": (0, 0, -1)}])
def test_camera_with_unknown_mesh_or_no_image_basis_is_not_applied_or_restored(case, bad):
    initial = case.initial_view()
    camera = Camera.model_validate({**initial.camera.model_dump(), **bad})
    assert_unchanged(reduce_view(case, initial, SetCamera(camera=camera)), initial, "unsupported")
    payload = evidence(case, initial.model_copy(update={"camera": camera}))
    assert_unchanged(reduce_view(case, initial, OpenNumber(number=1), payload), initial, "unsupported")


@pytest.mark.parametrize(("position", "target", "up", "action"), [
    ((1e12, 0, 0), (0, 0, 0), (0, 1, 0), ShowLandmark(label="alpha")),   # translated X exceeds the limit
    ((1e12, 0, 1e12), (1e12, 0, 0), (0, 1, 0), Orbit(degrees=90)),      # rotated X exceeds the limit
    ((0, 0, 1e-16), (0, 0, 0), (0, 1, 0), SelectPoint(lps_mm=(0, 12, 10))),  # rounds position onto target
    ((0, 0, 1), (0, 0, 0), (1, 0, 0), Orbit(degrees=90)),                 # rotates into the up vector
])
def test_valid_camera_cannot_be_transformed_into_an_unrestorable_one(case, position, target, up, action):
    start = case.initial_view()
    camera = Camera.model_validate({**start.camera.model_dump(), "position": position, "target": target, "up": up})
    manual = reduce_view(case, start, SetCamera(camera=camera))
    assert manual.status == "applied"
    assert_unchanged(reduce_view(case, manual.view, action), manual.view, "unsupported")


@pytest.mark.parametrize("action", [Capture(note=""), StepSlices(offset=1)])
@pytest.mark.parametrize("bad", [{"asset_revision": "old-assets"}, {"case_id": "other"}, {"sop_instance_uid": "lost"}])
def test_cannot_act_on_an_unavailable_current_view(case, action, bad):
    stale = case.initial_view().model_copy(update=bad)
    assert_unchanged(reduce_view(case, stale, action), stale, "unsupported")


@pytest.mark.parametrize(("action", "status"), [(Unsupported(message="message"), "unsupported"),
                                                 (Clarify(message="message"), "clarify"),
                                                 (Unavailable(message="message"), "unavailable")])
def test_non_actions_preserve_parser_explanation_and_view(case, action, status):
    initial = case.initial_view()
    result = reduce_view(case, initial, action)
    assert_unchanged(result, initial, status)
    assert result.message == action.message


@pytest.mark.parametrize(("path", "bad"), [
    (("pixel_spacing_mm",), [0, 0.8]), (("image_orientation_patient",), [1, 0, 0, 1, 0, 0]),
    (("image_orientation_patient",), [2, 0, 0, 0, 1, 0]), (("series_uid",), " "),
    (("frame_of_reference_uid",), "bad\x00frame"), (("slices", 0, "sop_instance_uid"), "1" * 257),
    (("slices", 1, "sop_instance_uid"), "1.2.826.0.1.3680043.10.543.36"),
    (("slices", 1, "image_position_lps_mm"), [7, 9, 7.5]),  # another origin, but the very same plane
    (("landmarks", 0, "lps_mm"), [18.4, -50.4, 16]), (("landmarks", 0, "lps_mm"), [-100, 0, 10]),
    (("landmarks", 0, "label"), "Target BETA"), (("landmarks", 0, "id"), "picked"),
    (("landmarks", 0, "label"), "Alpha\x00"),
    (("window_presets", 1, "label"), " SOFT tissue "), (("window_presets", 1, "voi"), {"lower": 26, "upper": 25}),
    (("meshes", 1, "id"), "body"),
])
def test_unusable_case_is_rejected_before_a_view_can_be_created(manifest, path, bad):
    target = manifest
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = bad
    with pytest.raises(ValueError):
        Case(Manifest.model_validate(manifest))
