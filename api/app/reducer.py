"""Pure transitions on a single rendered view. The service owns revisions and storage."""

from dataclasses import dataclass

from .case import Case, InvalidPose, orbit
from .models import (
    ImmutableModel, ManualAction, Marker, OpenReference, ResultStatus, SelectPoint, SetCamera,
    SetSlice, SetWindow, View,
)
from .parser import (
    ApplyWindow, Capture, Clarify, OpenNumber, Orbit, ShowLandmark, SpokenAction, StepSlices,
    Unavailable, Unsupported,
)


class EvidencePayload(ImmutableModel):
    view: View
    frame_of_reference_uid: str
    series_uid: str


@dataclass(frozen=True)
class Reduction:
    status: ResultStatus
    message: str
    view: View
    capture_note: str | None = None  # An empty note still requests a capture.


def _restore(case: Case, view: View, reference: EvidencePayload | None) -> Reduction:
    if reference is None:
        return Reduction("clarify", "Choose an existing report entry.", view)
    if error := case.view_error(reference.view):
        return Reduction("unsupported", error, view)
    if reference.frame_of_reference_uid != case.manifest.frame_of_reference_uid:
        return Reduction("unsupported", "This report entry belongs to a different frame of reference.", view)
    if reference.series_uid != case.manifest.series_uid:
        return Reduction("unsupported", "This report entry belongs to a different image series.", view)
    # A user can scroll off-marker, pan the camera, or hide meshes before saving.
    # None of those choices can be reconstructed from a landmark or a preset.
    return Reduction("applied", "Saved view restored.", reference.view)


def reduce_view(
    case: Case, view: View, action: SpokenAction | ManualAction, reference: EvidencePayload | None = None,
) -> Reduction:
    """Apply a typed action; for an open, the caller supplies the session-owned reference."""
    if error := case.view_error(view):
        return Reduction("unsupported", error, view)

    try:
        match action:
            case ShowLandmark(label=label):
                landmark = case.landmark(label, view.marker)
                if landmark is None:
                    options = " or ".join(item.label for item in case.manifest.landmarks)
                    return Reduction("clarify", f"{options}?" if options else "This case has no named targets.", view)
                marker = Marker(id=landmark.id, lps_mm=landmark.lps_mm)
                return Reduction("applied", f"Showing {landmark.label}.", case.focus(view, marker))
            case StepSlices(offset=offset):
                if not 1 <= abs(offset) <= 100:
                    return Reduction("unsupported", "Choose between 1 and 100 slices.", view)
                return Reduction("applied", "Slice selected.", case.step(view, offset))
            case Orbit(degrees=degrees):
                if not 1 <= abs(degrees) <= 180:
                    return Reduction("unsupported", "Choose a rotation between 1 and 180 degrees.", view)
                return Reduction("applied", "3D view rotated.", orbit(view, degrees))
            case SetWindow(preset_id=label) | ApplyWindow(label=label):
                preset = case.preset(label)
                if preset is None:
                    return Reduction("clarify", "Choose a display preset from this case.", view)
                return Reduction("applied", f"Using {preset.label}.", view.model_copy(update={"ct_voi": preset.voi}))
            case SetSlice(sop_instance_uid=uid):
                if uid not in case.slice_indices:
                    return Reduction("unsupported", "That slice is unavailable in this case.", view)
                return Reduction("applied", "Slice selected.", view.model_copy(update={"sop_instance_uid": uid}))
            case SelectPoint(lps_mm=point):
                if not case.contains(point):
                    return Reduction("unsupported", "Pick a point inside the imaging stack.", view)
                return Reduction("applied", "Point selected.", case.focus(view, Marker(id="picked", lps_mm=point)))
            case SetCamera(camera=camera):
                if error := case.camera_error(camera):
                    return Reduction("unsupported", error, view)
                return Reduction("applied", "Camera pose saved.", view.model_copy(update={"camera": camera}))
            case Capture(note=note):
                return Reduction("applied", "View saved to the report.", view, capture_note=note)
            case OpenReference() | OpenNumber():
                return _restore(case, view, reference)
            case Clarify(message=message):
                return Reduction("clarify", message, view)
            case Unavailable(message=message):
                return Reduction("unavailable", message, view)
            case Unsupported(message=message):
                return Reduction("unsupported", message, view)
            case _:
                return Reduction("unsupported", "That view action is not supported.", view)
    except InvalidPose as exc:
        return Reduction("unsupported", str(exc), view)
