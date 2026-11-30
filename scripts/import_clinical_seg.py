"""Build the kidney and liver cases from TCIA CT and DICOM SEG series.

    python -m scripts.import_clinical_seg --case kidney --cache /tmp/opencode/scrubview-clinical-sources

Only derived viewer assets go into --output/<case>. Source archives/instances stay in --cache.
"""

import argparse
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from pydicom import dcmread
from pydicom.dataset import Dataset
from pydicom.pixels import iter_pixels
from pydicom.uid import CTImageStorage, SegmentationStorage
from scipy import ndimage

if __package__:
    from .clinical_source import DEFAULT_CACHE, ROOT, fetch_series
else:
    from clinical_source import DEFAULT_CACHE, ROOT, fetch_series


@dataclass(frozen=True)
class Target:
    id: str
    label: str
    color: str
    aliases: tuple[str, ...] = ()
    translucent: bool = False


@dataclass(frozen=True)
class Case:
    title: str
    source: dict[str, str]
    ct_uid: str
    seg_uid: str
    slice_count: int
    segments: dict[str, str]  # Published SegmentLabel -> mask ID before splitting bilateral kidneys.
    targets: tuple[Target, ...]
    acquisition: int | None = None


CASES = {
    "kidney": Case(
        title="Kidneys and renal mass",
        source={
            "collection": "C4KC-KiTS", "case_id": "KiTS-00004", "license": "CC BY 3.0",
            "url": "https://www.cancerimagingarchive.net/collection/c4kc-kits/",
            "attribution": (
                "Heller, N., Sathianathen, N., Kalapara, A., Walczak, E., Moore, K., Kaluzniak, H., "
                "Rosenberg, J., Blake, P., Rengel, Z., Oestreich, M., Dean, J., Tradewell, M., Shah, A., "
                "Tejpaul, R., Edgerton, Z., Peterson, M., Raza, S., Regmi, S., Papanikolopoulos, N., "
                "& Weight, C. (2019). Data from C4KC-KiTS [Data set]. The Cancer Imaging Archive. "
                "https://doi.org/10.7937/TCIA.2019.IX49E8NX\nCC BY 3.0: https://creativecommons.org/licenses/by/3.0/\n"
                "ScrubView downsampled the arterial CT, separated the published bilateral kidney mask by "
                "anatomical side, and derived surfaces and navigation landmarks from the segmentations."
            ),
        },
        ct_uid="1.3.6.1.4.1.14519.5.2.1.6919.4624.132429867342434000016984460248",
        seg_uid="1.2.276.0.7230010.3.1.3.0.74469.1588583230.487863", slice_count=64,
        segments={"Kidney": "kidneys", "Mass": "renal-mass"},
        targets=(Target("renal-mass", "Renal mass", "#ffae68",
                        ("mass", "tumor", "tumour", "renal tumor", "renal tumour", "kidney mass")),
                 Target("left-kidney", "Left kidney", "#62c6b3", ("kidney left",), translucent=True),
                 Target("right-kidney", "Right kidney", "#8bc9ca", ("kidney right",), translucent=True)),
    ),
    "liver": Case(
        title="Liver mass and vessels",
        source={
            "collection": "HCC-TACE-Seg", "case_id": "HCC_002", "license": "CC BY 4.0",
            "url": "https://www.cancerimagingarchive.net/collection/hcc-tace-seg/",
            "attribution": (
                "Moawad, A. W., Fuentes, D., Morshid, A., Khalaf, A. M., Elmohr, M. M., Abusaif, A., "
                "Hazle, J. D., Kaseb, A. O., Hassan, M., Mahvash, A., Szklaruk, J., Qayyom, A., & Elsayes, K. "
                "(2021). Multimodality annotated HCC cases with and without advanced imaging segmentation [Data set]. "
                "The Cancer Imaging Archive. https://doi.org/10.7937/TCIA.5FNA-0924\n"
                "CC BY 4.0: https://creativecommons.org/licenses/by/4.0/\n"
                "ScrubView selected and downsampled CT acquisition 2 and derived surfaces and navigation "
                "landmarks from the published segmentations."
            ),
        },
        ct_uid="1.3.6.1.4.1.14519.5.2.1.1706.8374.291108858467809891631011685789",
        seg_uid="1.2.276.0.7230010.3.1.3.8323329.737.1600928582.74386", slice_count=109,
        # The authors segmented the porto-venous phase (doi:10.1038/s41597-023-01928-3).
        # HCC_002 mixes phases in one series: each SEG frame references both images. Pin
        # acquisition 2 (mean portal vein/aorta 164/140 HU; acquisition 1: 96/313 HU).
        acquisition=2,
        segments={"Liver": "liver", "Mass": "liver-mass", "Portal vein": "portal-vein", "Abdominal aorta": "aorta"},
        targets=(Target("liver-mass", "Liver mass", "#ffae68",
                        ("mass", "tumor", "tumour", "liver tumor", "liver tumour", "hepatic mass")),
                 Target("portal-vein", "Portal vein", "#83adff", ("hepatic portal vein",)),
                 Target("liver", "Liver", "#62c6b3", ("liver parenchyma",), translucent=True),
                 Target("aorta", "Abdominal aorta", "#ed8e9e")),
    ),
}


