"""Case-local geometry. Patient points are LPS mm; camera poses are scene-relative."""

from bisect import bisect_left
from collections.abc import Callable
from itertools import chain
from math import cos, hypot, isfinite, radians, sin
from secrets import choice
from typing import TypeVar

from pydantic import TypeAdapter, ValidationError

from .models import Camera, Identifier, Landmark, Manifest, Marker, Point, View, WindowPreset


def dot(left: Point, right: Point) -> float:
    return sum(a * b for a, b in zip(left, right, strict=True))


def subtract(left: Point, right: Point) -> Point:
    x, y, z = (a - b for a, b in zip(left, right, strict=True))
    return x, y, z


def cross(left: Point, right: Point) -> Point:
    x, y, z = left
    a, b, c = right
    return y * c - z * b, z * a - x * c, x * b - y * a


def _unit(vector: Point) -> Point | None:
    length = hypot(*vector)
    if not length or not isfinite(length):
        return None
    x, y, z = vector
    return x / length, y / length, z / length


class InvalidPose(ValueError):
    """The requested transform would not produce a renderable camera."""


def _pose_error(camera: Camera) -> str | None:
    direction = _unit(subtract(camera.position, camera.target))
    up = _unit(camera.up)
    if direction is None or up is None or hypot(*cross(direction, up)) <= 1e-12:
        return "The camera needs a finite viewing direction and a nonparallel up vector."
    return None


def _with_pose(camera: Camera, *, position: Point, target: Point) -> Camera:
    # Even two valid input vectors can overflow the coordinate bounds on addition,
    # or round to the same point. model_copy(update=...) would skip validation.
    try:
        pose = Camera.model_validate({**camera.model_dump(), "position": position, "target": target})
    except ValidationError as exc:
        raise InvalidPose("That movement would put the camera outside its supported geometry.") from exc
    if error := _pose_error(pose):
        raise InvalidPose(error)
    return pose


def _alias(text: str) -> str:
    return " ".join(text.casefold().replace("-", " ").strip().rstrip(".?!").split())


def _target_alias(text: str) -> str:
    return _alias(text).removeprefix("the ").removeprefix("target ")


Named = TypeVar("Named", Landmark, WindowPreset)


def _alias_index(items: tuple[Named, ...], key: Callable[[str], str]) -> dict[str, Named]:
    aliases: dict[str, Named] = {}
    for item in items:
        names = (item.id, item.label, *item.aliases) if isinstance(item, Landmark) else (item.id, item.label)
        for alias in {key(name) for name in names}:
            if not alias or "\x00" in alias or alias in aliases:
                raise ValueError(f"Invalid or ambiguous case alias: {alias!r}.")
            aliases[alias] = item
    return aliases


