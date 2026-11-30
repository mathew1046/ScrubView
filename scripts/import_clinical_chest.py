"""Build the chest teaching case from TCIA's LCTSC CT and manual RTSTRUCT.

    python -m scripts.import_clinical_chest

Only derived viewer assets go into --output/chest. Original DICOMs stay in --cache.
"""

import argparse
from collections.abc import Sequence
from pathlib import Path

import numpy as np
from pydicom import dcmread
from pydicom.dataset import Dataset
from pydicom.uid import CTImageStorage, RTStructureSetStorage
from skimage.draw import polygon2mask

if __package__:
    from .clinical_source import DEFAULT_CACHE, fetch_series
else:
    from clinical_source import DEFAULT_CACHE, fetch_series


CASE_DIR = Path(__file__).resolve().parents[1] / "web/public/cases/chest"
PATIENT = "LCTSC-Train-S1-001"
CT_SERIES = "1.3.6.1.4.1.14519.5.2.1.7014.4598.330486033168582850130357263530"
RT_SERIES = "1.3.6.1.4.1.14519.5.2.1.7014.4598.267594131248797648024467762948"
SOURCE = {
    "collection": "LCTSC", "case_id": PATIENT,
    "url": "https://www.cancerimagingarchive.net/collection/lctsc/", "license": "CC BY 3.0",
    "attribution": (
        "Yang, J., Sharp, G., Veeraraghavan, H., Van Elmpt, W., Dekker, A., Lustberg, T., "
        "& Gooding, M. (2017). Data from Lung CT Segmentation Challenge (LCTSC) (Version 3) "
        "[Data set]. The Cancer Imaging Archive. https://doi.org/10.7937/K9/TCIA.2017.3R3FVZ08\n"
        "CC BY 3.0: https://creativecommons.org/licenses/by/3.0/\n"
        "ScrubView derived a downsampled teaching CT, surfaces and landmarks from the published CT and contours."
    ),
}
# Exact source ROI name -> teaching target ID, display label, surface color. Heart opens the case.
STRUCTURES = {
    "Heart": ("heart", "Heart", "#e58c82"),
    "Lung_L": ("left-lung", "Left lung", "#75c9b7"),
    "Lung_R": ("right-lung", "Right lung", "#88afe2"),
}


def ordered_ct(files: list[Path], rt: Dataset) -> list[tuple[Path, Dataset]]:
    """Resolve the complete referenced single-frame CT stack in patient plane order."""
    # In this release the one RTSTRUCT instance has the same UID as its series.
    if (rt.SOPClassUID, rt.SeriesInstanceUID, rt.SOPInstanceUID, rt.PatientID) != (
        RTStructureSetStorage, RT_SERIES, RT_SERIES, PATIENT
    ):
        raise ValueError("Unexpected LCTSC structure set")
    frame, = rt.ReferencedFrameOfReferenceSequence
    study, = frame.RTReferencedStudySequence
    series, = study.RTReferencedSeriesSequence
    if study.ReferencedSOPInstanceUID != rt.StudyInstanceUID or series.SeriesInstanceUID != CT_SERIES:
        raise ValueError("The structure set does not reference this CT study/series")

    ct = [(p, dcmread(p, stop_before_pixels=True)) for p in files]
    refs = {im.ReferencedSOPInstanceUID for im in series.ContourImageSequence}
    if not ct or len(ct) != len(refs) or {ds.SOPInstanceUID for _, ds in ct} != refs:
        raise ValueError("CT instances do not match the full image set referenced by the RTSTRUCT")

    first = ct[0][1]
    axes = np.asarray(first.ImageOrientationPatient, dtype=float).reshape(2, 3)
    if not np.allclose(axes @ axes.T, np.eye(2), rtol=0, atol=1e-6):
        raise ValueError("CT direction cosines are not orthonormal")
    for _, ds in ct:
        if (ds.SOPClassUID, ds.PatientID, ds.StudyInstanceUID, ds.SeriesInstanceUID, ds.FrameOfReferenceUID) != (
            CTImageStorage, PATIENT, rt.StudyInstanceUID, CT_SERIES, frame.FrameOfReferenceUID
        ):
            raise ValueError("CT and RTSTRUCT patient, study, series or frame mismatch")
        if (
            getattr(ds, "NumberOfFrames", 1) != 1 or (ds.Rows, ds.Columns) != (first.Rows, first.Columns)
            or ds.PixelSpacing != first.PixelSpacing or min(ds.PixelSpacing) <= 0
            or ds.ImageOrientationPatient != first.ImageOrientationPatient
        ):
            raise ValueError("Inconsistent CT image grid")

    normal = np.cross(*axes)
    ct.sort(key=lambda item: np.dot(item[1].ImagePositionPatient, normal))
    distances = np.array([np.dot(ds.ImagePositionPatient, normal) for _, ds in ct])
    if not np.all(np.isfinite(distances)) or not np.all(np.diff(distances) > 0):
        raise ValueError("Invalid or coincident CT planes")
    return ct