@dataclass(frozen=True)
class Plane:
    origin: np.ndarray
    steps: np.ndarray  # Shape (3, 2): [row, column] pixel increments -> LPS mm.
    normal: np.ndarray

    @classmethod
    def from_dicom(cls, ipp, iop, pixel_spacing):
        origin = np.asarray(ipp, dtype=float)
        # DICOM's first direction cosine triplet points along increasing *column* index.
        axes = np.asarray(iop, dtype=float).reshape(2, 3)
        spacing = np.asarray(pixel_spacing, dtype=float)
        if (origin.shape != (3,) or not np.isfinite(origin).all() or spacing.shape != (2,)
                or not np.isfinite(spacing).all() or not (spacing > 0).all()
                or not np.allclose(axes @ axes.T, np.eye(2), rtol=0, atol=1e-5)):
            raise ValueError("Invalid DICOM image plane geometry")
        normal = np.cross(*axes)
        return cls(origin, axes[::-1].T * spacing, normal / np.linalg.norm(normal))


@dataclass(frozen=True)
class CTSlice:
    path: Path
    uid: str
    plane: Plane
    shape: tuple[int, int]
    acquisition: int | None


def _ct_stack(case: Case, seg: Dataset, files: list[Path]) -> tuple[dict[str, CTSlice], list[CTSlice]]:
    catalog = {}
    for path in files:
        ct = dcmread(path, stop_before_pixels=True)
        if (ct.Modality != "CT" or ct.SOPClassUID != CTImageStorage or ct.SeriesInstanceUID != case.ct_uid
                or ct.StudyInstanceUID != seg.StudyInstanceUID or ct.PatientID != seg.PatientID
                or ct.FrameOfReferenceUID != seg.FrameOfReferenceUID):
            raise ValueError(f"Unexpected CT source series, study, patient or frame of reference: {path}")
        uid = str(ct.SOPInstanceUID)
        if uid in catalog:
            raise ValueError(f"Repeated CT SOP instance: {uid}")
        plane = Plane.from_dicom(ct.ImagePositionPatient, ct.ImageOrientationPatient, ct.PixelSpacing)
        acq = getattr(ct, "AcquisitionNumber", None)
        catalog[uid] = CTSlice(path, uid, plane, (ct.Rows, ct.Columns), int(acq) if acq is not None else None)

    stack = [s for s in catalog.values() if case.acquisition is None or s.acquisition == case.acquisition]
    if len(stack) != case.slice_count:
        raise ValueError(f"Expected {case.slice_count} CT slices in the selected acquisition; found {len(stack)}")
    first = stack[0]
    if any(s.shape != first.shape or not np.allclose(s.plane.steps, first.plane.steps, rtol=0, atol=1e-5)
           for s in stack):
        raise ValueError("Selected CT acquisition does not have a common pixel grid")
    stack.sort(key=lambda s: s.plane.origin @ first.plane.normal)
    distances = np.diff([s.plane.origin @ first.plane.normal for s in stack])
    if min(distances) <= 0.01 or not np.allclose(distances, np.median(distances), rtol=0, atol=0.01):
        raise ValueError("Duplicate planes or inconsistent CT slice spacing in selected acquisition")
    return catalog, stack


def _reference_uids(references, catalog: dict[str, CTSlice]) -> set[str]:
    uids = set()
    for ref in references:
        uid = str(ref.ReferencedSOPInstanceUID)
        if ref.ReferencedSOPClassUID != CTImageStorage or uid not in catalog:
            raise ValueError(f"SEG references an instance outside the source CT: {uid}")
        uids.add(uid)
    return uids


def _group(frame: Dataset, shared: Dataset, name: str) -> Dataset:
    return (getattr(frame, name, None) or getattr(shared, name))[0]


def _on_same_plane(frame: Plane, source: Plane) -> bool:
    # Allow DICOM DS rounding (KiTS SEG z=633.1, source z=633.099976), not a slice index offset.
    return (np.linalg.norm(np.cross(frame.normal, source.normal)) < 1e-5
            and abs((frame.origin - source.origin) @ source.normal) < 0.01)


def _project(mask: np.ndarray, frame: Plane, ct: Plane, out: np.ndarray) -> None:
    # Sample CT voxel centers in the SEG plane. The two grids need not share a
    # matrix size, an origin, pixel spacing, or even the in-plane row/column axes.
    lps_to_seg = np.linalg.pinv(frame.steps)
    ndimage.affine_transform(mask, lps_to_seg @ ct.steps, offset=lps_to_seg @ (ct.origin - frame.origin),
                             output=out, order=0, mode="grid-constant", cval=0, prefilter=False)


