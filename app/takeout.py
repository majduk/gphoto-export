"""Processing of Google Takeout ZIP parts (streaming, part by part)."""

from __future__ import annotations

import hashlib
import json
import logging
import posixpath
import re
import shutil
import uuid
import zipfile
from pathlib import Path
from typing import Callable

from .config import Settings
from .db import Database
from .drive import StopRequested
from .importer import Importer
from .matcher import FolderIndex, Sidecar, is_album_json, is_media_json, is_media_name

log = logging.getLogger(__name__)

# "Photos from 2019", "Zdjęcia z 2019", "Fotos von 2019", ...
_YEAR_FOLDER = re.compile(r"^\D*?((?:18|19|20)\d{2})$")
_TRASH_FOLDERS = {"trash", "kosz", "papierkorb", "corbeille", "papelera", "cestino", "prullenbak", "papperskorg"}
BUF = 1024 * 1024


class TakeoutProcessor:
    def __init__(self, settings: Settings, db: Database, importer: Importer):
        self.s = settings
        self.db = db
        self.importer = importer
        self._index_cache: dict[tuple[str, str], FolderIndex] = {}
        self._album_cache: dict[tuple[str, str], tuple[str | None, int | None]] = {}

    # ------------------------------------------------------------------
    def process_part(
        self,
        set_id: str,
        zip_path: Path,
        should_stop: Callable[[], bool] = lambda: False,
        progress: Callable[[int, int], None] = lambda done, total: None,
    ) -> dict[str, int]:
        counters = {"imported": 0, "skipped": 0, "deferred": 0, "albums": 0, "errors": 0}
        with zipfile.ZipFile(zip_path) as zf:
            infos = [i for i in zf.infolist() if not i.is_dir()]

            # 1) index every sidecar / album json of this part
            rows = []
            for info in infos:
                if not info.filename.lower().endswith(".json"):
                    continue
                try:
                    data = json.loads(zf.read(info).decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    continue
                kind = "media" if is_media_json(data) else "album" if is_album_json(data) else None
                if kind:
                    d, n = posixpath.split(info.filename)
                    rows.append((set_id, d, n, kind, json.dumps(data, ensure_ascii=False)))
            with self.db.transaction() as c:
                c.executemany(
                    "INSERT OR REPLACE INTO set_json(set_id, dir, json_name, kind, data) VALUES(?,?,?,?,?)", rows
                )
            self._index_cache.clear()
            self._album_cache.clear()
            log.info("%s: indexed %d JSON files.", zip_path.name, len(rows))

            # 2) media files
            media = [i for i in infos if is_media_name(posixpath.basename(i.filename))]
            for n, info in enumerate(media, 1):
                if should_stop():
                    raise StopRequested()
                progress(n, len(media))
                try:
                    self._process_entry(set_id, zf, info, counters)
                except StopRequested:
                    raise
                except Exception as e:  # keep going, report at the end
                    counters["errors"] += 1
                    log.exception("Failed to process %s: %s", info.filename, e)
        return counters

    def _process_entry(self, set_id: str, zf: zipfile.ZipFile, info: zipfile.ZipInfo, counters: dict) -> None:
        d, name = posixpath.split(info.filename)
        if self.s.skip_trash and posixpath.basename(d).strip().casefold() in _TRASH_FOLDERS:
            counters["skipped"] += 1
            return
        album, year = self._folder_info(set_id, d)
        known = self.importer.known_media_id(info.file_size, info.CRC, name)
        sidecar = self._match(set_id, d, name)

        if known is not None:
            has_json = self.db.scalar("SELECT has_json FROM media WHERE id=?", (known,))
            if has_json or sidecar is None:
                if album:
                    self.importer.link_album(known, album)
                    counters["albums"] += 1
                counters["skipped"] += 1
                return
            # known file, but now we finally have its sidecar -> re-extract to upgrade metadata

        if sidecar is None:
            dest = self._deferred_path(set_id, d, name)
            _extract(zf, info, dest)
            self.db.execute(
                "INSERT OR REPLACE INTO deferred(set_id, dir, name, path, size, crc32) VALUES(?,?,?,?,?,?)",
                (set_id, d, name, str(dest), info.file_size, info.CRC),
            )
            counters["deferred"] += 1
            return

        tmp = self.s.library_tmp_dir / f"{uuid.uuid4().hex}_{_safe_tail(name)}"
        _extract(zf, info, tmp)
        try:
            self.importer.import_file(tmp, name, info.file_size, info.CRC, sidecar, album, set_id, year)
        finally:
            tmp.unlink(missing_ok=True)
        counters["imported"] += 1

    # ------------------------------------------------------------------
    def finalize_set(self, set_id: str, should_stop: Callable[[], bool] = lambda: False) -> dict[str, int]:
        """All parts of the export were processed: import deferred files with the full index."""
        self._index_cache.clear()
        self._album_cache.clear()
        counters = {"imported": 0, "without_json": 0, "errors": 0}
        rows = self.db.all("SELECT dir, name, path, size, crc32 FROM deferred WHERE set_id=?", (set_id,))
        for r in rows:
            if should_stop():
                raise StopRequested()
            path = Path(r["path"])
            if not path.exists():
                self.db.execute("DELETE FROM deferred WHERE set_id=? AND dir=? AND name=?", (set_id, r["dir"], r["name"]))
                continue
            album, year = self._folder_info(set_id, r["dir"])
            sidecar = self._match(set_id, r["dir"], r["name"])
            try:
                self.importer.import_file(path, r["name"], r["size"], r["crc32"], sidecar, album, set_id, year)
                counters["imported"] += 1
                if sidecar is None:
                    counters["without_json"] += 1
                    log.info("No JSON sidecar for %s/%s – using embedded file metadata.", r["dir"], r["name"])
            except Exception as e:
                counters["errors"] += 1
                log.exception("Failed to import %s: %s", path, e)
                continue
            self.db.execute("DELETE FROM deferred WHERE set_id=? AND dir=? AND name=?", (set_id, r["dir"], r["name"]))

        if counters["errors"] == 0:
            self.db.execute("DELETE FROM set_json WHERE set_id=?", (set_id,))
            shutil.rmtree(self._deferred_root(set_id), ignore_errors=True)
        return counters

    # ------------------------------------------------------------------
    def _match(self, set_id: str, d: str, name: str) -> Sidecar | None:
        key = (set_id, d)
        idx = self._index_cache.get(key)
        if idx is None:
            rows = self.db.all(
                "SELECT json_name, data FROM set_json WHERE set_id=? AND dir=? AND kind='media'", (set_id, d)
            )
            idx = FolderIndex.from_json(((r["json_name"], json.loads(r["data"])) for r in rows), self.s.edited_suffixes)
            self._index_cache[key] = idx
        return idx.match(name)

    def _folder_info(self, set_id: str, d: str) -> tuple[str | None, int | None]:
        """(album name or None, year of a 'Photos from YYYY' folder or None)."""
        key = (set_id, d)
        if key in self._album_cache:
            return self._album_cache[key]
        folder = posixpath.basename(d).strip()
        row = self.db.one("SELECT data FROM set_json WHERE set_id=? AND dir=? AND kind='album' LIMIT 1", (set_id, d))
        title = None
        if row:
            try:
                title = (json.loads(row["data"]).get("title") or "").strip() or None
            except ValueError:
                title = None
        m = _YEAR_FOLDER.match(folder)
        if row:
            result = (title or folder, None)
        elif m:
            result = (None, int(m.group(1)))
        elif d.count("/") < 2:
            # "Takeout" or "Takeout/Google Photos" itself - not an album
            result = (None, None)
        else:
            result = (folder, None)
        self._album_cache[key] = result
        return result

    def _deferred_root(self, set_id: str) -> Path:
        return self.s.staging_dir / "deferred" / _safe_tail(set_id)

    def _deferred_path(self, set_id: str, d: str, name: str) -> Path:
        h = hashlib.sha1(d.encode("utf-8")).hexdigest()[:16]
        return self._deferred_root(set_id) / h / _safe_tail(name)


def _safe_tail(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name)[-150:]


def _extract(zf: zipfile.ZipFile, info: zipfile.ZipInfo, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".extracting")
    with zf.open(info) as src, open(tmp, "wb") as out:  # zipfile verifies CRC32 at EOF
        shutil.copyfileobj(src, out, BUF)
    tmp.replace(dest)
