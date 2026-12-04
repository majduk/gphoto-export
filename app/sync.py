"""Sync orchestration: discover -> download -> process -> finalize, on a schedule."""

from __future__ import annotations

import logging
import shutil
import threading
import time
from collections import deque
from typing import Any

from .auth import AuthError, AuthManager
from .config import Settings
from .db import Database
from .drive import DriveClient, StopRequested
from .takeout import TakeoutProcessor

log = logging.getLogger(__name__)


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


class SyncService:
    def __init__(self, settings: Settings, db: Database, auth: AuthManager,
                 drive: DriveClient, processor: TakeoutProcessor):
        self.s = settings
        self.db = db
        self.auth = auth
        self.drive = drive
        self.processor = processor
        self._trigger = threading.Event()
        self._stop = threading.Event()
        self._shutdown = threading.Event()
        self._thread: threading.Thread | None = None
        self.running = False
        self.activity = "bezczynny"
        self.progress: tuple[int, int | None] | None = None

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
                log.exception("Cykl synchronizacji zakończony błędem: %s", e)
                self.db.set("last_error", f"{time.strftime('%Y-%m-%d %H:%M')} {e}")
            self._trigger.wait(timeout=self.s.poll_interval_minutes * 60)

    # -- one cycle -----------------------------------------------------------
    def _should_stop(self) -> bool:
        return self._stop.is_set()

    def _progress(self, done: int, total: int | None) -> None:
        self.progress = (done, total)

    def run_cycle(self) -> None:
        if not self.auth.is_connected():
            self.activity = "czeka na połączenie z kontem Google"
            return
        self.running = True
        self.db.set("last_cycle_start", time.time())
        try:
            self.activity = "sprawdzanie Google Drive"
            files = self.drive.list_takeout_archives()
            new = sum(self.db.upsert_part(f.id, f.set_id, f.name, f.size, f.md5, f.created_time) for f in files)
            log.info("Na Drive: %d części Takeout (%d nowych).", len(files), new)

            parts = self.db.all(
                "SELECT * FROM parts WHERE status IN ('new','downloaded','error') ORDER BY set_id, name"
            )
            for p in parts:
                if self._should_stop():
                    raise StopRequested()
                self._handle_part(p)

            self._finalize_ready_sets()
            self.db.set("last_error", "")
            self.activity = "bezczynny"
        except StopRequested:
            log.warning("Synchronizacja zatrzymana na żądanie.")
            self.activity = "zatrzymano"
        except AuthError as e:
            log.error("%s", e)
            self.activity = "błąd autoryzacji"
            self.db.set("last_error", str(e))
        finally:
            self.running = False
            self.progress = None
            self.db.set("last_cycle_end", time.time())

    def _handle_part(self, p) -> None:
        name, drive_id = p["name"], p["drive_id"]
        zip_path = self.s.staging_dir / name
        try:
            if p["status"] != "downloaded" or not zip_path.exists():
                need = (p["size"] or 0) * 1.05 + 2 * 1024**3
                free = shutil.disk_usage(self.s.staging_dir).free
                if p["size"] and free < need:
                    raise IOError(
                        f"Za mało miejsca w {self.s.staging_dir}: wolne {free / 1024**3:.1f} GB, "
                        f"potrzebne ~{need / 1024**3:.1f} GB"
                    )
                self.activity = f"pobieranie {name}"
                log.info("Pobieranie %s (%.1f GB)…", name, (p["size"] or 0) / 1024**3)
                self.drive.download(drive_id, zip_path, p["size"], p["md5"], self._should_stop, self._progress)
                self.db.set_part_status(drive_id, "downloaded")

            self.activity = f"przetwarzanie {name}"
            self.progress = None
            c = self.processor.process_part(p["set_id"], zip_path, self._should_stop, self._progress)
            log.info(
                "%s: nowe %d, pominięte (już są) %d, odroczone %d, błędy %d.",
                name, c["imported"], c["skipped"], c["deferred"], c["errors"],
            )
            if c["errors"]:
                key = f"attempts:{drive_id}"
                attempts = int(self.db.get(key, "0") or 0) + 1
                self.db.set(key, attempts)
                if attempts < 3:
                    raise RuntimeError(f"{c['errors']} plików nie udało się przetworzyć (szczegóły w logu)")
                log.warning("%s: %d plików nadal z błędami po %d próbach – część uznana za przetworzoną.",
                            name, c["errors"], attempts)
            self.db.set_part_status(drive_id, "processed")
            zip_path.unlink(missing_ok=True)
        except StopRequested:
            raise
        except AuthError:
            raise
        except Exception as e:
            log.error("Część %s: %s", name, e)
            self.db.set_part_status(drive_id, "error", str(e)[:500])

    def _finalize_ready_sets(self) -> None:
        now = time.time()
        stable = self.s.export_stable_hours * 3600
        for e in self.db.all("SELECT * FROM exports WHERE status IN ('pending','error') ORDER BY set_id"):
            open_parts = self.db.scalar(
                "SELECT COUNT(*) FROM parts WHERE set_id=? AND status!='processed'", (e["set_id"],)
            )
            if open_parts:
                continue
            if now - e["last_part_seen"] < stable:
                log.info("Eksport %s: czekam na ewentualne kolejne części (%.1f h).",
                         e["set_id"], (stable - (now - e["last_part_seen"])) / 3600)
                continue
            self.activity = f"finalizacja {e['set_id']}"
            c = self.processor.finalize_set(e["set_id"], self._should_stop)
            log.info("Eksport %s zakończony: odroczone zaimportowane %d (bez JSON %d), błędy %d.",
                     e["set_id"], c["imported"], c["without_json"], c["errors"])
            if c["errors"]:
                self.db.execute("UPDATE exports SET status='error', error=? WHERE set_id=?",
                                (f"{c['errors']} błędów", e["set_id"]))
                continue
            self.db.execute("UPDATE exports SET status='done', completed_at=?, error=NULL WHERE set_id=?",
                            (time.time(), e["set_id"]))
            if self.s.delete_from_drive:
                for p in self.db.all("SELECT drive_id, name FROM parts WHERE set_id=?", (e["set_id"],)):
                    try:
                        self.drive.delete(p["drive_id"])
                        log.info("Usunięto z Drive: %s", p["name"])
                    except Exception as ex:
                        log.warning("Nie udało się usunąć %s z Drive: %s", p["name"], ex)
