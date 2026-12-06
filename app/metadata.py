"""Metadata extraction from Takeout JSON and writing it into files with ExifTool."""

from __future__ import annotations

import html
import json
import logging
import os
import shutil
import subprocess
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .matcher import VIDEO_EXT, split_ext

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Takeout JSON -> PhotoMeta
# ---------------------------------------------------------------------------
@dataclass
class PhotoMeta:
    taken_ts: int | None = None
    lat: float | None = None
    lon: float | None = None
    alt: float | None = None
    description: str = ""
    people: list[str] = field(default_factory=list)
    favorited: bool = False

    @property
    def has_gps(self) -> bool:
        return self.lat is not None and self.lon is not None


def _ts(obj: object) -> int | None:
    if isinstance(obj, dict):
        try:
            v = int(obj.get("timestamp", 0))
            return v if v > 0 else None
        except (TypeError, ValueError):
            return None
    return None


def _geo(obj: object) -> tuple[float, float, float] | None:
    if not isinstance(obj, dict):
        return None
    try:
        lat, lon = float(obj.get("latitude", 0)), float(obj.get("longitude", 0))
        alt = float(obj.get("altitude", 0) or 0)
    except (TypeError, ValueError):
        return None
    if lat == 0.0 and lon == 0.0:
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return lat, lon, alt


def meta_from_json(data: dict | None) -> PhotoMeta:
    m = PhotoMeta()
    if not data:
        return m
    m.taken_ts = _ts(data.get("photoTakenTime")) or _ts(data.get("creationTime"))
    geo = _geo(data.get("geoData")) or _geo(data.get("geoDataExif"))
    if geo:
        m.lat, m.lon, m.alt = geo
    m.description = (data.get("description") or "").strip()
    m.people = [p["name"].strip() for p in data.get("people", []) if isinstance(p, dict) and p.get("name")]
    m.favorited = bool(data.get("favorited"))
    return m


# ---------------------------------------------------------------------------
# ExifTool (persistent -stay_open process)
# ---------------------------------------------------------------------------
class ExifToolError(RuntimeError):
    pass


