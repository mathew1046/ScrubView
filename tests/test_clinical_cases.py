"""Offline checks on the published TCIA teaching cases. No generator or API imports.

The LPS probes below were measured in the original TCIA SEG pixels / RTSTRUCT
contours, independently of the teaching meshes. They are interior witnesses,
not prescribed landmark coordinates or a claim of full segmentation accuracy.
Set SCRUBVIEW_SOURCE_CACHE to an extracted TCIA cache to also check every
published CT pixel and the actual saved landmarks against the originals. No
test downloads data.
"""

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pytest
from pydicom import dcmread
from pydicom.pixels import pixel_array
from pydicom.uid import CTImageStorage, ExplicitVRLittleEndian, UID
from skimage.measure import points_in_poly


CASES_DIR = Path(__file__).resolve().parents[1] / "web/public/cases"
MM_TOL = 1e-3  # Decimal-string CT positions and JSON vertices are rounded in mm.


@dataclass(frozen=True)
class Reference:
    collection: str
    patient: str
    author: str
    doi: str
    license: str
    ct_series: str
    annotation_series: str
    # Primary target first. target ID -> (original SegmentLabel/ROIName, LPS mm)
    probes: dict[str, tuple[str, tuple[float, float, float]]]


# Kidney/lung sidedness is patient L/R. For KiTS the source uses one bilateral
# Kidney segment. At z=713.1 its two disconnected components have opposite x.
REFERENCES = {
    "kidney": Reference(
        "C4KC-KiTS", "KiTS-00004", "Heller", "10.7937/TCIA.2019.IX49E8NX", "CC BY 3.0",
        "1.3.6.1.4.1.14519.5.2.1.6919.4624.132429867342434000016984460248",
        "1.2.276.0.7230010.3.1.3.0.74469.1588583230.487863",
        {"renal-mass": ("Mass", (124.140625, 182.1328125, 713.099976)),
         "left-kidney": ("Kidney", (96.796875, 191.8984375, 713.099976)),
         "right-kidney": ("Kidney", (-78.0078125, 186.0390625, 713.099976))},
    ),
    "liver": Reference(
        "HCC-TACE-Seg", "HCC_002", "Moawad", "10.7937/TCIA.5FNA-0924", "CC BY 4.0",
        "1.3.6.1.4.1.14519.5.2.1.1706.8374.291108858467809891631011685789",
        "1.2.276.0.7230010.3.1.3.8323329.737.1600928582.74386",
        {"liver-mass": ("Mass", (-104.4375, 20.3125, -142.5)),
         "portal-vein": ("Portal vein", (-69.28125, -21.875, -162.5)),
         "liver": ("Liver", (-55.21875, -40.625, -142.5)),
         "aorta": ("Abdominal aorta", (-2.09375, 4.6875, -165.0))},
    ),
    "chest": Reference(
        "LCTSC", "LCTSC-Train-S1-001", "Yang", "10.7937/K9/TCIA.2017.3R3FVZ08", "CC BY 3.0",
        "1.3.6.1.4.1.14519.5.2.1.7014.4598.330486033168582850130357263530",
        "1.3.6.1.4.1.14519.5.2.1.7014.4598.267594131248797648024467762948",
        {"heart": ("Heart", (31.73828125, -248.12890625, -508.0)),
         "left-lung": ("Lung_L", (68.84765625, -147.54296875, -508.0)),
         "right-lung": ("Lung_R", (-60.05859375, -171.95703125, -508.0))},
    ),
}


# Sparse HU witnesses, read from the original CTs (not the teaching DICOMs).
# Native 512×512 axial grids; each record is IPP[0], z step, in-plane spacing,
# then selected native plane indices -> HU at the asymmetric (row, col) pairs.
# Use end planes and a target-region plane; selection may omit interior planes.
SOURCE_RC = np.array([(0, 0), (56, 352), (144, 352), (200, 160), (240, 272),
                      (304, 400), (360, 112), (400, 224), (432, 432)])
