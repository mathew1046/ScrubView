"""Build ScrubView's deterministic synthetic CT stack and LPS surface meshes."""

import argparse
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import NAMESPACE_URL, uuid5

import numpy as np
from pydicom import dcmread
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import CTImageStorage, ExplicitVRLittleEndian
from skimage.measure import marching_cubes


CASE_DIR = Path(__file__).resolve().parents[1] / "web/public/cases/demo-001"
SHAPE = (64, 128, 128)
SPACING = (2.5, 1.2, 0.8)  # slice, row, column
ORIGIN = np.array([-51.2, -76.8, -80.0])
ORIENTATION = np.array([1, 0, 0, 0, 1, 0])
TARGETS = {"alpha": ((36, 22, 87), (6, 8, 10), 110),
           "beta": ((23, 83, 38), (9, 12, 7), 160)}


def uid(name):
    return f"2.25.{uuid5(NAMESPACE_URL, f'urn:scrubview:demo-001:{name}').int}"


def voxel_to_lps(voxels):
    row_dir, col_dir = ORIENTATION.reshape(2, 3)
    axes = np.stack((np.cross(row_dir, col_dir), col_dir, row_dir))
    return np.round(ORIGIN + (np.asarray(voxels) * SPACING) @ axes, 6)


def make_phantom():
    grid = np.ogrid[:SHAPE[0], :SHAPE[1], :SHAPE[2]]

    def ellipsoid(center, radii):
        return sum(((axis - c) / r) ** 2 for axis, c, r in zip(grid, center, radii)) <= 1

    masks = {"body": ellipsoid((31.5, 63.5, 63.5), (29, 56, 58))}
    volume = np.where(masks["body"], 40, -1000).astype("<i2")
    for name, (center, radii, intensity) in TARGETS.items():
        masks[name] = ellipsoid(center, radii)
        volume[masks[name]] = intensity
        volume[center] = 800
    return volume, masks


def write_slice(path, pixels, index, position, sop):
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = CTImageStorage
    meta.MediaStorageSOPInstanceUID = sop
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    meta.ImplementationClassUID = uid("writer")
    meta.ImplementationVersionName = "SCRUBVIEW_1"
    ds = FileDataset(str(path), {}, file_meta=meta, preamble=b"\0" * 128)
    ds.SOPClassUID, ds.SOPInstanceUID = CTImageStorage, sop
    ds.StudyInstanceUID, ds.SeriesInstanceUID = uid("study"), uid("series")
    ds.FrameOfReferenceUID = uid("frame")
    ds.PatientName, ds.PatientID = "Synthetic^Phantom", "DEMO-001"
    ds.PatientBirthDate, ds.PatientSex = "", ""
    ds.StudyID, ds.StudyDate, ds.StudyTime = "DEMO001", "20260101", "000000"
    ds.AccessionNumber, ds.ReferringPhysicianName = "", ""
    ds.StudyDescription, ds.SeriesDescription = "Synthetic training case", "Axial phantom"
    ds.Modality, ds.ImageType = "CT", ["DERIVED", "SECONDARY", "AXIAL"]
    ds.Manufacturer = "ScrubView"
    ds.SeriesNumber, ds.AcquisitionNumber, ds.InstanceNumber = 1, 1, index + 1
    # Required elements with no physical tube, patient pose or anatomical reference.
    ds.KVP = ""
    ds.PatientPosition = ""
    ds.PositionReferenceIndicator = ""
    ds.ImageLaterality = "U"  # The phantom is unpaired.
    ds.ImageOrientationPatient = ORIENTATION.tolist()
    ds.ImagePositionPatient = position
    ds.PixelSpacing = list(SPACING[1:])
    ds.SliceThickness = ds.SpacingBetweenSlices = SPACING[0]
    ds.Rows, ds.Columns = pixels.shape
    ds.SamplesPerPixel, ds.PhotometricInterpretation = 1, "MONOCHROME2"
    ds.BitsAllocated = ds.BitsStored = 16
    ds.HighBit, ds.PixelRepresentation = 15, 1
    ds.RescaleIntercept, ds.RescaleSlope, ds.RescaleType = 0, 1, "HU"
    ds.WindowCenter, ds.WindowWidth = 40, 400
    ds.PixelData = pixels.tobytes(order="C")
    ds.save_as(path, enforce_file_format=True)
    decoded = dcmread(path)
    assert decoded.SOPInstanceUID == decoded.file_meta.MediaStorageSOPInstanceUID == sop
    np.testing.assert_array_equal(decoded.pixel_array, pixels)