class ExifTool:
    def __init__(self, executable: str = "exiftool"):
        self.executable = executable
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._seq = 0

    @staticmethod
    def available(executable: str = "exiftool") -> bool:
        return shutil.which(executable) is not None

    def _ensure(self) -> subprocess.Popen:
        if self._proc is None or self._proc.poll() is not None:
            self._proc = subprocess.Popen(
                [self.executable, "-stay_open", "True", "-@", "-", "-common_args", "-charset", "filename=utf8"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        return self._proc

    def run(self, args: list[str]) -> tuple[str, str]:
        for a in args:
            if "\n" in a or "\r" in a:
                raise ValueError("ExifTool argument contains a newline")
        with self._lock:
            proc = self._ensure()
            self._seq += 1
            marker = f"{{ready{self._seq}}}"
            payload = "\n".join([*args, "-echo4", marker, f"-execute{self._seq}"]) + "\n"
            assert proc.stdin and proc.stdout and proc.stderr
            proc.stdin.write(payload.encode("utf-8"))
            proc.stdin.flush()
            out = _read_until(proc.stdout, marker)
            err = _read_until(proc.stderr, marker)
            return out, err

    def read_tags(self, path: Path) -> dict:
        out, err = self.run(["-json", "-n", "-G1", *READ_TAGS, str(path)])
        try:
            data = json.loads(out) if out.strip() else []
        except json.JSONDecodeError:
            log.debug("ExifTool: unreadable output for %s: %s", path, err)
            return {}
        if not data:
            return {}
        # flatten "Group:Tag" -> also index by bare tag name (first wins)
        flat: dict[str, object] = {}
        for k, v in data[0].items():
            flat[k] = v
            flat.setdefault(k.split(":", 1)[-1], v)
        return flat

    def write(self, path: Path, assignments: list[str], extra: list[str] | None = None,
              in_place: bool = False) -> bool:
        if not assignments:
            return True
        # in_place keeps the inode, so existing hardlinks (albums) stay linked.
        mode = "-overwrite_original_in_place" if in_place else "-overwrite_original"
        args = [mode, "-m", "-E", *(extra or []), *assignments, str(path)]
        out, err = self.run(args)
        ok = "1 image files updated" in out or "1 image files unchanged" in out
        if not ok:
            log.warning("ExifTool failed to write metadata to %s: %s", path.name, (err or out).strip()[:300])
        return ok

    def close(self) -> None:
        with self._lock:
            if self._proc and self._proc.poll() is None:
                try:
                    assert self._proc.stdin
                    self._proc.stdin.write(b"-stay_open\nFalse\n")
                    self._proc.stdin.flush()
                    self._proc.wait(timeout=10)
                except Exception:
                    self._proc.kill()
            self._proc = None


def _read_until(stream, marker: str) -> str:
    lines = []
    mb = marker.encode()
    while True:
        line = stream.readline()
        if not line:
            raise ExifToolError("ExifTool process exited unexpectedly")
        if line.rstrip(b"\r\n") == mb:
            break
        lines.append(line)
    return b"".join(lines).decode("utf-8", errors="replace")


READ_TAGS = [
    "-DateTimeOriginal", "-CreateDate", "-OffsetTimeOriginal",
    "-QuickTime:CreateDate", "-Keys:CreationDate",
    "-GPSLatitude", "-GPSLongitude",
    "-ImageDescription", "-XMP-dc:Description", "-Caption-Abstract",
    "-Rating", "-MIMEType",
]


# ---------------------------------------------------------------------------
# Decide what to write
# ---------------------------------------------------------------------------
def _valid_date(v: object) -> str | None:
    if not isinstance(v, str):
        return None
    v = v.strip()
    if not v or v.startswith("0000") or v.startswith("1904:01:01") or v.startswith("1970:01:01"):
        return None
    return v


def parse_exif_date(value: str, tz: ZoneInfo, is_utc: bool = False) -> int | None:
    """'YYYY:MM:DD HH:MM:SS[.fff][+HH:MM|Z]' -> epoch seconds."""
    v = value.strip()
    try:
        base = datetime.strptime(v[:19], "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None
    rest = v[19:]
    if "." in rest[:1]:
        rest = rest.lstrip(".0123456789")
    if rest.upper().startswith("Z"):
        return int(base.replace(tzinfo=timezone.utc).timestamp())
    if rest[:1] in "+-" and len(rest) >= 6:
        try:
            off = datetime.strptime(rest[:6].replace(":", ""), "%z").tzinfo
            return int(base.replace(tzinfo=off).timestamp())
        except ValueError:
            pass
    return int(base.replace(tzinfo=timezone.utc if is_utc else tz).timestamp())


def existing_taken_ts(tags: dict, path: Path, tz: ZoneInfo) -> int | None:
    is_video = split_ext(path.name)[1].lower() in VIDEO_EXT
    if is_video:
        v = _valid_date(tags.get("Keys:CreationDate"))
        if v:
            return parse_exif_date(v, tz)
        v = _valid_date(tags.get("QuickTime:CreateDate"))
        if v:
            return parse_exif_date(v, tz, is_utc=True)
    for key in ("DateTimeOriginal", "CreateDate"):
        v = _valid_date(tags.get(key))
        if v:
            off = tags.get("OffsetTimeOriginal")
            if isinstance(off, str) and key == "DateTimeOriginal" and len(v) == 19:
                v += off
            return parse_exif_date(v, tz)
    return None


def _esc(v: str) -> str:
    """Value escaping for ExifTool's -E (HTML entities); keeps newlines."""
    return html.escape(v.replace("\r", ""), quote=True).replace("\n", "&#10;")


def keyword_assignments(keywords: list[str], is_video: bool = False) -> list[str]:
    """Add keywords/tags without duplicating existing ones (XMP-dc:Subject + IPTC:Keywords)."""
    out: list[str] = []
    seen: set[str] = set()
    for kw in keywords:
        kw = kw.strip()
        if not kw or kw in seen:
            continue
        seen.add(kw)
        k = _esc(kw)
        out += [f"-XMP-dc:Subject-={k}", f"-XMP-dc:Subject+={k}"]
        if not is_video:
            out += [f"-IPTC:Keywords-={k}", f"-IPTC:Keywords+={k}"]
    return out


def build_assignments(path: Path, meta: PhotoMeta, tags: dict, tz: ZoneInfo,
                      keywords: list[str] | None = None) -> tuple[list[str], list[str]]:
    """Returns (assignments, extra_args). Only fills metadata missing in the file."""
    ext = split_ext(path.name)[1].lower()
    is_video = ext in VIDEO_EXT
    a: list[str] = []
    extra: list[str] = []

    if meta.taken_ts:
        local = datetime.fromtimestamp(meta.taken_ts, tz)
        off = local.strftime("%z")
        off = f"{off[:3]}:{off[3:]}"
        local_s = local.strftime("%Y:%m:%d %H:%M:%S")
        utc_s = datetime.fromtimestamp(meta.taken_ts, timezone.utc).strftime("%Y:%m:%d %H:%M:%S")
        if is_video:
            if not _valid_date(tags.get("QuickTime:CreateDate")):
                extra += ["-api", "QuickTimeUTC=1"]
                for t in ("QuickTime:CreateDate", "QuickTime:ModifyDate", "QuickTime:TrackCreateDate",
                          "QuickTime:TrackModifyDate", "QuickTime:MediaCreateDate", "QuickTime:MediaModifyDate"):
                    a.append(f"-{t}={utc_s}+00:00")
            if not _valid_date(tags.get("Keys:CreationDate")) and ext in {".mp4", ".m4v", ".mov", ".mp"}:
                a.append(f"-Keys:CreationDate={local_s}{off}")
        elif not _valid_date(tags.get("DateTimeOriginal")):
            a.append(f"-DateTimeOriginal={local_s}")
            a.append(f"-OffsetTimeOriginal={off}")
            if not _valid_date(tags.get("CreateDate")):
                a.append(f"-CreateDate={local_s}")

    if meta.has_gps and tags.get("GPSLatitude") in (None, "") and tags.get("GPSLongitude") in (None, ""):
        assert meta.lat is not None and meta.lon is not None
        if is_video:
            if ext in {".mp4", ".m4v", ".mov", ".mp"}:
                a.append(f"-Keys:GPSCoordinates={meta.lat:.7f}, {meta.lon:.7f}, {meta.alt or 0:.1f}")
        else:
            a += [
                f"-GPSLatitude={abs(meta.lat):.7f}", f"-GPSLatitudeRef={'N' if meta.lat >= 0 else 'S'}",
                f"-GPSLongitude={abs(meta.lon):.7f}", f"-GPSLongitudeRef={'E' if meta.lon >= 0 else 'W'}",
            ]
            if meta.alt:
                a += [f"-GPSAltitude={abs(meta.alt):.1f}", f"-GPSAltitudeRef={0 if meta.alt >= 0 else 1}"]

    if meta.description and not any(
        tags.get(k) for k in ("ImageDescription", "XMP-dc:Description", "Description", "Caption-Abstract")
    ):
        d = _esc(meta.description)
        a.append(f"-XMP-dc:Description={d}")
        if not is_video:
            a.append(f"-EXIF:ImageDescription={d}")

    for person in meta.people:
        p = _esc(person)
        a += [f"-XMP-iptcExt:PersonInImage-={p}", f"-XMP-iptcExt:PersonInImage+={p}"]
    a += keyword_assignments([*meta.people, *(keywords or [])], is_video)

    if meta.favorited and not tags.get("Rating"):
        a.append("-XMP-xmp:Rating=5")

    return a, extra


def apply_metadata(et: ExifTool | None, path: Path, meta: PhotoMeta, tags: dict, tz: ZoneInfo,
                   in_place: bool = False, keywords: list[str] | None = None) -> bool:
    if et is None or split_ext(path.name)[1].lower() in UNWRITABLE_EXT:
        return False
    assignments, extra = build_assignments(path, meta, tags, tz, keywords)
    if not assignments:
        return True
    return et.write(path, assignments, extra, in_place=in_place)


def add_keywords(et: ExifTool | None, path: Path, keywords: list[str]) -> bool:
    """Add keywords to a file already in the library (keeps inode and mtime)."""
    ext = split_ext(path.name)[1].lower()
    if et is None or ext in UNWRITABLE_EXT:
        return False
    return et.write(path, keyword_assignments(keywords, ext in VIDEO_EXT), ["-P"], in_place=True)


# Containers ExifTool cannot write; only the file mtime is set for them.
UNWRITABLE_EXT = {".avi", ".mkv", ".wmv", ".mpg", ".mpeg", ".webm", ".mts", ".m2ts", ".bmp"}


def set_mtime(path: Path, ts: int | None) -> None:
    if ts:
        try:
            os.utime(path, (ts, ts))
        except OSError as e:
            log.debug("utime %s: %s", path, e)