SOURCE_CT = {
    "kidney": ((-245, -104, 633.099976), 4, .9765625, {
        0: (-1024, -1004, -39, -109, -100, -119, -109, -92, -260),
        20: (-1024, -1024, -180, 15, 55, -103, -93, -765, -122),
        63: (-1024, -1000, 208, -881, -71, -91, 14, -770, -9)}),
    "liver": ((-206, -200, -330), 2.5, .78125, {  # Acquisition 2.
        0: (-1024, -81, -81, -81, 572, -85, -83, -978, -919),
        75: (-1024, -1024, -68, 77, 74, 115, 26, -84, -938),
        108: (-1024, -1006, 64, -785, 132, -758, -58, -45, -938)}),
    "chest": ((-249.51171875, -440.51171875, -655), 3, .9765625, {
        0: (-1000, -992, -675, 24, -19, -122, -998, -958, -912),
        50: (-1000, -987, -938, -827, 93, -125, -991, -965, -924),
        139: (-1000, -998, -984, -1000, 188, -1000, -256, -934, -930)}),
}

# The teaching writer creates a fresh, deliberately minimal public header. A
# new attribute needs review even if it isn't on a list of common PHI fields:
# free text, nested sequences, private tags and overlays can all carry identity.
CLINICAL_TAGS = frozenset("""
    ImageType SOPClassUID SOPInstanceUID StudyDate StudyTime AccessionNumber Modality Manufacturer
    ReferringPhysicianName PatientName PatientID PatientBirthDate PatientSex PatientIdentityRemoved DeidentificationMethod
    SliceThickness KVP SpacingBetweenSlices PatientPosition StudyInstanceUID SeriesInstanceUID StudyID
    SeriesNumber AcquisitionNumber InstanceNumber ImagePositionPatient ImageOrientationPatient
    FrameOfReferenceUID PositionReferenceIndicator SamplesPerPixel PhotometricInterpretation Rows Columns
    PixelSpacing BitsAllocated BitsStored HighBit PixelRepresentation PixelPaddingValue PixelPaddingRangeLimit
    BurnedInAnnotation WindowCenter WindowWidth RescaleIntercept RescaleSlope RescaleType PixelData
""".split())
FILE_META_TAGS = frozenset("""
    FileMetaInformationGroupLength FileMetaInformationVersion MediaStorageSOPClassUID MediaStorageSOPInstanceUID
    TransferSyntaxUID ImplementationClassUID ImplementationVersionName
""".split())


def load_case(case_id):
    manifest = json.loads((CASES_DIR / case_id / "manifest.json").read_bytes())
    assert manifest["case_id"] == case_id
    return manifest


@pytest.fixture(scope="module", params=list(REFERENCES))
def case(request):
    return load_case(request.param)


def test_original_collection_and_license(case):
    ref = REFERENCES[case["case_id"]]
    src = case["source"]
    assert (src["collection"], src["case_id"], src["license"]) == (ref.collection, ref.patient, ref.license)
    assert ref.author in src["attribution"] and "Cancer Imaging Archive" in src["attribution"]
    assert ref.doi.casefold() in (src["url"] + " " + src["attribution"]).casefold()
    assert src["url"].rstrip("/").lower() in {
        f"https://doi.org/{ref.doi.lower()}",
        f"https://www.cancerimagingarchive.net/collection/{ref.collection.lower()}",
    }
    assert f"https://creativecommons.org/licenses/by/{ref.license.rsplit(' ', 1)[1]}/" in src["attribution"]


def test_content_addressed_assets_and_revision(case):
    directory = CASES_DIR / case["case_id"]
    revision = {k: v for k, v in case.items() if k != "asset_revision"}
    digest = hashlib.sha256(json.dumps(revision, sort_keys=True, separators=(",", ":")).encode())
    expected_assets = set()
    for group, suffix in (("slices", "dcm"), ("meshes", "json")):
        for entry in case[group]:
            url = entry["url"]
            pin = re.fullmatch(rf"(?:\./)?assets/([a-f0-9]{{64}})/{group}/[\w-]+\.{suffix}", url)
            assert pin, url
            path = directory / url
            data = path.read_bytes()
            assert hashlib.sha256(data).hexdigest() == pin[1], url
            assert path not in expected_assets, url
            expected_assets.add(path)
            digest.update(data)
    assert case["asset_revision"] == "sha256:" + digest.hexdigest()
    assert {p for p in (directory / "assets").rglob("*") if p.is_file()} == expected_assets
    assert set(directory.rglob("*.dcm")) == {p for p in expected_assets if p.suffix == ".dcm"}