def rasterize(contours: Sequence[Dataset], shape: tuple[int, int, int],
              by_sop: dict[str, tuple[int, Dataset]]) -> np.ndarray:
    """Sample referenced planar contours at integer CT voxel centers (slice, row, column)."""
    kinds = {c.ContourGeometricType for c in contours}
    if kinds not in ({"CLOSED_PLANAR"}, {"CLOSEDPLANAR_XOR"}):
        raise ValueError(f"Unsupported or mixed contour geometric types: {kinds}")
    mask = np.zeros(shape, dtype=bool)
    for c in contours:
        image, = c.ContourImageSequence
        if image.ReferencedSOPClassUID != CTImageStorage or image.ReferencedSOPInstanceUID not in by_sop:
            raise ValueError("Contour does not reference an input CT image")
        z, ds = by_sop[image.ReferencedSOPInstanceUID]
        points = np.asarray(c.ContourData, dtype=float).reshape(-1, 3)
        if len(points) != c.NumberOfContourPoints or len(points) < 3 or not np.isfinite(points).all():
            raise ValueError("Invalid closed contour vertices")
        delta = points - ds.ImagePositionPatient
        # IOP's first triplet points along *increasing columns*, its second along increasing rows.
        col_axis, row_axis = np.asarray(ds.ImageOrientationPatient, dtype=float).reshape(2, 3)
        if np.max(np.abs(delta @ np.cross(col_axis, row_axis))) > 0.001:  # mm, DS rounding tolerance
            raise ValueError(f"Contour lies off its referenced CT plane {ds.SOPInstanceUID}")
        rc = np.column_stack((delta @ row_axis, delta @ col_axis)) / ds.PixelSpacing
        if np.any(rc < -0.5) or np.any(rc > np.array(shape[1:]) - 0.5):
            raise ValueError("Contour extends outside the source image grid")
        # DICOM PS3.3 C.8.8.6.3: a keyhole is a single polygon; do not fill its hole.
        # Only explicitly XOR-encoded rings toggle membership across contours on a plane.
        polygon = polygon2mask(shape[1:], rc)
        if c.ContourGeometricType == "CLOSEDPLANAR_XOR":
            mask[z] ^= polygon
        else:
            mask[z] |= polygon
    if not mask.any():
        raise ValueError("Referenced contours produced an empty structure")
    return mask


def source_masks(ct_files: list[Path], rt: Dataset) -> tuple[list[Path], dict[str, np.ndarray]]:
    ct = ordered_ct(ct_files, rt)
    first = ct[0][1]
    shape = (len(ct), first.Rows, first.Columns)
    by_sop = {ds.SOPInstanceUID: (z, ds) for z, (_, ds) in enumerate(ct)}
    volumes = {}
    for name, (target_id, _, _) in STRUCTURES.items():
        roi, = [r for r in rt.StructureSetROISequence if r.ROIName == name]
        if roi.ReferencedFrameOfReferenceUID != first.FrameOfReferenceUID:
            raise ValueError(f"{name} is in a different patient coordinate frame")
        item, = [r for r in rt.ROIContourSequence if r.ReferencedROINumber == roi.ROINumber]
        volumes[target_id] = rasterize(item.ContourSequence, shape, by_sop)
    return [p for p, _ in ct], volumes


def generate(out: Path = CASE_DIR, cache: Path = DEFAULT_CACHE):
    if __package__:
        from .clinical_assets import write_case
    else:
        from clinical_assets import write_case

    rt_file, = fetch_series(RT_SERIES, cache)
    paths, volumes = source_masks(fetch_series(CT_SERIES, cache), dcmread(rt_file))
    return write_case(
        out=out, case_id="chest", title="Chest CT: lungs and heart", ct_files=paths, volumes=volumes,
        targets=[(target_id, label, target_id) for target_id, label, _ in STRUCTURES.values()],
        colors={target_id: color for target_id, _, color in STRUCTURES.values()}, translucent=set(),
        aliases={"heart": ["cardiac"]}, source=SOURCE,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=CASE_DIR.parent, help="Destination cases directory")
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE, help="External NBIA download cache")
    args = parser.parse_args()
    generate(args.output / "chest", args.cache)
    print(f"Wrote {args.output / 'chest' / 'manifest.json'}")
