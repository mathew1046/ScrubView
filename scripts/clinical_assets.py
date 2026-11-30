"""Publish a de-identified CT teaching stack and its native-grid annotations.

Input CTs must already have been reviewed for burned-in text (the DICOM flag
alone cannot establish this). The caller supplies one ordered diagnostic stack,
with bool masks indexed [source slice, row, column]. No source files are copied.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import NAMESPACE_URL, uuid5

import numpy as np
from manifold3d import Manifold, Mesh64
from pydicom import dcmread
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import CTImageStorage, ExplicitVRLittleEndian
from pydicom.valuerep import format_number_as_ds
from scipy.ndimage import binary_dilation, distance_transform_edt
from scipy.spatial import cKDTree
from skimage.measure import marching_cubes

if __package__:
    from .make_demo_case import asset_revision, publish_asset
else:
    from make_demo_case import asset_revision, publish_asset


MAX_SIDE = 256
MAX_PLANES = 96
SOURCE_KEYS = ("collection", "case_id", "url", "license", "attribution")


@dataclass
class _Grid:
    origins: np.ndarray  # One exact IPP per source SOP, including in-plane shifts.
    iop: np.ndarray  # Increasing column, then increasing row.
    spacing: np.ndarray  # Row spacing, column spacing.
    single_step: np.ndarray  # For extrapolation only if there is just one CT plane.

    def lps(self, zrc):
        """Map fractional source indices to LPS; also extrapolate the end caps."""
        z, r, c = np.asarray(zrc, dtype=float).T
        if len(self.origins) == 1:
            origin = self.origins[0] + z[..., None] * self.single_step
        else:
            lo = np.clip(np.floor(z).astype(int), 0, len(self.origins) - 2)
            origin = self.origins[lo] + (z - lo)[..., None] * (self.origins[lo + 1] - self.origins[lo])
        return origin + (r * self.spacing[0])[..., None] * self.iop[1] + (c * self.spacing[1])[..., None] * self.iop[0]


def _read_stack(files):
    tags = ("SOPClassUID", "SOPInstanceUID", "StudyInstanceUID", "SeriesInstanceUID", "FrameOfReferenceUID",
            "Modality", "NumberOfFrames", "BurnedInAnnotation", "PhotometricInterpretation", "SamplesPerPixel",
            "Rows", "Columns", "PixelSpacing", "ImageOrientationPatient", "ImagePositionPatient", "SliceThickness")
    headers = [dcmread(f, stop_before_pixels=True, specific_tags=tags) for f in files]
    if not headers:
        raise ValueError("Expected at least one source CT instance")
    first = headers[0]
    iop = np.array(first.ImageOrientationPatient, dtype=float).reshape(2, 3)
    spacing = np.array(first.PixelSpacing, dtype=float)
    if (not np.allclose(iop @ iop.T, np.eye(2), rtol=0, atol=1e-5) or spacing.shape != (2,)
            or not np.isfinite(spacing).all() or min(spacing) <= 0):
        raise ValueError("Invalid DICOM direction cosines or pixel spacing")
    for ds in headers:
        if (ds.SOPClassUID != CTImageStorage or ds.Modality != "CT" or int(ds.get("NumberOfFrames", 1)) != 1
                or ds.PhotometricInterpretation != "MONOCHROME2" or ds.SamplesPerPixel != 1):
            raise ValueError("Expected single-frame monochrome diagnostic CT images")
        if ds.get("BurnedInAnnotation", "NO") != "NO":
            raise ValueError("Source CT flagged for burned-in annotation")
        if any(getattr(ds, k) != getattr(first, k) for k in ("StudyInstanceUID", "SeriesInstanceUID",
               "FrameOfReferenceUID", "Rows", "Columns", "PixelSpacing", "ImageOrientationPatient")):
            raise ValueError("The CT files must share one study, series, frame and in-plane grid")
    origins = np.array([d.ImagePositionPatient for d in headers], dtype=float)
    normal = np.cross(*iop)
    normal /= np.linalg.norm(normal)
    depths = (origins - origins[0]) @ normal
    if (origins.shape != (len(files), 3) or not np.isfinite(origins).all() or np.any(np.diff(depths) <= 1e-6)
            or len({d.SOPInstanceUID for d in headers}) != len(files)):
        raise ValueError("Source SOPs must be unique, on distinct planes in ascending IPP·normal order")
    thickness = float(first.SliceThickness) if len(files) == 1 else 0.0
    if len(files) == 1 and not (np.isfinite(thickness) and thickness > 0):
        raise ValueError("A one-slice CT needs a positive SliceThickness")
    return headers, _Grid(origins, iop, spacing, normal * thickness), depths


def _bounds(mask):
    # Never materialize all foreground coordinates for a large organ.
    bounds = []
    for axis in range(3):
        occupied = np.flatnonzero(mask.any(axis=tuple(i for i in range(3) if i != axis)))
        if not len(occupied):
            raise ValueError("A mesh mask is empty")
        bounds.append(slice(occupied[0], occupied[-1] + 1))
    return tuple(bounds)


def _landmark(padded, offset, grid, step):
    """Largest physical native-mask interior radius among *displayed* pixel centers.

    Measure to exterior voxel centers in LPS, including a one-voxel halo at cut
    boundaries. Per-plane EDT supplies an upper bound to prune 3D tree queries.
    Ties favor more in-plane clearance (e.g. a single-plane lesion), then the
    earliest native (z, row, col). No centroid assumption for concave organs.
    """
    exterior = binary_dilation(padded, structure=np.ones((3, 3, 3), bool)) & ~padded
    tree = cKDTree(grid.lps(np.argwhere(exterior) + offset))
    r0, c0 = (-offset[1:]) % step
    sr, sc = step
    best, index = (-1.0, -1.0), None
    # Inspect broad sections first: their inradius quickly excludes most candidates.
    for z in np.argsort(-padded.sum(axis=(1, 2)), kind="stable"):
        sample = padded[z, r0::sr, c0::sc]
        if not sample.any():
            continue
        plane = distance_transform_edt(padded[z], sampling=grid.spacing)[r0::sr, c0::sc]
        rr, cc = np.nonzero(sample & (plane >= best[0] - 1e-6))
        if not len(rr):
            continue
        candidates = np.column_stack((np.full_like(rr, z), r0 + sr * rr, c0 + sc * cc)) + offset
        radii = np.round(tree.query(grid.lps(candidates))[0], 6)
        clearance = np.round(plane[rr, cc], 6)
        maximum = radii.max()
        tied = np.flatnonzero(radii == maximum)
        winner = tied[np.argmax(clearance[tied])]
        score, point = (maximum, clearance[winner]), tuple(candidates[winner])
        if score > best or (score == best and point < index):
            best, index = score, point
    if index is None:
        raise ValueError("The selected CT sampling lattice misses an entire target")
    return index


def _mesh(path, padded, offset, grid):
    # March on all native planes/rows/columns, not the reduced CT display stack.
    vertices, faces, _, _ = marching_cubes(padded, 0.5, allow_degenerate=False)
    native = grid.lps(vertices + offset)
    # Do the topology check and remove redundant coplanar triangles in physical
    # space. No smoothing, target triangle count, or displacement of vertices.
    solid = Manifold(Mesh64(np.ascontiguousarray(native), np.ascontiguousarray(faces, dtype=np.uint64)))
    if solid.is_empty():
        raise ValueError(f"Could not construct closed surface {path.stem}: {solid.status()}")
    mesh = solid.simplify().to_mesh64()
    points = np.round(mesh.vert_properties[:, :3], 6)
    faces = np.asarray(mesh.tri_verts, dtype=np.int64)
    a, b, c = (points - points[0])[faces].transpose(1, 0, 2)
    if np.any(np.linalg.norm(np.cross(b - a, c - a), axis=1) < 1e-10):
        raise ValueError(f"Collapsed triangle after serializing {path.stem}")
    if len(np.unique(np.sort(faces, axis=1), axis=0)) != len(faces):
        raise ValueError(f"Duplicate triangle on {path.stem}")
    tail, head = faces.ravel(), faces[:, [1, 2, 0]].ravel()
    edges = np.sort(tail * len(points) + head)
    if np.any(edges[1:] == edges[:-1]) or not np.array_equal(edges, np.sort(head * len(points) + tail)):
        raise ValueError(f"Surface {path.stem} must have two oppositely wound faces per edge")
    if np.sum(a * np.cross(b, c)) < 0:
        faces = faces[:, ::-1]
    path.write_bytes(json.dumps({"positions": points.ravel().tolist(), "indices": faces.ravel().tolist()},
                                allow_nan=False, separators=(",", ":")).encode())
    return points.min(axis=0), points.max(axis=0)


def _select_planes(depths, landmarks):
    if len(depths) <= MAX_PLANES:
        return list(range(len(depths)))
    keep = {0, len(depths) - 1, *(int(point[0]) for point in landmarks)}
    # Fill the remaining budget evenly in millimetres, snapping only to real SOPs.
    for depth in np.linspace(depths[0], depths[-1], max(2, MAX_PLANES - len(keep) + 2))[1:-1]:
        keep.add(int(np.argmin(np.abs(depths - depth))))
    return sorted(keep)


def _uid(*parts):
    name = json.dumps(["urn:scrubview:clinical:v1", *parts], separators=(",", ":"))
    return f"2.25.{uuid5(NAMESPACE_URL, name).int}"


def _ds_numbers(value):
    items = np.atleast_1d(np.asarray(value, dtype=float))
    return [format_number_as_ds(float(x)) for x in items]


def _write_slice(path, original, *, manifest, grid, step, source_z, ordinal, sop, patient, gap):
    # Fresh allowlisted dataset and zero preamble: never clone source identifiers,
    # site, dates, descriptions, private elements, overlays, or file meta.
    for tag in original.keys():
        if 0x6000 <= tag.group <= 0x601E and tag.group % 2 == 0 and (tag.group, 0x3000) not in original:
            raise ValueError("Cannot copy pixels from CT with an embedded overlay")
    if (original.get("RescaleType", "HU") != "HU" or "ModalityLUTSequence" in original
            or original.BitsAllocated not in (8, 16) or original.PixelRepresentation not in (0, 1)):
        raise ValueError("Expected integer CT samples with a linear HU transform")
    slope, intercept = _ds_numbers([original.RescaleSlope, original.RescaleIntercept])
    if float(slope) == 0:
        raise ValueError("Invalid CT rescale slope")
    signed = original.PixelRepresentation == 1
    pixels = np.asarray(original.pixel_array[::step[0], ::step[1]], dtype="<i2" if signed else "<u2", order="C")
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID, meta.MediaStorageSOPInstanceUID = CTImageStorage, sop
    meta.TransferSyntaxUID, meta.ImplementationClassUID = ExplicitVRLittleEndian, _uid("writer")
    meta.ImplementationVersionName = "SCRUBVIEW_1"
    ds = FileDataset(str(path), {}, file_meta=meta, preamble=bytes(128))
    ds.SOPClassUID, ds.SOPInstanceUID = CTImageStorage, sop
    ds.StudyInstanceUID, ds.SeriesInstanceUID = manifest["study_uid"], manifest["series_uid"]
    ds.FrameOfReferenceUID = manifest["frame_of_reference_uid"]
    ds.PatientID, ds.PatientName, ds.PatientBirthDate, ds.PatientSex = patient, "", "", ""
    ds.PatientIdentityRemoved, ds.BurnedInAnnotation = "YES", "NO"
    ds.DeidentificationMethod = "New identifiers and allowlisted CT attributes"
    ds.StudyID = ds.StudyDate = ds.StudyTime = ds.AccessionNumber = ds.ReferringPhysicianName = ""
    ds.Modality, ds.ImageType, ds.Manufacturer = "CT", ["DERIVED", "SECONDARY", "AXIAL"], "ScrubView"
    ds.SeriesNumber, ds.AcquisitionNumber, ds.InstanceNumber = 1, 1, ordinal
    ds.PatientPosition = ds.PositionReferenceIndicator = ds.KVP = ""
    ds.ImageOrientationPatient = _ds_numbers(grid.iop.ravel())
    ds.ImagePositionPatient = _ds_numbers(grid.origins[source_z])
    ds.PixelSpacing = _ds_numbers(grid.spacing * step)
    thickness = original.get("SliceThickness")
    ds.SliceThickness = _ds_numbers(thickness)[0] if thickness not in (None, "") else ""
    if gap is not None:
        ds.SpacingBetweenSlices = _ds_numbers(gap)[0]
    ds.Rows, ds.Columns = pixels.shape
    ds.SamplesPerPixel, ds.PhotometricInterpretation = 1, "MONOCHROME2"
    ds.BitsAllocated = ds.BitsStored = 16
    ds.HighBit, ds.PixelRepresentation = 15, int(signed)
    ds.RescaleSlope, ds.RescaleIntercept, ds.RescaleType = slope, intercept, "HU"
    ds.WindowCenter = _ds_numbers(original.get("WindowCenter", 40))
    ds.WindowWidth = _ds_numbers(original.get("WindowWidth", 400))
    for key in ("PixelPaddingValue", "PixelPaddingRangeLimit"):
        if key in original:
            # Some source writers encoded signed padding as the unsigned bit pattern.
            modulus = 1 << original.BitsStored
            value = int(original.get(key)) % modulus
            setattr(ds, key, value - modulus if signed and value >= modulus // 2 else value)
    ds.PixelData = pixels.tobytes()
    ds.save_as(path, enforce_file_format=True)


def _asset_paths(manifest):
    return {Path(a["url"]) for group in ("meshes", "slices") for a in manifest.get(group, [])}


def _retire_assets(out, obsolete):
    # Remove only byte-verified pins from the previously published manifest.
    # Other files in the output directory might belong to the caller.
    for rel in obsolete:
        if not re.fullmatch(r"assets/[0-9a-f]{64}/(?:slices/[\w-]+\.dcm|meshes/[\w-]+\.json)", rel.as_posix()):
            continue
        path = out / rel
        if path.resolve() != out.resolve() / rel or not path.is_file():
            continue
        if hashlib.sha256(path.read_bytes()).hexdigest() == rel.parts[1]:
            path.unlink()
            for folder in (path.parent, path.parent.parent):
                if not any(folder.iterdir()):
                    folder.rmdir()


def write_case(*, out: Path, case_id: str, ct_files: list[Path], volumes: dict[str, np.ndarray],
               targets: list[tuple[str, str, str]], colors: dict[str, str], translucent: set[str],
               title: str, source: dict, aliases: dict[str, tuple[str, ...] | list[str]] | None = None) -> None:
    """Publish a complete case into ``out`` (the case directory, not its parent).

    Native CT pixel (r,c) = displayed (r,c) * integer stride, starting at (0,0).
    All landmark source planes and the end planes survive through-plane sampling.
    A slice filename's one-based index refers to the caller's ordered source SOP
    list; the DICOM InstanceNumber refers to its order in the derived CT series.
    """
    aliases = aliases or {}
    if set(source) != set(SOURCE_KEYS) or not all(isinstance(v, str) and v.strip() for v in source.values()):
        raise ValueError("Source must supply collection, case_id, url, license and attribution strings")
    if not volumes or any(not re.fullmatch(r"[A-Za-z0-9_-]+", name) for name in volumes):
        raise ValueError("Expected named mesh volumes with filesystem-safe IDs")
    if colors.keys() - volumes.keys() or translucent - volumes.keys() or any(not re.fullmatch(r"#[a-fA-F0-9]{6}", v) for v in colors.values()):
        raise ValueError("Invalid mesh color or unknown mesh ID")
    target_ids = {t[0] for t in targets}
    target_meshes = {t[2] for t in targets}
    if len(target_ids) != len(targets) or target_meshes - volumes.keys() or aliases.keys() - target_ids:
        raise ValueError("Invalid landmark, mesh or alias reference")
    for names in aliases.values():
        if not isinstance(names, (list, tuple)) or not all(isinstance(v, str) and v.strip() for v in names):
            raise ValueError("Landmark aliases must be a list or tuple of nonempty strings")

    headers, grid, depths = _read_stack(ct_files)
    first = headers[0]
    shape = (len(ct_files), first.Rows, first.Columns)
    if any(mask.shape != shape or mask.dtype != np.bool_ for mask in volumes.values()):
        raise ValueError(f"Every mask must be a bool array on the exact source grid {shape}")
    step = np.ceil(np.array(shape[1:]) / MAX_SIDE).astype(int)
    # Rare sub-pixel target on an odd source row/column: use a finer common CT
    # lattice rather than moving the landmark or emitting it over background.
    while any(not volumes[m][:, ::step[0], ::step[1]].any() for m in target_meshes):
        if max(step) == 1:
            raise ValueError("A target mask is empty")
        step = np.maximum(step - 1, 1)

    manifest = {
        "case_id": case_id, "title": title, "source": {k: source[k] for k in SOURCE_KEYS},
        "study_uid": _uid(case_id, "study", first.StudyInstanceUID),
        "frame_of_reference_uid": _uid(case_id, "frame", first.FrameOfReferenceUID),
        "image_orientation_patient": grid.iop.ravel().tolist(), "pixel_spacing_mm": (grid.spacing * step).tolist(),
        "rows": (shape[1] - 1) // int(step[0]) + 1, "columns": (shape[2] - 1) // int(step[1]) + 1,
        "slices": [], "meshes": [], "landmarks": [], "window_presets": [
            {"id": "soft-tissue", "label": "Soft tissue", "voi": {"lower": -160, "upper": 240}},
            {"id": "wide", "label": "Wide", "voi": {"lower": -1024, "upper": 1024}},
        ],
    }
    if any("lung" in name.lower() for name in volumes):
        manifest["window_presets"].append({"id": "lung", "label": "Lung", "voi": {"lower": -1350, "upper": 150}})
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    current = out / "manifest.json"
    previous = json.loads(current.read_bytes()) if current.is_file() else {}
    if previous and previous.get("case_id") != case_id:
        raise ValueError(f"Output directory already contains a different case: {out}")
    with TemporaryDirectory(dir=out, prefix=".build-") as tmp:
        stage = Path(tmp)
        points, bounds = {}, []
        for name, mask in sorted(volumes.items()):
            roi = _bounds(mask)
            offset = np.array([s.start - 1 for s in roi])
            padded = np.pad(mask[roi], 1, constant_values=False)
            if name in target_meshes:
                points[name] = _landmark(padded, offset, grid, step)
            path = stage / f"{name}.json"
            bounds.append(_mesh(path, padded, offset, grid))
            mesh = {"id": name, "url": publish_asset(stage, path, "meshes"), "opacity": 0.24 if name in translucent else 1.0}
            if name in colors:
                mesh["color"] = colors[name]
            manifest["meshes"].append(mesh)
        lo, hi = np.array(bounds).transpose(1, 0, 2)
        manifest["scene_origin_lps_mm"] = ((lo.min(axis=0) + hi.max(axis=0)) / 2).tolist()
        for target_id, label, mesh_id in targets:
            landmark = {"id": target_id, "label": label, "lps_mm": grid.lps(points[mesh_id]).tolist()}
            if target_id in aliases:
                landmark["aliases"] = list(aliases[target_id])
            manifest["landmarks"].append(landmark)

        selected = _select_planes(depths, points.values())
        gaps = np.diff(depths[selected])
        gap = float(gaps.mean()) if len(gaps) and np.allclose(gaps, gaps[0], rtol=0, atol=1e-5) else None
        signature = hashlib.sha256("\n".join(headers[i].SOPInstanceUID for i in selected).encode()).hexdigest()
        series = _uid(case_id, "series", first.SeriesInstanceUID, step.tolist(), signature)
        manifest["series_uid"] = series
        patient = "SV-" + _uid(case_id, "patient", first.StudyInstanceUID).split(".")[-1]
        for ordinal, z in enumerate(selected, 1):
            sop = _uid(series, "instance", headers[z].SOPInstanceUID)
            path = stage / f"{z + 1:04d}.dcm"
            _write_slice(path, dcmread(ct_files[z]), manifest=manifest, grid=grid, step=step, source_z=z,
                         ordinal=ordinal, sop=sop, patient=patient, gap=gap)
            manifest["slices"].append({"sop_instance_uid": sop, "image_position_lps_mm": grid.origins[z].tolist(),
                                       "url": publish_asset(stage, path, "slices")})

        manifest["asset_revision"] = asset_revision(stage, manifest)
        index = stage / "manifest.json"
        index.write_text(json.dumps(manifest, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        # Complete the immutable payload before atomically switching the live index.
        for asset in [*manifest["slices"], *manifest["meshes"]]:
            dest = out / asset["url"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            (stage / asset["url"]).replace(dest)
        index.replace(current)
        _retire_assets(out, _asset_paths(previous) - _asset_paths(manifest))