def read_masks(case: Case, ct_files: list[Path], seg_file: Path) -> tuple[list[CTSlice], dict[str, np.ndarray]]:
    seg = dcmread(seg_file, stop_before_pixels=True)
    if (seg.SOPClassUID != SegmentationStorage or seg.SegmentationType != "BINARY" or seg.Modality != "SEG"
            or seg.SeriesInstanceUID != case.seg_uid or seg.PatientID != case.source["case_id"]):
        raise ValueError(f"Unexpected SEG source: {seg_file}")
    catalog, stack = _ct_stack(case, seg, ct_files)
    indices = {s.uid: i for i, s in enumerate(stack)}
    series = seg.ReferencedSeriesSequence
    if len(series) != 1 or series[0].SeriesInstanceUID != case.ct_uid:
        raise ValueError("SEG does not reference the requested CT series")
    declared = _reference_uids(series[0].ReferencedInstanceSequence, catalog)

    names = {int(s.SegmentNumber): case.segments[str(s.SegmentLabel)] for s in seg.SegmentSequence}
    shape = (len(stack), *stack[0].shape)
    masks = {name: np.zeros(shape, dtype=bool) for name in names.values()}
    shared = seg.SharedFunctionalGroupsSequence[0]
    seen = set()
    for fg, mask in zip(seg.PerFrameFunctionalGroupsSequence, iter_pixels(seg_file), strict=True):
        name = names[int(_group(fg, shared, "SegmentIdentificationSequence").ReferencedSegmentNumber)]
        frame = Plane.from_dicom(_group(fg, shared, "PlanePositionSequence").ImagePositionPatient,
                                 _group(fg, shared, "PlaneOrientationSequence").ImageOrientationPatient,
                                 _group(fg, shared, "PixelMeasuresSequence").PixelSpacing)
        derivation = getattr(fg, "DerivationImageSequence", None) or shared.DerivationImageSequence
        refs = _reference_uids((r for d in derivation for r in d.SourceImageSequence), catalog)
        selected = refs & indices.keys()
        # HCC_002's series-level list contains only one of two sources, and which
        # acquisition it names varies by plane. Its frame-level list includes both.
        if not refs & declared or len(selected) != 1 or not all(_on_same_plane(frame, catalog[u].plane) for u in refs):
            raise ValueError(f"SEG frame has missing, ambiguous or non-coplanar CT references: {sorted(refs)}")
        k = indices[selected.pop()]
        if (name, k) in seen:
            raise ValueError(f"Multiple {name} SEG frames at selected CT plane {k}")
        seen.add((name, k))
        if mask.any():
            _project(mask, frame, stack[k].plane, masks[name][k])
    return stack, masks


def _split_kidneys(mask: np.ndarray, stack: list[CTSlice]) -> dict[str, np.ndarray]:
    components, count = ndimage.label(mask, structure=np.ones((3, 3, 3), dtype=bool))
    if count != 2:
        raise ValueError(f"Expected two connected kidney components in KiTS-00004, found {count}")
    origins_x = np.array([s.plane.origin[0] for s in stack])
    row_x, col_x = stack[0].plane.steps[0]
    centroids_x = []
    for i in (1, 2):
        k, r, c = np.nonzero(components == i)
        centroids_x.append(np.mean(origins_x[k] + row_x * r + col_x * c))
    if np.isclose(*centroids_x):
        raise ValueError("LPS-x centroids do not distinguish the two kidneys")
    # Increasing patient LPS x points toward anatomical left, irrespective of scan origin or storage order.
    right, left = np.argsort(centroids_x) + 1
    return {"left-kidney": components == left, "right-kidney": components == right}


def generate(case_id: str, *, cache: Path, out: Path):
    if __package__:
        from .clinical_assets import write_case
    else:
        from clinical_assets import write_case

    case = CASES[case_id]
    ct_files = fetch_series(case.ct_uid, cache)
    (seg_file,) = fetch_series(case.seg_uid, cache)
    stack, masks = read_masks(case, ct_files, seg_file)
    if case_id == "kidney":
        masks.update(_split_kidneys(masks.pop("kidneys"), stack))
    targets = [t for t in case.targets if t.id != "aorta" or (t.id in masks and masks[t.id].any())]
    if any(t.id not in masks or not masks[t.id].any() for t in targets):
        raise ValueError(f"Missing or empty required segment in {case.source['case_id']}")
    return write_case(out=out, case_id=case_id, ct_files=[s.path for s in stack],
                      volumes={t.id: masks[t.id] for t in targets}, targets=[(t.id, t.label, t.id) for t in targets],
                      colors={t.id: t.color for t in targets}, translucent={t.id for t in targets if t.translucent},
                      aliases={t.id: list(t.aliases) for t in targets if t.aliases}, title=case.title, source=case.source)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=[*CASES, "all"], default="all")
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE, help="External NBIA download and extraction cache")
    parser.add_argument("--output", type=Path, default=ROOT / "web/public/cases", help="Parent of the case directories")
    args = parser.parse_args()
    for key in (CASES if args.case == "all" else [args.case]):
        generate(key, cache=args.cache, out=args.output / key)
        print(f"Wrote {args.output / key / 'manifest.json'}")
