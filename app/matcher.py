"""Matching Takeout media files to their JSON sidecars.

Google Takeout names sidecars inconsistently, e.g.::

    IMG_1234.jpg            -> IMG_1234.jpg.json | IMG_1234.jpg.supplemental-metadata.json
    IMG_1234(1).jpg         -> IMG_1234.jpg(1).json | IMG_1234.jpg.supplemental-metadata(1).json
    IMG_1234-edited.jpg     -> sidecar of IMG_1234.jpg
    IMG_1234.MP4 (live)     -> IMG_1234.HEIC.json
    <long name>             -> sidecar name truncated to 51 characters

Rather than guessing sidecar names we read the ``title`` field of every sidecar
(the original file name) and match on that, with several fallbacks.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Iterable

SUPPLEMENTAL = ".supplemental-metadata"
_DUP_IN_JSON = re.compile(r"\((\d+)\)\.json$", re.IGNORECASE)
_DUP_IN_MEDIA = re.compile(r"^(?P<stem>.*)\((?P<n>\d+)\)(?P<ext>\.[^.]*)?$")
_BAD_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')

IMAGE_EXT = {
    ".jpg", ".jpeg", ".jpe", ".heic", ".heif", ".png", ".gif", ".webp", ".bmp", ".tif", ".tiff",
    ".avif", ".jxl", ".dng", ".cr2", ".cr3", ".nef", ".arw", ".orf", ".rw2", ".raf", ".srw", ".pef",
}
VIDEO_EXT = {
    ".mp4", ".m4v", ".mov", ".3gp", ".3g2", ".avi", ".mkv", ".mts", ".m2ts", ".wmv", ".mpg", ".mpeg", ".webm", ".mp",
}
NON_MEDIA_EXT = {".json", ".html", ".htm"}


def norm(s: str) -> str:
    """Normalise a file name / title for comparison."""
    s = unicodedata.normalize("NFC", s)
    s = _BAD_CHARS.sub("_", s)
    return s.casefold()


def split_ext(name: str) -> tuple[str, str]:
    i = name.rfind(".")
    if i <= 0:
        return name, ""
    return name[:i], name[i:]


def is_media_name(name: str) -> bool:
    if not name or name.startswith("."):
        return False
    return split_ext(name)[1].lower() not in NON_MEDIA_EXT


def is_media_json(data: object) -> bool:
    return isinstance(data, dict) and any(k in data for k in ("photoTakenTime", "url", "imageViews"))


def is_album_json(data: object) -> bool:
    return (
        isinstance(data, dict)
        and "title" in data
        and not is_media_json(data)
        and any(k in data for k in ("access", "date", "albumData", "description"))
    )


def json_dup_index(json_name: str) -> int | None:
    m = _DUP_IN_JSON.search(json_name)
    return int(m.group(1)) if m else None


def json_core(json_name: str) -> str:
    """Sidecar name without '(n)', '.json' and (possibly truncated) '.supplemental-metadata'."""
    core = _DUP_IN_JSON.sub("", json_name)
    if core.lower().endswith(".json"):
        core = core[:-5]
    low = core.lower()
    for k in range(len(SUPPLEMENTAL), 1, -1):
        if low.endswith(SUPPLEMENTAL[:k]):
            core = core[:-k]
            break
    return core


@dataclass
class Sidecar:
    json_name: str
    title: str
    dup: int | None
    data: dict
    core: str = field(init=False)

    def __post_init__(self) -> None:
        self.core = norm(json_core(self.json_name))
        self.ntitle = norm(self.title)
        self.nstem, self.next = split_ext(self.ntitle)


class FolderIndex:
    """All sidecars of a single Takeout folder."""

    def __init__(self, sidecars: Iterable[Sidecar], edited_suffixes: Iterable[str] = ("-edited",)):
        self.sidecars = list(sidecars)
        self.edited = sorted({norm(s) for s in edited_suffixes}, key=len, reverse=True)
        self.by_title: dict[tuple[str, int | None], Sidecar] = {}
        for sc in self.sidecars:
            self.by_title.setdefault((sc.ntitle, sc.dup), sc)

    @classmethod
    def from_json(cls, items: Iterable[tuple[str, dict]], edited_suffixes: Iterable[str] = ("-edited",)) -> "FolderIndex":
        scs = []
        for json_name, data in items:
            if not is_media_json(data):
                continue
            title = data.get("title") or json_core(json_name)
            scs.append(Sidecar(json_name, title, json_dup_index(json_name), data))
        return cls(scs, edited_suffixes)

    # ------------------------------------------------------------------
    def _candidates(self, name: str) -> list[tuple[str, int | None]]:
        """(normalised base name, duplicate index) variants of a media file name."""
        n = norm(name)
        out: list[tuple[str, int | None]] = [(n, None)]
        m = _DUP_IN_MEDIA.match(n)
        if m:
            out.append((m.group("stem") + (m.group("ext") or ""), int(m.group("n"))))
        # edited copies use the sidecar of the original
        extra = []
        for base, dup in out:
            stem, ext = split_ext(base)
            for suf in self.edited:
                if stem.endswith(suf):
                    extra.append((stem[: -len(suf)] + ext, dup))
                    break
        return out + extra

    def match(self, name: str) -> Sidecar | None:
        cands = self._candidates(name)

        # 1. exact title (+ duplicate index)
        for base, dup in cands:
            sc = self.by_title.get((base, dup))
            if sc:
                return sc

        # 2. media name truncated relative to the title
        for base, dup in cands:
            stem, ext = split_ext(base)
            if len(stem) < 8:
                continue
            hits = [sc for sc in self.sidecars if sc.dup == dup and sc.next == ext and sc.nstem.startswith(stem)]
            if len(hits) == 1:
                return hits[0]

        # 3. same stem with different extension (Live Photos: IMG.MP4 <-> IMG.HEIC.json,
        #    Pixel Motion Photos: PXL_...MP <-> PXL_...MP.jpg.json)
        for base, dup in cands:
            stem, ext = split_ext(base)
            hits = [sc for sc in self.sidecars if sc.dup == dup and (sc.nstem == stem or sc.nstem == base)]
            if len(hits) == 1:
                return hits[0]
            if len(hits) > 1:
                img = [h for h in hits if h.next in IMAGE_EXT]
                if len(img) == 1:
                    return img[0]

        # 4. truncated sidecar file name is a prefix of the media name
        for base, dup in cands:
            hits = [sc for sc in self.sidecars if sc.dup == dup and len(sc.core) >= 8 and base.startswith(sc.core)]
            if len(hits) == 1:
                return hits[0]
            if len(hits) > 1:
                best = max(hits, key=lambda h: len(h.core))
                if sum(1 for h in hits if len(h.core) == len(best.core)) == 1:
                    return best
        return None