def test_unique_derived_imaging_uids():
    seen = set()
    for case_id in REFERENCES:
        m = load_case(case_id)
        uids = [m["study_uid"], m["series_uid"], m["frame_of_reference_uid"],
                *(s["sop_instance_uid"] for s in m["slices"])]
        assert all(UID(u).is_valid for u in uids)
        assert len(set(uids)) == len(uids) and seen.isdisjoint(uids), case_id
        # In these three releases every source CT study/series/frame/SOP was
        # assigned by TCIA. Derived objects must not reuse their identifiers.
        assert not any(u.startswith("1.3.6.1.4.1.14519.") for u in uids), case_id
        assert REFERENCES[case_id].annotation_series not in uids
        seen.update(uids)


def test_sampled_grid_and_hu_against_original_tcia_measurements(case):
    key = case["case_id"]
    origin, dz, pitch, profiles = SOURCE_CT[key]
    origins = np.array([s["image_position_lps_mm"] for s in case["slices"]])
    np.testing.assert_allclose(origins[:, :2] - origin[:2], 0, rtol=0, atol=MM_TOL)
    native_z = (origins[:, 2] - origin[2]) / dz
    np.testing.assert_allclose(native_z, native_z.round(), rtol=0, atol=MM_TOL / dz)
    planes = dict(zip(native_z.round().astype(int), case["slices"], strict=True))
    assert min(planes) == min(profiles) and max(planes) == max(profiles)
    # CT is published by point sampling, keeping native pixel (0,0), but its
    # sampling strides need not be one or equal. No fixed derived dimensions.
    stride = np.array(case["pixel_spacing_mm"]) / pitch
    np.testing.assert_allclose(stride, stride.round(), rtol=0, atol=1e-6)
    stride = stride.round().astype(int)
    assert (stride > 0).all()
    np.testing.assert_array_equal([case["rows"], case["columns"]], 511 // stride + 1)
    retained = (SOURCE_RC % stride == 0).all(axis=1)
    assert retained[1:].any(), "Need at least one non-padding source pixel witness"
    r, c = (SOURCE_RC[retained] // stride).T
    for z in profiles.keys() & planes.keys():
        ds = dcmread(CASES_DIR / key / planes[z]["url"])
        hu = ds.pixel_array[r, c].astype(float) * ds.RescaleSlope + ds.RescaleIntercept
        np.testing.assert_array_equal(hu, np.array(profiles[z])[retained], err_msg=f"{key}: original CT plane {z}")


def test_dicom_stack_and_deidentified_headers(case):
    axes = np.asarray(case["image_orientation_patient"]).reshape(2, 3)
    col_axis, row_axis = axes  # First IOP triplet: increasing *column*.
    np.testing.assert_allclose(axes @ axes.T, np.eye(2), rtol=0, atol=1e-6)
    # All three source grids have these axial LPS axes.
    np.testing.assert_allclose(axes, [[1, 0, 0], [0, 1, 0]], rtol=0, atol=1e-6)
    normal = np.cross(col_axis, row_axis)
    spacing = np.asarray(case["pixel_spacing_mm"])
    assert spacing.shape == (2,) and np.all(np.isfinite(spacing) & (spacing > 0))
    slices = case["slices"]
    origins = np.asarray([s["image_position_lps_mm"] for s in slices])
    assert origins.shape == (len(slices), 3) and len(slices) > 1 and np.isfinite(origins).all()
    steps = np.diff(origins, axis=0)
    separations = steps @ normal
    assert np.all(separations > 0), "Manifest planes must be in strict physical order"
    np.testing.assert_allclose(steps @ axes.T, 0, rtol=0, atol=MM_TOL)
    patient_ids = set()
    for ordinal, (origin, item) in enumerate(zip(origins, slices, strict=True), start=1):
        ds = dcmread(CASES_DIR / case["case_id"] / item["url"])
        assert ds.Modality == "CT" and ds.ImageType[0] == "DERIVED"
        assert ds.SOPClassUID == ds.file_meta.MediaStorageSOPClassUID == CTImageStorage
        assert ds.file_meta.TransferSyntaxUID == ExplicitVRLittleEndian
        assert ds.InstanceNumber == ordinal
        assert ds.SOPInstanceUID == ds.file_meta.MediaStorageSOPInstanceUID == item["sop_instance_uid"]
        assert (ds.StudyInstanceUID, ds.SeriesInstanceUID, ds.FrameOfReferenceUID) == (
            case["study_uid"], case["series_uid"], case["frame_of_reference_uid"])
        np.testing.assert_allclose(ds.ImagePositionPatient, origin, rtol=0, atol=MM_TOL)
        np.testing.assert_allclose(ds.ImageOrientationPatient, axes.ravel(), rtol=0, atol=1e-6)
        np.testing.assert_allclose(ds.PixelSpacing, spacing, rtol=0, atol=1e-6)
        if "SpacingBetweenSlices" in ds:
            np.testing.assert_allclose(separations, ds.SpacingBetweenSlices, rtol=0, atol=MM_TOL)
        assert float(ds.SliceThickness) > 0
        assert ds.SamplesPerPixel == 1 and ds.PhotometricInterpretation == "MONOCHROME2"
        assert ds.RescaleType == "HU"
        assert ds.pixel_array.shape == (ds.Rows, ds.Columns) == (case["rows"], case["columns"])
        assert np.isfinite([ds.RescaleSlope, ds.RescaleIntercept]).all() and ds.RescaleSlope != 0
        assert ds.preamble == bytes(128)
        assert {e.keyword for e in ds.iterall()} <= CLINICAL_TAGS, f"{item['sop_instance_uid']}: unexpected element"
        assert {e.keyword for e in ds.file_meta} <= FILE_META_TAGS, "Unexpected file meta element (e.g. site AE title)"
        for field in ("PatientName", "PatientBirthDate", "PatientSex", "StudyID", "StudyDate", "StudyTime",
                      "AccessionNumber", "ReferringPhysicianName", "PositionReferenceIndicator"):
            assert ds[field].is_empty, f"{item['sop_instance_uid']}: {field}"
        assert re.fullmatch(r"SV-\d+", ds.PatientID), "Expected a generated teaching case pseudonym"
        patient_ids.add(ds.PatientID)
        assert ds.PatientIdentityRemoved == "YES" and ds.BurnedInAnnotation == "NO" and ds.Manufacturer == "ScrubView"
        assert ds.DeidentificationMethod == "New identifiers and allowlisted CT attributes"
    assert len(patient_ids) == 1


def section_contains(triangles, point, col_axis, row_axis):
    """Even/odd test on the actual triangle/CT-plane intersection, including its boundary."""
    # The half-open z rule assigns vertices on the plane to one side only.
    # Each crossing triangle gives a segment; components, concavities and
    # holes work without ordering vertices or pairing them with image pixels.
    relative = triangles - point
    z = relative @ np.cross(col_axis, row_axis)
    z[np.abs(z) < 1e-8] = 0
    z_next = np.roll(z, -1, axis=1)
    tri, edge = np.nonzero((z < 0) != (z_next < 0))
    if not len(tri):
        return False
    p = relative[tri, edge]
    q = relative[tri, (edge + 1) % 3]
    t = z[tri, edge] / (z[tri, edge] - z_next[tri, edge])
    xy = (p + t[:, None] * (q - p)) @ np.stack([col_axis, row_axis], axis=1)
    a, b = xy.reshape(-1, 2, 2).transpose(1, 0, 2)
    # Is the origin on a section segment (within serialized coordinate precision)?
    ab = b - a
    length2 = (ab * ab).sum(axis=1)
    u = np.divide(-(a * ab).sum(axis=1), length2, out=np.zeros_like(length2), where=length2 > 0)
    if np.any(np.linalg.norm(a + u.clip(0, 1)[:, None] * ab, axis=1) <= MM_TOL):
        return True
    # Count intersections of the positive x ray; a shared endpoint counts once.
    crosses_ray = (a[:, 1] > 0) != (b[:, 1] > 0)
    a, b = a[crosses_ray], b[crosses_ray]
    x = a[:, 0] + (b[:, 0] - a[:, 0]) * -a[:, 1] / (b[:, 1] - a[:, 1])
    return np.count_nonzero(x > 0) % 2 == 1


def test_target_meshes_and_saved_slice(case):
    ref = REFERENCES[case["case_id"]]
    landmarks = {p["id"]: np.asarray(p["lps_mm"]) for p in case["landmarks"]}
    meshes = {m["id"]: m for m in case["meshes"]}
    assert len(landmarks) == len(case["landmarks"]) and len(meshes) == len(case["meshes"])
    assert next(iter(landmarks)) == next(iter(ref.probes)), "Opening slice must show the requested primary target"
    assert ref.probes.keys() <= landmarks.keys() <= meshes.keys()
    col_axis, row_axis = np.reshape(case["image_orientation_patient"], (2, 3))
    normal = np.cross(col_axis, row_axis)
    origins = np.array([s["image_position_lps_mm"] for s in case["slices"]])
    native_origin, dz, pitch, profiles = SOURCE_CT[case["case_id"]]
    # An end cap may extend half a native voxel beyond the first/last center.
    low = np.array(native_origin) - np.array([pitch, pitch, dz]) / 2
    high = low + np.array([512 * pitch, 512 * pitch, (max(profiles) + 1) * dz])
    scene_origin = np.asarray(case["scene_origin_lps_mm"])
    assert scene_origin.shape == (3,) and np.isfinite(scene_origin).all()
    colors = set()
    for target, mesh in meshes.items():
        assert re.fullmatch(r"#[a-fA-F0-9]{6}", mesh["color"]), target
        assert 0 < mesh.get("opacity", 1) <= 1, target
        colors.add(mesh["color"].lower())
        payload = json.loads((CASES_DIR / case["case_id"] / mesh["url"]).read_bytes())
        vertices = np.asarray(payload["positions"])
        indices = np.asarray(payload["indices"])
        assert vertices.ndim == indices.ndim == 1 and vertices.size % 3 == indices.size % 3 == 0
        assert vertices.dtype.kind in "iuf" and np.isfinite(vertices).all(), target
        assert indices.dtype.kind in "iu" and indices.size > 0, target
        vertices, faces = vertices.reshape(-1, 3), indices.reshape(-1, 3)
        assert 0 <= faces.min() <= faces.max() < len(vertices), target
        assert np.all((vertices >= low - MM_TOL) & (vertices <= high + MM_TOL)), f"{target}: outside CT in LPS"
        triangles = vertices[faces]
        a, b, c = triangles.transpose(1, 0, 2)
        collapsed = np.count_nonzero(np.linalg.norm(np.cross(b - a, c - a), axis=1) == 0)
        assert collapsed == 0, f"{target}: {collapsed} collapsed triangles"
        # For a closed oriented solid every directed edge has a reverse. Weld
        # coincident seam vertices for this check; there is no required tessellation.
        _, positions = np.unique(vertices, axis=0, return_inverse=True)
        f = positions[faces]
        starts, ends = f.ravel(), np.roll(f, -1, axis=1).ravel()
        np.testing.assert_array_equal(np.sort(starts * len(vertices) + ends), np.sort(ends * len(vertices) + starts),
                                      err_msg=f"{target}: open boundary or inconsistent winding")
        assert np.sum((a - vertices[0]) * np.cross(b - a, c - a)) > 0, f"{target}: nonpositive signed volume"
        if target in ref.probes:
            # These specific interior probes are mutually exclusive in the source
            # labels/components; this also rejects a copy of one enclosing blanket mesh.
            for label, (_, known_lps) in ref.probes.items():
                assert section_contains(triangles, known_lps, col_axis, row_axis) == (label == target), (
                    f"{target}: unexpected membership at TCIA probe for {label}")
        if target in landmarks:
            point = landmarks[target]
            assert point.shape == (3,) and np.isfinite(point).all(), target
            distances = (point - origins) @ normal
            assert distances[0] >= -MM_TOL and distances[-1] <= MM_TOL, f"{target}: outside stack"
            k = np.argmin(np.abs(distances))  # nearest plane, ties to earlier SOP
            assert abs(distances[k]) <= MM_TOL, f"{target}: landmark's actual CT plane was not retained"
            delta = point - origins[k]
            rc = np.array([delta @ row_axis, delta @ col_axis]) / case["pixel_spacing_mm"]
            assert np.all(rc >= -0.5) and np.all(rc <= np.array([case["rows"], case["columns"]]) - 0.5)
            assert section_contains(triangles, point, col_axis, row_axis), f"{target}: saved point outside mesh"
            projected = point - distances[k] * normal
            assert section_contains(triangles, projected, col_axis, row_axis), f"{target}: absent at saved slice/marker"
    assert len(colors) == len(meshes), "Targets need distinguishable surface colors"


def original_contains(annotation_path, ann, name, ct, point):
    """Look up an original SEG voxel or test an RTSTRUCT polygon on its *referenced SOP*."""
    if ann.Modality == "SEG":
        number, = [s.SegmentNumber for s in ann.SegmentSequence if s.SegmentLabel == name]
        index, = [i for i, f in enumerate(ann.PerFrameFunctionalGroupsSequence)
                  if f.SegmentIdentificationSequence[0].ReferencedSegmentNumber == number
                  and any(im.ReferencedSOPInstanceUID == ct.SOPInstanceUID
                          for d in f.DerivationImageSequence for im in d.SourceImageSequence)]
        frame = ann.PerFrameFunctionalGroupsSequence[index]
        shared = ann.SharedFunctionalGroupsSequence[0]
        col, row = np.reshape(shared.PlaneOrientationSequence[0].ImageOrientationPatient, (2, 3))
        d = point - np.array(frame.PlanePositionSequence[0].ImagePositionPatient)
        assert abs(d @ np.cross(col, row)) <= MM_TOL, "Point is off the referenced SEG plane"
        spacing = np.array(shared.PixelMeasuresSequence[0].PixelSpacing)
        r, c = np.rint([d @ row, d @ col] / spacing).astype(int)
        pixels = pixel_array(annotation_path, index=index)
        return 0 <= r < pixels.shape[0] and 0 <= c < pixels.shape[1] and bool(pixels[r, c])

    assert ann.Modality == "RTSTRUCT"
    number, = [s.ROINumber for s in ann.StructureSetROISequence if s.ROIName == name]
    roi, = [s for s in ann.ROIContourSequence if s.ReferencedROINumber == number]
    axes = np.reshape(ct.ImageOrientationPatient, (2, 3))
    rings = [c for c in roi.ContourSequence if any(
        im.ReferencedSOPInstanceUID == ct.SOPInstanceUID for im in c.ContourImageSequence)]
    offsets = [np.reshape(c.ContourData, (-1, 3)) - point for c in rings]
    for d in offsets:
        np.testing.assert_allclose(d @ np.cross(*axes), 0, rtol=0, atol=MM_TOL)
    inside = [points_in_poly(np.zeros((1, 2)), d @ axes.T)[0] for d in offsets]
    if any(c.ContourGeometricType == "CLOSEDPLANAR_XOR" for c in rings):
        assert all(c.ContourGeometricType == "CLOSEDPLANAR_XOR" for c in rings)
        return sum(inside) % 2 == 1
    assert all(c.ContourGeometricType == "CLOSED_PLANAR" for c in rings)
    return any(inside)


def test_pixels_and_landmarks_against_cached_tcia_originals(case):
    cache = os.environ.get("SCRUBVIEW_SOURCE_CACHE")
    if not cache:
        pytest.skip("Optional: set SCRUBVIEW_SOURCE_CACHE to extracted source series; no downloads")
    ref = REFERENCES[case["case_id"]]
    root = Path(cache).expanduser()
    assert root.is_dir(), f"No such TCIA cache: {root}"
    ct_dir, ann_dir = root / ref.ct_series, root / ref.annotation_series
    if not ct_dir.exists() and not ann_dir.exists():
        pytest.skip(f"{ref.patient} is not in the supplied source cache")
    annotation_path, = ann_dir.glob("*.dcm")
    ann = dcmread(annotation_path, stop_before_pixels=True)
    assert (ann.PatientID, ann.SeriesInstanceUID) == (ref.patient, ref.annotation_series)
    cts = [dcmread(p, stop_before_pixels=True) for p in ct_dir.glob("*.dcm")]
    # HCC_002 has two acquisitions per position in this series. Use the one
    # chosen for the teaching CT, never an unreferenced same-z series/phase.
    if case["case_id"] == "liver":
        cts = [ds for ds in cts if ds.AcquisitionNumber == 2]
    assert cts and all((ds.SOPClassUID, ds.SeriesInstanceUID, ds.StudyInstanceUID, ds.PatientID) == (
        CTImageStorage, ref.ct_series, ann.StudyInstanceUID, ref.patient) for ds in cts)
    if ann.Modality == "SEG":
        assert ann.ReferencedSeriesSequence[0].SeriesInstanceUID == ref.ct_series
        frame = ann.FrameOfReferenceUID
    else:
        source_frame, = ann.ReferencedFrameOfReferenceSequence
        series, = source_frame.RTReferencedStudySequence[0].RTReferencedSeriesSequence
        assert series.SeriesInstanceUID == ref.ct_series
        frame = source_frame.FrameOfReferenceUID
    assert all(ds.FrameOfReferenceUID == frame for ds in cts)
    normal = np.cross(*np.reshape(cts[0].ImageOrientationPatient, (2, 3)))
    cts.sort(key=lambda ds: ds.ImagePositionPatient @ normal)
    depths = np.array([ds.ImagePositionPatient @ normal for ds in cts])
    assert np.all(np.diff(depths) > 0)
    # Match native SOPs by physical plane, not a filename or a shared generated
    # index. Compare decoded HU, allowing different stored integer encodings.
    for item in case["slices"]:
        ds = dcmread(CASES_DIR / case["case_id"] / item["url"])
        ct = cts[np.argmin(abs(depths - ds.ImagePositionPatient @ normal))]
        np.testing.assert_allclose(ds.ImagePositionPatient, ct.ImagePositionPatient, rtol=0, atol=MM_TOL)
        np.testing.assert_allclose(ds.ImageOrientationPatient, ct.ImageOrientationPatient, rtol=0, atol=1e-6)
        stride = np.asarray(ds.PixelSpacing) / ct.PixelSpacing
        np.testing.assert_allclose(stride, stride.round(), rtol=0, atol=1e-6)
        sr, sc = stride.round().astype(int)
        original = pixel_array(ct.filename)[::sr, ::sc].astype(float) * ct.RescaleSlope + ct.RescaleIntercept
        actual = ds.pixel_array.astype(float) * ds.RescaleSlope + ds.RescaleIntercept
        np.testing.assert_array_equal(actual, original, err_msg=f"Source CT {ct.SOPInstanceUID}")
    landmarks = {p["id"]: p["lps_mm"] for p in case["landmarks"]}
    for target, (name, known_lps) in ref.probes.items():
        for kind, point in (("known probe", known_lps), ("saved landmark", landmarks[target])):
            point = np.asarray(point)
            ct = cts[np.argmin(np.abs(depths - (point @ normal)))]
            assert original_contains(annotation_path, ann, name, ct, point), (
                f"{target}: {kind} outside original {name} on CT {ct.SOPInstanceUID}")
