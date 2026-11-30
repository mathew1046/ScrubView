from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator

# A browser supplies JSON numbers; reject coercions and values that would
# overflow the scene transform or Three.js's float32 geometry buffers.
Coordinate = Annotated[FiniteFloat, Field(strict=True, ge=-1e12, le=1e12)]
Point = tuple[Coordinate, Coordinate, Coordinate]
Identifier = Annotated[str, Field(min_length=1, max_length=256, pattern=r"^[^\x00]+$")]


class ImmutableModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class WindowRange(ImmutableModel):
    lower: FiniteFloat
    upper: FiniteFloat

    @model_validator(mode="after")
    def check_bounds(self):
        if self.lower >= self.upper:
            raise ValueError("The lower display bound must precede the upper bound.")
        return self


class SliceInfo(ImmutableModel):
    sop_instance_uid: str
    image_position_lps_mm: Point
    url: str


class Landmark(ImmutableModel):
    id: str
    label: str
    lps_mm: Point
    aliases: tuple[Identifier, ...] = Field(default=(), max_length=32)


class MeshInfo(ImmutableModel):
    id: str
    url: str
    color: str | None = Field(default=None, pattern=r"^#[\da-fA-F]{6}$")
    opacity: FiniteFloat | None = Field(default=None, ge=0, le=1, strict=True)


class WindowPreset(ImmutableModel):
    id: str
    label: str
    voi: WindowRange


class CaseSource(ImmutableModel):
    collection: str
    case_id: str
    url: str
    license: str
    attribution: str


class Manifest(ImmutableModel):
    case_id: str
    title: str | None = None
    source: CaseSource | None = None
    asset_revision: str
    study_uid: str
    series_uid: str
    frame_of_reference_uid: str
    scene_origin_lps_mm: Point
    image_orientation_patient: tuple[FiniteFloat, FiniteFloat, FiniteFloat, FiniteFloat, FiniteFloat, FiniteFloat]
    pixel_spacing_mm: tuple[FiniteFloat, FiniteFloat]
    rows: int = Field(gt=0)
    columns: int = Field(gt=0)
    slices: tuple[SliceInfo, ...] = Field(min_length=1)
    landmarks: tuple[Landmark, ...]
    meshes: tuple[MeshInfo, ...]
    window_presets: tuple[WindowPreset, ...] = Field(min_length=1)


class Marker(ImmutableModel):
    id: str
    lps_mm: Point


class Camera(ImmutableModel):
    position: Point
    target: Point
    up: Point
    fov_deg: FiniteFloat = Field(gt=0, lt=180, strict=True)
    zoom: FiniteFloat = Field(gt=0, le=1e12, strict=True)
    visible_mesh_ids: tuple[Identifier, ...] = Field(max_length=256)

    @model_validator(mode="after")
    def check_pose(self):
        if self.position == self.target or self.up == (0, 0, 0):
            raise ValueError("The camera needs a distinct position, target, and nonzero up vector.")
        if len(set(self.visible_mesh_ids)) != len(self.visible_mesh_ids):
            raise ValueError("Each visible mesh ID must occur only once.")
        return self


class View(ImmutableModel):
    case_id: str
    asset_revision: str
    sop_instance_uid: str
    ct_voi: WindowRange
    marker: Marker | None
    camera: Camera


class SetSlice(ImmutableModel):
    type: Literal["SET_SLICE"] = "SET_SLICE"
    sop_instance_uid: Identifier


class SelectPoint(ImmutableModel):
    type: Literal["SELECT_POINT"] = "SELECT_POINT"
    lps_mm: Point


class SetWindow(ImmutableModel):
    type: Literal["SET_WINDOW"] = "SET_WINDOW"
    preset_id: Identifier


class SetCamera(ImmutableModel):
    type: Literal["SET_CAMERA"] = "SET_CAMERA"
    camera: Camera


class OpenReference(ImmutableModel):
    type: Literal["OPEN_REFERENCE"] = "OPEN_REFERENCE"
    evidence_id: Identifier


ManualAction = Annotated[
    SetSlice | SelectPoint | SetWindow | SetCamera | OpenReference,
    Field(discriminator="type"),
]


class MutationRequest(ImmutableModel):
    command_id: str = Field(min_length=1, max_length=128, pattern=r"^[^\x00]+$")
    expected_revision: int = Field(ge=0, strict=True)
    rendered_revision: int = Field(ge=0, strict=True)


class CommandRequest(MutationRequest):
    transcript: str = Field(min_length=1, max_length=2000, pattern=r"^[^\x00]+$")


class ViewActionRequest(MutationRequest):
    action: ManualAction


class SessionState(ImmutableModel):
    session_id: str  # Public identity for multi-tab preconditions; not the authentication cookie.
    revision: int
    view: View


ResultStatus = Literal["applied", "clarify", "unsupported", "unavailable", "conflict"]


class CommandResult(SessionState):
    status: ResultStatus
    message: str
    evidence_id: str | None = None
    restored_evidence_id: str | None = None


class ReportEntry(ImmutableModel):
    evidence_id: str
    note: str
    created_at: datetime


class Report(ImmutableModel):
    entries: list[ReportEntry]


class SessionDetail(SessionState):
    asset_revision: str
    report: Report
