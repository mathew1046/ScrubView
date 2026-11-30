"""Checks on the published imaging assets, independent of the API."""

import hashlib
import json
from pathlib import Path

import numpy as np
from pydicom import dcmread
from pydicom.uid import CTImageStorage, ExplicitVRLittleEndian

from scripts.make_demo_case import CASE_DIR, TARGETS, asset_revision, generate


def manifest():
    return json.loads((CASE_DIR / "manifest.json").read_bytes())


def test_stack_pixels_and_patient_geometry():
    case = manifest()
    assert len(case["slices"]) == len({s["sop_instance_uid"] for s in case["slices"]}) == 64
    assert case["rows"] == case["columns"] == 128
    assert case["pixel_spacing_mm"] == [1.2, 0.8]
    assert case["image_orientation_patient"] == [1, 0, 0, 0, 1, 0]
    slices = []
    for k, item in enumerate(case["slices"]):
        ds = dcmread(CASE_DIR / item["url"])
        assert ds.SOPInstanceUID == ds.file_meta.MediaStorageSOPInstanceUID == item["sop_instance_uid"]
        assert ds.SOPClassUID == ds.file_meta.MediaStorageSOPClassUID == CTImageStorage
        assert ds.file_meta.TransferSyntaxUID == ExplicitVRLittleEndian
        assert (ds.StudyInstanceUID, ds.SeriesInstanceUID, ds.FrameOfReferenceUID) == (
            case["study_uid"], case["series_uid"], case["frame_of_reference_uid"])
        assert ds.Manufacturer == "ScrubView"
        assert (ds.SeriesNumber, ds.AcquisitionNumber, ds.InstanceNumber) == (1, 1, k + 1)
        for keyword in ("KVP", "PatientPosition", "PositionReferenceIndicator"):
            assert ds[keyword].is_empty
        assert ds.ImageLaterality == "U"
        assert list(ds.ImageOrientationPatient) == case["image_orientation_patient"]
        assert list(ds.ImagePositionPatient) == item["image_position_lps_mm"] == [-51.2, -76.8, -80 + k * 2.5]
        assert list(ds.PixelSpacing) == [1.2, 0.8]
        assert ds.PhotometricInterpretation == "MONOCHROME2"
        assert (ds.BitsAllocated, ds.BitsStored, ds.HighBit, ds.PixelRepresentation) == (16, 16, 15, 1)
        assert (ds.RescaleSlope, ds.RescaleIntercept, ds.WindowCenter, ds.WindowWidth) == (1, 0, 40, 400)
        assert ds.pixel_array.dtype == np.int16
        slices.append(ds.pixel_array)
    volume = np.stack(slices)
    grid = np.indices((64, 128, 128), dtype=float)
    expected = np.full(volume.shape, -1000, dtype=np.int16)
    for center, radii, hu in [((31.5, 63.5, 63.5), (29, 56, 58), 40),
                              ((36, 22, 87), (6, 8, 10), 110), ((23, 83, 38), (9, 12, 7), 160)]:
        offsets = (grid - np.array(center)[:, None, None, None]) / np.array(radii)[:, None, None, None]
        expected[np.sum(offsets ** 2, axis=0) <= 1] = hu
    expected[36, 22, 87] = expected[23, 83, 38] = 800
    np.testing.assert_array_equal(volume, expected)
    assert {p["id"]: p["lps_mm"] for p in case["landmarks"]} == {
        "alpha": [18.4, -50.4, 10], "beta": [-20.8, 22.8, -22.5]}


def test_meshes_are_the_same_voxel_boundaries_in_lps():
    case = manifest()
    assert {m["id"] for m in case["meshes"]} == {"body", "alpha", "beta"}
    volume = np.stack([dcmread(CASE_DIR / s["url"]).pixel_array for s in case["slices"]])
    k, r, c = np.ogrid[:64, :128, :128]
    # Some target voxels cross the enclosing ellipsoid's surface.
    body = ((k - 31.5) / 29) ** 2 + ((r - 63.5) / 56) ** 2 + ((c - 63.5) / 58) ** 2 <= 1
    for mesh in case["meshes"]:
        surface = json.loads((CASE_DIR / mesh["url"]).read_bytes())
        vertices = np.reshape(surface["positions"], (-1, 3))
        faces = np.reshape(surface["indices"], (-1, 3))
        assert faces.min() == 0 and faces.max() == len(vertices) - 1
        a, b, c = vertices[faces].transpose(1, 0, 2)
        assert np.sum(a * np.cross(b, c)) > 0
        indices = ((vertices - [-51.2, -76.8, -80]) / [0.8, 1.2, 2.5])[:, ::-1].round(6)
        assert np.all(np.sum(indices % 1 == 0.5, axis=1) == 1)
        low, high = tuple(np.floor(indices).astype(int).T), tuple(np.ceil(indices).astype(int).T)
        mask = {"body": body, "alpha": volume == 110, "beta": volume == 160}[mesh["id"]]
        assert np.all(mask[low] != mask[high])


def test_rebuild_matches_published_asset_revision(tmp_path):
    case = manifest()
    assert generate(tmp_path) == case
    assert asset_revision(CASE_DIR, case) == case["asset_revision"]


def test_published_asset_urls_pin_the_bytes():
    case = manifest()
    paths = {Path("manifest.json")}
    for group in ("slices", "meshes"):
        for item in case[group]:
            path = Path(item["url"])
            digest = hashlib.sha256((CASE_DIR / path).read_bytes()).hexdigest()
            assert path == Path("assets", digest, group, path.name)
            paths.add(path)
    assert {p.relative_to(CASE_DIR) for p in CASE_DIR.rglob("*") if p.is_file()} == paths


def test_redeploy_never_reuses_old_urls_for_changed_pixels_or_meshes(tmp_path, monkeypatch):
    old = generate(tmp_path)
    # Move the fiducial and its surface without changing the demo SOP instance UIDs.
    _, radii, hu = TARGETS["alpha"]
    monkeypatch.setitem(TARGETS, "alpha", ((36, 22, 88), radii, hu))
    new = generate(tmp_path)
    assert new["asset_revision"] != old["asset_revision"]
    for group in ("slices", "meshes"):
        assert any(a["url"] != b["url"] for a, b in zip(old[group], new[group], strict=True))
        for item in old[group]:
            # An open tab may get a 404 if old assets were pruned, but never new bytes.
            path = tmp_path / item["url"]
            if path.exists():
                assert path.read_bytes() == (CASE_DIR / item["url"]).read_bytes()
