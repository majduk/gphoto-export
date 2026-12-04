"""Places media files into the library, deduplicates and maintains album links."""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import re
import shutil
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import Settings
from .db import Database
from .matcher import Sidecar, split_ext
from .metadata import ExifTool, add_keywords, apply_metadata, existing_taken_ts, meta_from_json, set_mtime

log = logging.getLogger(__name__)

_UNSAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def safe_name(name: str, max_bytes: int = 200) -> str:
    name = _UNSAFE.sub("_", name).strip().rstrip(". ")
    if not name:
        name = "_"
    stem, ext = split_ext(name)
    while len((stem + ext).encode("utf-8")) > max_bytes and stem:
        stem = stem[:-1]
    return stem + ext


def unique_path(directory: Path, name: str) -> Path:
    p = directory / name
    if not p.exists() and not p.is_symlink():
        return p
    stem, ext = split_ext(name)
    i = 1
    while True:
        p = directory / f"{stem}_{i}{ext}"
        if not p.exists() and not p.is_symlink():
            return p
        i += 1


def file_hash(path: Path) -> str:
    h = hashlib.blake2b(digest_size=20)
    with open(path, "rb") as fh:
        while True:
            b = fh.read(4 * 1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


class Importer:
    def __init__(self, settings: Settings, db: Database, exiftool: ExifTool | None):
        self.s = settings
        self.db = db
        self.et = exiftool
        self.tz = ZoneInfo(settings.timezone)
        self._exdev_warned = False

    # ------------------------------------------------------------------
    def known_media_id(self, size: int, crc32: int, name: str) -> int | None:
        return self.db.scalar(
            "SELECT media_id FROM media_alias WHERE size=? AND crc32=? AND name=?", (size, crc32, name)
        )

    def import_file(
        self,
        src: Path,
        orig_name: str,
        size: int,
        crc32: int,
        sidecar: Sidecar | None,
        album: str | None,
        set_id: str,
        folder_year: int | None = None,
    ) -> int:
        """Consumes ``src`` (moved into the library or deleted). Returns media id."""
        digest = file_hash(src)
        row = self.db.one("SELECT id, has_json, rel_path FROM media WHERE hash=?", (digest,))
        if row:
            src.unlink(missing_ok=True)
            self._alias(row["id"], size, crc32, orig_name)
            if sidecar and not row["has_json"]:
                self._upgrade_metadata(row["id"], self.s.library_dir / row["rel_path"], sidecar)
            if album:
                self.link_album(row["id"], album)
            return row["id"]

        meta = meta_from_json(sidecar.data if sidecar else None)
        tags = self.et.read_tags(src) if self.et else {}
        taken = meta.taken_ts or existing_taken_ts(tags, src, self.tz)
        if taken is None and folder_year:
            taken = int(datetime(folder_year, 1, 1, 12, tzinfo=self.tz).timestamp())
        if meta.taken_ts is None and taken:
            meta.taken_ts = taken

        album_kw = [self._album_tag(album)] if album and self.s.album_link_mode == "tag" else None
        apply_metadata(self.et, src, meta, tags, self.tz, keywords=album_kw)

        target_dir = self._target_dir(taken)
        target_dir.mkdir(parents=True, exist_ok=True)
        target = unique_path(target_dir, safe_name(orig_name))
        rel = target.relative_to(self.s.library_dir).as_posix()

        with self.db.transaction() as c:
            cur = c.execute(
                "INSERT INTO media(hash, size, orig_name, rel_path, taken_ts, has_json, json, set_id, imported_at)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (digest, size, orig_name, rel, taken, 1 if sidecar else 0,
                 json.dumps(sidecar.data, ensure_ascii=False) if sidecar else None, set_id, time.time()),
            )
            media_id = cur.lastrowid
            c.execute(
                "INSERT OR IGNORE INTO media_alias(size, crc32, name, media_id) VALUES(?,?,?,?)",
                (size, crc32, orig_name, media_id),
            )
            if album_kw:
                c.execute("INSERT OR IGNORE INTO albums(media_id, album) VALUES(?,?)", (media_id, album))
            _move(src, target)
        set_mtime(target, taken)

        if self.s.write_json_sidecars and sidecar:
            sc_path = target.with_name(target.name + ".json")
            sc_path.write_text(json.dumps(sidecar.data, ensure_ascii=False, indent=2), "utf-8")
            set_mtime(sc_path, taken)

        if album:
            self.link_album(media_id, album)
        log.debug("Zaimportowano %s -> %s", orig_name, rel)
        return media_id

    # ------------------------------------------------------------------
    def _target_dir(self, ts: int | None) -> Path:
        if not ts:
            return self.s.library_dir / "Unknown"
        d = datetime.fromtimestamp(ts, self.tz)
        sub = self.s.library_layout.format(year=f"{d.year:04d}", month=f"{d.month:02d}", day=f"{d.day:02d}")
        return self.s.library_dir / sub

    def _upgrade_metadata(self, media_id: int, path: Path, sidecar: Sidecar) -> None:
        """A file imported earlier without a sidecar now has one - fill in the metadata."""
        if not path.exists():
            return
        meta = meta_from_json(sidecar.data)
        tags = self.et.read_tags(path) if self.et else {}
        apply_metadata(self.et, path, meta, tags, self.tz, in_place=True)
        set_mtime(path, meta.taken_ts or existing_taken_ts(tags, path, self.tz))
        self.db.execute(
            "UPDATE media SET has_json=1, json=?, taken_ts=COALESCE(?, taken_ts) WHERE id=?",
            (json.dumps(sidecar.data, ensure_ascii=False), meta.taken_ts, media_id),
        )
        log.info("Uzupełniono metadane: %s", path.name)

    def _alias(self, media_id: int, size: int, crc32: int, name: str) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO media_alias(size, crc32, name, media_id) VALUES(?,?,?,?)",
            (size, crc32, name, media_id),
        )

    def _album_tag(self, album: str) -> str:
        return f"{self.s.album_tag_prefix}{album}"

    def link_album(self, media_id: int, album: str) -> None:
        mode = self.s.album_link_mode
        if mode in ("none", "tag"):
            if self.db.one("SELECT 1 FROM albums WHERE media_id=? AND album=?", (media_id, album)):
                return
            if mode == "tag":
                rel = self.db.scalar("SELECT rel_path FROM media WHERE id=?", (media_id,))
                path = self.s.library_dir / rel if rel else None
                if path is None or not path.exists():
                    log.warning("Brak pliku w bibliotece dla albumu '%s': %s", album, rel)
                    return
                add_keywords(self.et, path, [self._album_tag(album)])
            self.db.execute("INSERT OR IGNORE INTO albums(media_id, album) VALUES(?,?)", (media_id, album))
            return
        existing = self.db.one("SELECT link_path FROM albums WHERE media_id=? AND album=?", (media_id, album))
        if existing and existing["link_path"] and (
            Path(existing["link_path"]).exists() or Path(existing["link_path"]).is_symlink()
        ):
            return
        rel = self.db.scalar("SELECT rel_path FROM media WHERE id=?", (media_id,))
        if not rel:
            return
        target = self.s.library_dir / rel
        if not target.exists():
            log.warning("Brak pliku w bibliotece: %s", target)
            return
        album_dir = self.s.albums_dir / safe_name(album)
        album_dir.mkdir(parents=True, exist_ok=True)
        link = unique_path(album_dir, target.name)
        mode = self.s.album_link_mode
        try:
            if mode == "hardlink":
                try:
                    os.link(target, link)
                except OSError as e:
                    if e.errno not in (errno.EXDEV, errno.EPERM, errno.EMLINK):
                        raise
                    if not self._exdev_warned:
                        log.warning(
                            "Hardlink niemożliwy (%s) – Library i Albums muszą być na tym samym "
                            "wolumenie/montowaniu. Używam kopiowania.", e.strerror,
                        )
                        self._exdev_warned = True
                    shutil.copy2(target, link)
            elif mode == "symlink":
                os.symlink(os.path.relpath(target, album_dir), link)
            else:
                shutil.copy2(target, link)
        except OSError as e:
            log.warning("Nie udało się dodać %s do albumu '%s': %s", target.name, album, e)
            return
        self.db.execute(
            "INSERT INTO albums(media_id, album, link_path) VALUES(?,?,?)"
            " ON CONFLICT(media_id, album) DO UPDATE SET link_path=excluded.link_path",
            (media_id, album, str(link)),
        )


def _move(src: Path, dst: Path) -> None:
    try:
        os.replace(src, dst)
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
        tmp = dst.with_name(f".{dst.name}.partial")  # non-media name: indexers ignore it
        shutil.copyfile(src, tmp)  # copyfile, not copy2: chmod/xattrs may fail on SMB/NFS
        os.replace(tmp, dst)
        src.unlink(missing_ok=True)