class Case:
    def __init__(self, manifest: Manifest):
        self.manifest = manifest
        # A manifest must not mint IDs that cannot pass back through a manual
        # action or be preserved in a snapshot (e.g. a NUL in an SOP UID).
        identifier = TypeAdapter(Identifier)
        for value in chain((manifest.case_id, manifest.asset_revision, manifest.study_uid, manifest.series_uid,
                            manifest.frame_of_reference_uid), (s.sop_instance_uid for s in manifest.slices),
                           (item.id for item in chain(manifest.landmarks, manifest.window_presets, manifest.meshes))):
            identifier.validate_python(value)
            if not value.strip():
                raise ValueError("Case and asset identifiers cannot be blank.")
        if any(spacing <= 0 for spacing in manifest.pixel_spacing_mm):
            raise ValueError("Both pixel spacings must be positive.")

        rx, ry, rz, cx, cy, cz = manifest.image_orientation_patient
        self.row_direction = (rx, ry, rz)
        self.column_direction = (cx, cy, cz)
        # Direction cosines in DICOM metadata can be rounded decimals.
        normal = _unit(cross(self.row_direction, self.column_direction))
        if (normal is None or abs(hypot(rx, ry, rz) - 1) > 1e-5 or abs(hypot(cx, cy, cz) - 1) > 1e-5
                or abs(dot(self.row_direction, self.column_direction)) > 1e-5):
            raise ValueError("Image orientation must give two perpendicular unit directions.")
        self.normal = normal

        # Use one local origin for all plane distances. Neither filenames, input order,
        # nor the patient's Z axis are reliable ways to order an oriented stack.
        self._plane_origin = manifest.slices[0].image_position_lps_mm
        self.slices = tuple(sorted(manifest.slices, key=lambda s: self._depth(s.image_position_lps_mm)))
        self._depths = tuple(self._depth(s.image_position_lps_mm) for s in self.slices)
        if (not all(isfinite(d) for d in self._depths)
                or any(b - a <= 1e-6 for a, b in zip(self._depths, self._depths[1:]))):
            raise ValueError("Each slice must occupy a distinct, finite plane.")
        self.slice_indices = {s.sop_instance_uid: index for index, s in enumerate(self.slices)}
        if len(self.slice_indices) != len(self.slices):
            raise ValueError("Slice SOP Instance UIDs must be unique.")

        self.mesh_ids = tuple(item.id for item in manifest.meshes)
        self._opening_camera = Camera(position=(0, 0, 250), target=(0, 0, 0), up=(0, 1, 0),
                                      fov_deg=45, zoom=1, visible_mesh_ids=self.mesh_ids)
        self._presets = _alias_index(manifest.window_presets, _alias)
        self._targets = _alias_index(manifest.landmarks, _target_alias)
        self._landmarks_by_id = {item.id: item for item in manifest.landmarks}
        if self._targets.keys() & {"picked", "target", "mark", "it"}:
            raise ValueError("Landmark names cannot use a reserved pick or target alias.")
        for item in manifest.landmarks:
            if not self.contains(item.lps_mm):
                raise ValueError(f"Landmark {item.id!r} is outside the imaging stack.")
        margin = max(1, len(self.slices) // 4)
        fiducials = {self.nearest_slice(item.lps_mm) for item in manifest.landmarks}
        self._interior_sops = tuple(s.sop_instance_uid for s in self.slices[margin:-margin]
                                    if s.sop_instance_uid not in fiducials)

    def landmark(self, label: str, selected: Marker | None) -> Landmark | None:
        name = _target_alias(label)
        if name in {"target", "mark", "it"}:
            if selected is not None:
                return self._landmarks_by_id.get(selected.id)
            if name == "target" and len(self.manifest.landmarks) == 1:
                return self.manifest.landmarks[0]
            return None
        return self._targets.get(name)

    def preset(self, label: str) -> WindowPreset | None:
        return self._presets.get(_alias(label))

    def initial_view(self) -> View:
        # The first clinical landmark is the subject of the teaching case. Show
        # its CT plane on entry without claiming that the user has selected it.
        if self.manifest.source and self.manifest.landmarks:
            opening_sop = self.nearest_slice(self.manifest.landmarks[0].lps_mm)
        else:
            opening_sop = choice(self._interior_sops) if self._interior_sops else self.slices[0].sop_instance_uid
        return View(
            case_id=self.manifest.case_id,
            asset_revision=self.manifest.asset_revision,
            sop_instance_uid=opening_sop,
            ct_voi=self.manifest.window_presets[0].voi,
            marker=None,
            camera=self._opening_camera,
        )

    def _depth(self, point: Point) -> float:
        return dot(subtract(point, self._plane_origin), self.normal)

    def _nearest_index(self, point: Point, depth: float) -> int:
        right = bisect_left(self._depths, depth)
        if right == 0 or right == len(self._depths):
            return min(right, len(self._depths) - 1)
        # Compare signed distances from the actual planes, with the same strict
        # comparison as the CT overlay: only a closer later slice wins.
        before = abs(dot(subtract(point, self.slices[right - 1].image_position_lps_mm), self.normal))
        after = abs(dot(subtract(point, self.slices[right].image_position_lps_mm), self.normal))
        return right if after < before else right - 1

    def nearest_slice(self, point: Point) -> str:
        return self.slices[self._nearest_index(point, self._depth(point))].sop_instance_uid

    def contains(self, point: Point) -> bool:
        depth = self._depth(point)
        if not self._depths[0] - 1e-6 <= depth <= self._depths[-1] + 1e-6:
            return False
        # Check the footprint of the plane the CT viewer will actually display.
        plane = self.slices[self._nearest_index(point, depth)]
        relative = subtract(point, plane.image_position_lps_mm)
        row_spacing, column_spacing = self.manifest.pixel_spacing_mm
        column = dot(relative, self.row_direction) / column_spacing
        row = dot(relative, self.column_direction) / row_spacing
        return (-0.5 - 1e-9 <= column <= self.manifest.columns - 0.5 + 1e-9
                and -0.5 - 1e-9 <= row <= self.manifest.rows - 0.5 + 1e-9)

    def to_scene(self, point: Point) -> Point:
        x, y, z = subtract(point, self.manifest.scene_origin_lps_mm)
        return x, z, -y

    def camera_error(self, camera: Camera) -> str | None:
        if not set(camera.visible_mesh_ids).issubset(self.mesh_ids):
            return "The camera refers to unknown meshes."
        return _pose_error(camera)

    def view_error(self, view: View) -> str | None:
        if view.case_id != self.manifest.case_id:
            return "This view belongs to a different case."
        if view.asset_revision != self.manifest.asset_revision:
            return "This view belongs to a different asset revision."
        if view.sop_instance_uid not in self.slice_indices:
            return "That slice is unavailable in this case."
        if marker := view.marker:
            if not self.contains(marker.lps_mm):
                return "The marker is outside the imaging stack."
            if marker.id != "picked":
                landmark = self._landmarks_by_id.get(marker.id)
                if landmark is None or landmark.lps_mm != marker.lps_mm:
                    return "The marker does not match a landmark in this case."
        return self.camera_error(view.camera)

    def focus(self, view: View, marker: Marker) -> View:
        target = self.to_scene(marker.lps_mm)
        dx, dy, dz = subtract(view.camera.position, view.camera.target)
        camera = _with_pose(view.camera, target=target, position=(target[0] + dx, target[1] + dy, target[2] + dz))
        return view.model_copy(update={
            "sop_instance_uid": self.nearest_slice(marker.lps_mm), "marker": marker, "camera": camera,
        })

    def step(self, view: View, offset: int) -> View:
        index = self.slice_indices[view.sop_instance_uid]
        destination = min(max(index + offset, 0), len(self.slices) - 1)
        return view.model_copy(update={"sop_instance_uid": self.slices[destination].sop_instance_uid})


def orbit(view: View, degrees: int) -> View:
    x, _, z = subtract(view.camera.position, view.camera.target)
    tx, _, tz = view.camera.target
    angle = radians(degrees)
    position = (tx + x * cos(angle) + z * sin(angle), view.camera.position[1], tz - x * sin(angle) + z * cos(angle))
    return view.model_copy(update={"camera": _with_pose(view.camera, position=position, target=view.camera.target)})
