"""Google Drive access: discover Takeout archives, download them resumably, delete."""

from __future__ import annotations

import hashlib
import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .auth import AuthManager

log = logging.getLogger(__name__)

API = "https://www.googleapis.com/drive/v3"
CHUNK = 8 * 1024 * 1024

# takeout-20261204T101112Z-001.zip  /  takeout-20261204T101112Z-3-001.zip
TAKEOUT_RE = re.compile(r"^(takeout-\d{8}T\d{6}Z(?:-\d+)?)-(\d+)\.zip$", re.IGNORECASE)


@dataclass
class DriveFile:
    id: str
    name: str
    size: int | None
    md5: str | None
    created_time: str | None
    set_id: str
    part_no: int


class StopRequested(Exception):
    pass


class DriveClient:
    def __init__(self, auth: AuthManager, folder_name: str = ""):
        self.auth = auth
        self.folder_name = folder_name.strip()

    def _folder_ids(self, session) -> list[str]:
        if not self.folder_name:
            return []
        name = self.folder_name.replace("\\", "\\\\").replace("'", "\\'")
        r = session.get(
            f"{API}/files",
            params={
                "q": f"name = '{name}' and mimeType = 'application/vnd.google-apps.folder' and trashed = false",
                "fields": "files(id,name)",
                "pageSize": 100,
            },
            timeout=60,
        )
        r.raise_for_status()
        return [f["id"] for f in r.json().get("files", [])]

    def list_takeout_archives(self) -> list[DriveFile]:
        session = self.auth.session()
        q = "name contains 'takeout-' and trashed = false and mimeType != 'application/vnd.google-apps.folder'"
        folder_ids = self._folder_ids(session)
        if self.folder_name and not folder_ids:
            log.info("Folder '%s' nie istnieje na Drive – brak eksportów.", self.folder_name)
            return []
        if folder_ids:
            q += " and (" + " or ".join(f"'{fid}' in parents" for fid in folder_ids) + ")"

        out: list[DriveFile] = []
        token = None
        while True:
            params = {
                "q": q,
                "fields": "nextPageToken, files(id,name,size,md5Checksum,createdTime)",
                "pageSize": 1000,
                "spaces": "drive",
            }
            if token:
                params["pageToken"] = token
            r = session.get(f"{API}/files", params=params, timeout=60)
            r.raise_for_status()
            data = r.json()
            for f in data.get("files", []):
                m = TAKEOUT_RE.match(f["name"])
                if not m:
                    if f["name"].lower().endswith((".tgz", ".tar.gz")):
                        log.warning("Pominięto %s – obsługiwany jest tylko format .zip.", f["name"])
                    continue
                out.append(
                    DriveFile(
                        id=f["id"],
                        name=f["name"],
                        size=int(f["size"]) if f.get("size") else None,
                        md5=f.get("md5Checksum"),
                        created_time=f.get("createdTime"),
                        set_id=m.group(1),
                        part_no=int(m.group(2)),
                    )
                )
            token = data.get("nextPageToken")
            if not token:
                break
        out.sort(key=lambda d: (d.set_id, d.part_no))
        return out

    def download(
        self,
        file_id: str,
        dest: Path,
        expected_size: int | None,
        expected_md5: str | None,
        should_stop: Callable[[], bool] = lambda: False,
        progress: Callable[[int, int | None], None] = lambda done, total: None,
    ) -> Path:
        """Download with HTTP Range resume. Returns final path (dest)."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        partial = dest.with_suffix(dest.suffix + ".part")
        if dest.exists() and (expected_size is None or dest.stat().st_size == expected_size):
            return dest

        attempt = 0
        while True:
            have = partial.stat().st_size if partial.exists() else 0
            if expected_size is not None and have >= expected_size:
                break
            headers = {"Range": f"bytes={have}-"} if have else {}
            try:
                session = self.auth.session()
                with session.get(
                    f"{API}/files/{file_id}",
                    params={"alt": "media", "acknowledgeAbuse": "true"},
                    headers=headers,
                    stream=True,
                    timeout=(30, 300),
                ) as r:
                    if r.status_code == 416:  # already complete
                        break
                    r.raise_for_status()
                    if have and r.status_code != 206:
                        log.warning("Serwer zignorował Range – pobieranie od początku.")
                        have = 0
                    mode = "ab" if have else "wb"
                    with open(partial, mode) as fh:
                        done = have
                        for chunk in r.iter_content(CHUNK):
                            if should_stop():
                                raise StopRequested()
                            fh.write(chunk)
                            done += len(chunk)
                            progress(done, expected_size)
                break
            except StopRequested:
                raise
            except Exception as e:
                attempt += 1
                if attempt > 6:
                    raise
                wait = min(300, 5 * 2**attempt)
                log.warning("Błąd pobierania (%s), ponowienie za %ss (próba %s/6).", e, wait, attempt)
                for _ in range(wait):
                    if should_stop():
                        raise StopRequested()
                    time.sleep(1)

        size = partial.stat().st_size
        if expected_size is not None and size != expected_size:
            partial.unlink(missing_ok=True)
            raise IOError(f"Niezgodny rozmiar pliku: {size} != {expected_size}")
        if expected_md5:
            md5 = _md5(partial, should_stop)
            if md5 != expected_md5:
                partial.unlink(missing_ok=True)
                raise IOError(f"Niezgodna suma MD5 ({md5} != {expected_md5}) – plik zostanie pobrany ponownie.")
        partial.replace(dest)
        return dest

    def delete(self, file_id: str) -> None:
        r = self.auth.session().delete(f"{API}/files/{file_id}", timeout=60)
        if r.status_code not in (204, 404):
            r.raise_for_status()


def _md5(path: Path, should_stop: Callable[[], bool]) -> str:
    h = hashlib.md5()
    with open(path, "rb") as fh:
        while True:
            if should_stop():
                raise StopRequested()
            b = fh.read(CHUNK)
            if not b:
                break
            h.update(b)
    return h.hexdigest()
