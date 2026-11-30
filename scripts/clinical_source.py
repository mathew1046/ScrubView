"""Cache public TCIA/NBIA series outside the repository (no credentials needed)."""

import re
import stat
import zlib
from pathlib import Path, PurePosixPath, PureWindowsPath
from shutil import copyfileobj
from tempfile import TemporaryDirectory, gettempdir
from urllib.parse import urlencode
from urllib.request import urlopen
from zipfile import ZipFile, ZipInfo

from pydicom import dcmread


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CACHE = Path(gettempdir()) / "opencode" / "scrubview-clinical-sources"
NBIA = "https://nbia.cancerimagingarchive.net/nbia-api/services/v1/getImage"


def _members(archive: ZipFile) -> list[ZipInfo]:
    members = []
    for member in archive.infolist():
        name = member.filename
        path = PurePosixPath(name)
        if (path.is_absolute() or ".." in path.parts or "\\" in name or PureWindowsPath(name).drive
                or stat.S_ISLNK(member.external_attr >> 16)):
            raise ValueError(f"Unsafe NBIA ZIP entry: {name!r}")
        if not member.is_dir() and path.suffix.lower() == ".dcm":
            members.append(member)
    if not members:
        raise ValueError("NBIA ZIP contains no DICOM files")
    return sorted(members, key=lambda m: m.filename)


def _matches(path: Path, member: ZipInfo) -> bool:
    if not path.is_file() or path.stat().st_size != member.file_size:
        return False
    crc = 0
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            crc = zlib.crc32(chunk, crc)
    return crc == member.CRC


def fetch_series(series_uid: str, cache: Path) -> list[Path]:
    """Return all instances in the official series ZIP; the caller orders them by geometry."""
    if len(series_uid) > 64 or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", series_uid):
        raise ValueError(f"Invalid Series Instance UID: {series_uid!r}")
    cache = Path(cache).expanduser().resolve()
    if cache.is_relative_to(ROOT):
        raise ValueError("The TCIA source cache must be outside the repository")
    cache.mkdir(parents=True, exist_ok=True)
    archive_path, extracted = cache / f"{series_uid}.zip", cache / series_uid
    if archive_path.is_symlink() or extracted.is_symlink():
        raise ValueError(f"Unexpected symlink in TCIA cache for {series_uid}")
    extracted.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=cache) as tmp:
        staging = Path(tmp)
        if not archive_path.exists():
            url = f"{NBIA}?{urlencode({'SeriesInstanceUID': series_uid})}"
            print(f"Downloading TCIA series {series_uid}", flush=True)
            candidate = staging / "download.zip"
            with urlopen(url, timeout=120) as src, candidate.open("wb") as dst:
                copyfileobj(src, dst, 1024 * 1024)
            with ZipFile(candidate) as archive:
                _members(archive)
                if (bad := archive.testzip()) is not None:
                    raise ValueError(f"Corrupt NBIA ZIP entry: {bad!r}")
            candidate.replace(archive_path)

        files = []
        with ZipFile(archive_path) as archive:
            for index, member in enumerate(_members(archive), start=1):
                # Never use archive-supplied names as destination paths.
                path = extracted / f"{index:08d}.dcm"
                if path.is_symlink():
                    raise ValueError(f"Unexpected symlink in TCIA cache: {path}")
                if not _matches(path, member):
                    part = staging / "instance.dcm"
                    with archive.open(member) as src, part.open("wb") as dst:
                        copyfileobj(src, dst, 1024 * 1024)
                    part.replace(path)
                ds = dcmread(path, stop_before_pixels=True, specific_tags=["SeriesInstanceUID"])
                if ds.SeriesInstanceUID != series_uid:
                    raise ValueError(f"DICOM in {archive_path} does not belong to requested series {series_uid}")
                files.append(path)
    return files
