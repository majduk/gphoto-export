"""Sync orchestration: discover (Drive + local inbox) -> download -> process -> finalize."""

from __future__ import annotations

import logging
import shutil
import threading
import time
import zipfile
from collections import deque
from pathlib import Path
from typing import Any

from .auth import AuthError, AuthManager
from .config import Settings
from .db import Database
from .drive import TAKEOUT_RE, DriveClient, StopRequested
from .i18n import tr
from .takeout import TakeoutProcessor

log = logging.getLogger(__name__)
INBOX_PREFIX = "inbox:"


class RingBufferHandler(logging.Handler):
    def __init__(self, capacity: int = 500):
        super().__init__()
        self.records: deque[dict[str, Any]] = deque(maxlen=capacity)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.records.append({
                "ts": record.created,
                "level": record.levelname,
                "msg": record.getMessage(),
            })
        except Exception:
            pass


def _is_complete_zip(path: Path) -> bool:
    try:
        with zipfile.ZipFile(path) as zf:
            zf.infolist()
        return True
    except (zipfile.BadZipFile, OSError):
        return False


class SyncService:
    def __init__(self, settings: Settings, db: Database, auth: AuthManager,
                 drive: DriveClient, processor: TakeoutProcessor,
                 on_change: Any = None):
        self.s = settings
        self.db = db
        self.auth = auth
        self.drive = drive
        self.processor = processor
        self._on_change = on_change
        self._trigger = threading.Event()
        self._stop = threading.Event()
        self._shutdown = threading.Event()
        self._thread: threading.Thread | None = None
        self.running = False
        self.activity_key = "act_idle"
        self.activity_args: dict[str, Any] = {}
        self.progress: tuple[int, int | None] | None = None

    def _set_activity(self, key: str, **kwargs: Any) -> None:
        self.activity_key = key
        self.activity_args = kwargs
        if self._on_change:
            try:
                self._on_change()
            except Exception:
                pass

    def activity_text(self, lang: str = "en") -> str:
        return tr(lang, self.activity_key, **self.activity_args)

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="sync", daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        self._shutdown.set()
        self._stop.set()
        self._trigger.set()
        if self._thread:
            self._thread.join(timeout=30)

    def trigger(self) -> None:
        self._trigger.set()

    def request_stop(self) -> None:
        if self.running:
            self._stop.set()

    def next_run_at(self) -> float | None:
        last = self.db.get("last_cycle_end")
        if not last:
            return None
        return float(last) + self.s.poll_interval_minutes * 60

    def _loop(self) -> None:
        time.sleep(5)  # let the web server come up first
        while not self._shutdown.is_set():
            self._stop.clear()
            self._trigger.clear()
            try:
                self.run_cycle()
            except Exception as e:
                log.exception("Sync cycle failed: %s", e)
                self.db.set("last_error", f"{time.strftime('%Y-%m-%d %H:%M')} {e}")
            self._trigger.wait(timeout=self.s.poll_interval_minutes * 60)

    # -- one cycle -----------------------------------------------------------
    def _should_stop(self) -> bool:
        return self._stop.is_set()

    def _progress(self, done: int, total: int | None) -> None:
        self.progress = (done, total)

    def _scan_inbox(self) -> bool:
        """Register settled takeout-*.zip files from INBOX_DIR. Returns True if any file is still being copied."""
        if not self.s.inbox_dir or not self.s.inbox_dir.exists():
            return False
        self._set_activity("act_checking_inbox")
        now = time.time()
        busy = False
        found = 0
        new = 0
        for path in sorted(self.s.inbox_dir.iterdir()):
            if not path.is_file():
                continue
            m = TAKEOUT_RE.match(path.name)
            if not m:
                continue
            found += 1
            try:
                st = path.stat()
            except OSError:
                busy = True
                continue
            if now - st.st_mtime < self.s.inbox_settle_seconds or not _is_complete_zip(path):
                log.info("Inbox file %s is still being written – skipping for now.", path.name)
                busy = True
                continue
            if self.db.upsert_part(f"{INBOX_PREFIX}{path.name}", m.group(1), path.name, st.st_size, None, None):
                new += 1
        if found:
            log.info("Local inbox: %d Takeout parts (%d new).", found, new)
        return busy

    def run_cycle(self) -> None:
        has_drive = self.auth.is_connected()
        has_inbox = self.s.inbox_dir is not None
        if not has_drive and not has_inbox:
            self._set_activity("act_waiting_auth")
            return
        self.running = True
        self.db.set("last_cycle_start", time.time())
        try:
            inbox_busy = self._scan_inbox()

            if has_drive:
                self._set_activity("act_checking_drive")
                files = self.drive.list_takeout_archives()
                new = sum(self.db.upsert_part(f.id, f.set_id, f.name, f.size, f.md5, f.created_time) for f in files)
                log.info("Google Drive: %d Takeout parts (%d new).", len(files), new)

            parts = self.db.all(
                "SELECT * FROM parts WHERE status IN ('new','downloaded','error') ORDER BY set_id, name"
            )
            for p in parts:
                if self._should_stop():
                    raise StopRequested()
                if p["drive_id"].startswith(INBOX_PREFIX):
                    self._handle_inbox_part(p)
                elif has_drive:
                    self._handle_drive_part(p)

            # Re-check inbox in case another file started copying while we processed earlier parts
            inbox_busy = self._scan_inbox() or inbox_busy
            self._finalize_ready_sets(inbox_busy)
            self.db.set("last_error", "")
            self._set_activity("act_idle")
        except StopRequested:
            log.warning("Synchronization stopped by user.")
            self._set_activity("act_stopped")
        except AuthError as e:
            log.error("%s", e)
            self._set_activity("act_auth_error")
            self.db.set("last_error", str(e))
        finally:
            self.running = False
            self.progress = None
            self.db.set("last_cycle_end", time.time())
            if self._on_change:
                try:
                    self._on_change()
                except Exception:
                    pass

    def _handle_inbox_part(self, p) -> None:
        assert self.s.inbox_dir is not None
        name, drive_id = p["name"], p["drive_id"]
        zip_path = self.s.inbox_dir / name
        try:
            if not zip_path.exists():
                raise FileNotFoundError(f"Inbox file not found: {zip_path}")
            self._set_activity("act_processing", name=name)
            self.progress = None
            c = self.processor.process_part(p["set_id"], zip_path, self._should_stop, self._progress)
            log.info(
                "%s (inbox): imported %d, skipped %d, deferred %d, errors %d.",
                name, c["imported"], c["skipped"], c["deferred"], c["errors"],
            )
            self._check_part_errors(drive_id, name, c["errors"])
            self.db.set_part_status(drive_id, "processed")
            if self.s.delete_from_inbox:
                zip_path.unlink(missing_ok=True)
        except StopRequested:
            raise
        except Exception as e:
            log.error("Inbox part %s: %s", name, e)
            self.db.set_part_status(drive_id, "error", str(e)[:500])

    def _handle_drive_part(self, p) -> None:
        name, drive_id = p["name"], p["drive_id"]
        zip_path = self.s.staging_dir / name
        try:
            if p["status"] != "downloaded" or not zip_path.exists():
                need = (p["size"] or 0) * 1.05 + 2 * 1024**3
                free = shutil.disk_usage(self.s.staging_dir).free
                if p["size"] and free < need:
                    raise IOError(
                        f"Insufficient space in {self.s.staging_dir}: free {free / 1024**3:.1f} GB, "
                        f"needed ~{need / 1024**3:.1f} GB"
                    )
                self._set_activity("act_downloading", name=name)
                log.info("Downloading %s (%.1f GB)...", name, (p["size"] or 0) / 1024**3)
                self.drive.download(drive_id, zip_path, p["size"], p["md5"], self._should_stop, self._progress)
                self.db.set_part_status(drive_id, "downloaded")

            self._set_activity("act_processing", name=name)
            self.progress = None
            c = self.processor.process_part(p["set_id"], zip_path, self._should_stop, self._progress)
            log.info(
                "%s: imported %d, skipped %d, deferred %d, errors %d.",
                name, c["imported"], c["skipped"], c["deferred"], c["errors"],
            )
            self._check_part_errors(drive_id, name, c["errors"])
            self.db.set_part_status(drive_id, "processed")
            zip_path.unlink(missing_ok=True)
        except StopRequested:
            raise
        except AuthError:
            raise
        except Exception as e:
            log.error("Part %s: %s", name, e)
            self.db.set_part_status(drive_id, "error", str(e)[:500])

    def _check_part_errors(self, drive_id: str, name: str, errors: int) -> None:
        if not errors:
            return
        key = f"attempts:{drive_id}"
        attempts = int(self.db.get(key, "0") or 0) + 1
        self.db.set(key, attempts)
        if attempts < 3:
            raise RuntimeError(f"{errors} files failed to process (see log for details)")
        log.warning("%s: %d files still failing after %d attempts – marking part as processed.", name, errors, attempts)

    def _inbox_has_unprocessed(self, set_id: str) -> bool:
        if not self.s.inbox_dir or not self.s.inbox_dir.exists():
            return False
        for path in self.s.inbox_dir.iterdir():
            if not path.is_file():
                continue
            m = TAKEOUT_RE.match(path.name)
            if m and m.group(1) == set_id:
                st = self.db.scalar("SELECT status FROM parts WHERE drive_id=?", (f"{INBOX_PREFIX}{path.name}",))
                if st != "processed":
                    return True
        return False

    def _finalize_ready_sets(self, inbox_busy: bool = False) -> None:
        now = time.time()
        stable = self.s.export_stable_hours * 3600
        for e in self.db.all("SELECT * FROM exports WHERE status IN ('pending','error') ORDER BY set_id"):
            set_id = e["set_id"]
            open_parts = self.db.scalar("SELECT COUNT(*) FROM parts WHERE set_id=? AND status!='processed'", (set_id,))
            if open_parts:
                continue
            drive_parts = self.db.scalar(
                "SELECT COUNT(*) FROM parts WHERE set_id=? AND drive_id NOT LIKE 'inbox:%'", (set_id,)
            )
            if drive_parts == 0:
                # Pure local inbox export: finalize as soon as inbox is idle and no more files for this set remain.
                if inbox_busy or self._inbox_has_unprocessed(set_id):
                    log.info("Inbox export %s: waiting for remaining files in inbox.", set_id)
                    continue
            elif now - e["last_part_seen"] < stable:
                log.info("Export %s: waiting for potential additional parts (%.1f h).",
                         set_id, (stable - (now - e["last_part_seen"])) / 3600)
                continue
            self._set_activity("act_finalizing", set_id=set_id)
            c = self.processor.finalize_set(set_id, self._should_stop)
            log.info("Export %s completed: deferred imported %d (without JSON %d), errors %d.",
                     set_id, c["imported"], c["without_json"], c["errors"])
            if c["errors"]:
                self.db.execute("UPDATE exports SET status='error', error=? WHERE set_id=?",
                                (f"{c['errors']} errors", set_id))
                continue
            self.db.execute("UPDATE exports SET status='done', completed_at=?, error=NULL WHERE set_id=?",
                            (time.time(), set_id))
            if self.s.delete_from_drive and drive_parts:
                for p in self.db.all(
                    "SELECT drive_id, name FROM parts WHERE set_id=? AND drive_id NOT LIKE 'inbox:%'", (set_id,)
                ):
                    try:
                        self.drive.delete(p["drive_id"])
                        log.info("Deleted from Drive: %s", p["name"])
                    except Exception as ex:
                        log.warning("Failed to delete %s from Drive: %s", p["name"], ex)