def write_mesh(path, mask):
    vertices, faces, _, _ = marching_cubes(mask, level=0.5)
    positions = voxel_to_lps(vertices)
    # Reordering the marching-cubes axes can reverse the triangle winding.
    a, b, c = positions[faces].transpose(1, 0, 2)
    if np.sum(a * np.cross(b, c)) < 0:
        faces = faces[:, ::-1]
    path.write_bytes(json.dumps({
        "positions": positions.ravel().tolist(), "indices": faces.ravel().tolist(),
    }, separators=(",", ":")).encode())


def asset_revision(directory, manifest):
    canonical = {k: v for k, v in manifest.items() if k != "asset_revision"}
    digest = hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode())
    for asset in [*manifest["slices"], *manifest["meshes"]]:
        digest.update((directory / asset["url"]).read_bytes())
    return "sha256:" + digest.hexdigest()


def publish_asset(directory, source, group):
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    url = f"./assets/{digest}/{group}/{source.name}"
    destination = directory / url
    destination.parent.mkdir(parents=True, exist_ok=True)
    source.replace(destination)
    return url


def generate(directory=CASE_DIR):
    directory.mkdir(parents=True, exist_ok=True)
    volume, masks = make_phantom()
    manifest = {
        "case_id": "demo-001", "study_uid": uid("study"), "series_uid": uid("series"),
        "frame_of_reference_uid": uid("frame"), "scene_origin_lps_mm": [0, 0, 0],
        "image_orientation_patient": ORIENTATION.tolist(), "pixel_spacing_mm": list(SPACING[1:]),
        "rows": SHAPE[1], "columns": SHAPE[2], "slices": [], "meshes": [],
        "landmarks": [{"id": name, "label": name.title(), "lps_mm": voxel_to_lps(center).tolist()}
                      for name, (center, _, _) in TARGETS.items()],
        "window_presets": [
            {"id": "soft-tissue", "label": "Soft tissue", "voi": {"lower": -160, "upper": 240}},
            {"id": "wide", "label": "Wide", "voi": {"lower": -1024, "upper": 1024}},
        ],
    }
    # Publish complete files by content hash first, then switch the fixed manifest atomically.
    with TemporaryDirectory(dir=directory, prefix=".build-") as tmp:
        staging = Path(tmp)
        for index, pixels in enumerate(volume):
            file = staging / f"{index + 1:03d}.dcm"
            position = voxel_to_lps([index, 0, 0]).tolist()
            sop = uid(f"slice-{index + 1}")
            write_slice(file, pixels, index, position, sop)
            url = publish_asset(directory, file, "slices")
            manifest["slices"].append({"sop_instance_uid": sop, "image_position_lps_mm": position, "url": url})
        for name, mask in masks.items():
            file = staging / f"{name}.json"
            write_mesh(file, mask)
            url = publish_asset(directory, file, "meshes")
            manifest["meshes"].append({"id": name, "url": url})
        manifest["asset_revision"] = asset_revision(directory, manifest)
        index_file = staging / "manifest.json"
        index_file.write_bytes((json.dumps(manifest, indent=2) + "\n").encode())
        index_file.replace(directory / "manifest.json")
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=CASE_DIR)
    args = parser.parse_args()
    print(generate(args.output)["asset_revision"])
