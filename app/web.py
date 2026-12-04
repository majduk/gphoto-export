"""Web panel (FastAPI) + application wiring."""

from __future__ import annotations

import logging
import logging.handlers
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.templating import Jinja2Templates

from . import __version__
from .auth import AuthError, AuthManager
from .config import settings
from .db import Database
from .drive import DriveClient
from .importer import Importer
from .metadata import ExifTool
from .sync import RingBufferHandler, SyncService
from .takeout import TakeoutProcessor

log = logging.getLogger("gphoto_export")

# ---------------------------------------------------------------------------
# wiring
# ---------------------------------------------------------------------------
ring = RingBufferHandler()


def _setup_logging() -> None:
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    fh = logging.handlers.RotatingFileHandler(settings.config_dir / "gphoto-export.log",
                                              maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    ring.setLevel(logging.INFO)
    for h in (sh, fh, ring):
        root.addHandler(h)
    for noisy in ("googleapiclient", "urllib3", "google.auth", "httpx"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


class App:
    def __init__(self) -> None:
        settings.ensure_dirs()
        _setup_logging()
        for leftover in settings.library_tmp_dir.iterdir():  # interrupted imports
            if leftover.is_file():
                leftover.unlink(missing_ok=True)
        self.db = Database(settings.db_path)
        self.auth = AuthManager(settings)
        self.exiftool = ExifTool() if ExifTool.available() else None
        if self.exiftool is None:
            log.warning("Nie znaleziono exiftool – metadane nie będą zapisywane w plikach.")
        self.importer = Importer(settings, self.db, self.exiftool)
        self.processor = TakeoutProcessor(settings, self.db, self.importer)
        self.drive = DriveClient(self.auth, settings.drive_folder_name)
        self.sync = SyncService(settings, self.db, self.auth, self.drive, self.processor)


state: App | None = None


@asynccontextmanager
async def lifespan(_: FastAPI):
    global state
    state = App()
    state.sync.start()
    log.info("gphoto-export %s uruchomiony (panel na porcie %s).", __version__, settings.port)
    yield
    state.sync.shutdown()
    if state.exiftool:
        state.exiftool.close()


app = FastAPI(title="gphoto-export", lifespan=lifespan, docs_url=None, redoc_url=None)
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
security = HTTPBasic(auto_error=False)


def S() -> App:
    assert state is not None
    return state


# ---------------------------------------------------------------------------
# security
# ---------------------------------------------------------------------------
def require_auth(request: Request, creds: HTTPBasicCredentials | None = Depends(security)) -> None:
    if settings.panel_password:
        ok = creds is not None and secrets.compare_digest(
            creds.username.encode(), settings.panel_user.encode()
        ) & secrets.compare_digest(creds.password.encode(), settings.panel_password.encode())
        if not ok:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, headers={"WWW-Authenticate": 'Basic realm="gphoto-export"'})
    if request.method == "POST":  # basic CSRF protection (works behind Tailscale/ reverse proxies)
        origin = request.headers.get("origin") or request.headers.get("referer")
        allowed = {request.headers.get("host"), request.headers.get("x-forwarded-host")}
        if origin and urlparse(origin).netloc not in allowed:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Nieprawidłowe pochodzenie żądania")


def flash(request: Request, msg: str, level: str = "ok") -> RedirectResponse:
    resp = RedirectResponse("/", status_code=303)
    resp.set_cookie("flash", quote(f"{level}|{msg}", safe=""), max_age=30, httponly=True, samesite="lax")
    return resp


# ---------------------------------------------------------------------------
# views
# ---------------------------------------------------------------------------
def _status_payload() -> dict:
    s = S()
    db = s.db
    exports = [dict(r) for r in db.all("SELECT * FROM exports ORDER BY set_id DESC LIMIT 20")]
    for e in exports:
        e["parts"] = db.scalar("SELECT COUNT(*) FROM parts WHERE set_id=?", (e["set_id"],))
        e["parts_done"] = db.scalar("SELECT COUNT(*) FROM parts WHERE set_id=? AND status='processed'", (e["set_id"],))
    newest = db.scalar("SELECT MAX(first_seen) FROM exports")
    return {
        "version": __version__,
        "connected": s.auth.is_connected(),
        "has_client_secret": s.auth.has_client_secret(),
        "exiftool": s.exiftool is not None,
        "running": s.sync.running,
        "activity": s.sync.activity,
        "progress": s.sync.progress,
        "last_cycle_end": float(db.get("last_cycle_end") or 0) or None,
        "next_run_at": s.sync.next_run_at(),
        "last_error": db.get("last_error") or "",
        "stats": db.stats(),
        "exports": exports,
        "errors": [dict(r) for r in db.all("SELECT name, error FROM parts WHERE status='error'")],
        "takeout_stale": bool(newest and time.time() - newest > 75 * 86400),
        "logs": list(ring.records)[-150:],
        "settings": {
            "library_dir": str(settings.library_dir),
            "albums_dir": str(settings.albums_dir),
            "album_link_mode": settings.album_link_mode,
            "poll_interval_minutes": settings.poll_interval_minutes,
            "delete_from_drive": settings.delete_from_drive,
            "drive_folder_name": settings.drive_folder_name or "(cały Drive)",
            "redirect_uri": settings.oauth_redirect_uri,
            "panel_protected": bool(settings.panel_password),
        },
    }


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True}


@app.get("/", response_class=HTMLResponse, dependencies=[Depends(require_auth)])
def index(request: Request):
    data = _status_payload()
    fl = request.cookies.get("flash")
    fl_decoded = unquote(fl) if fl else None
    flash_msg = fl_decoded.split("|", 1) if fl_decoded and "|" in fl_decoded else None
    resp = templates.TemplateResponse(request, "index.html", {"d": data, "flash": flash_msg})
    if fl:
        resp.delete_cookie("flash")
    return resp


@app.get("/api/status", dependencies=[Depends(require_auth)])
def api_status() -> JSONResponse:
    return JSONResponse(_status_payload())


@app.post("/client-secret", dependencies=[Depends(require_auth)])
async def upload_client_secret(request: Request, file: UploadFile = File(...)):
    try:
        S().auth.save_client_secret(await file.read())
    except (AuthError, ValueError) as e:
        return flash(request, f"Błąd: {e}", "err")
    return flash(request, "Zapisano client_secret.json. Teraz połącz konto Google.")


@app.get("/auth/start", dependencies=[Depends(require_auth)])
def auth_start(request: Request):
    try:
        return RedirectResponse(S().auth.start(), status_code=303)
    except AuthError as e:
        return flash(request, str(e), "err")


@app.get("/oauth/callback", dependencies=[Depends(require_auth)])
def oauth_callback(request: Request):
    try:
        S().auth.finish(str(request.url))
    except Exception as e:
        return flash(request, f"Logowanie nieudane: {e}", "err")
    S().sync.trigger()
    return flash(request, "Połączono z kontem Google. Rozpoczynam synchronizację.")


@app.post("/auth/paste", dependencies=[Depends(require_auth)])
def auth_paste(request: Request, url: str = Form(...)):
    try:
        S().auth.finish(url)
    except Exception as e:
        return flash(request, f"Logowanie nieudane: {e}", "err")
    S().sync.trigger()
    return flash(request, "Połączono z kontem Google. Rozpoczynam synchronizację.")


@app.post("/auth/disconnect", dependencies=[Depends(require_auth)])
def auth_disconnect(request: Request):
    S().auth.disconnect()
    return flash(request, "Odłączono konto Google.")


@app.post("/sync/run", dependencies=[Depends(require_auth)])
def sync_run(request: Request):
    S().sync.trigger()
    return flash(request, "Synchronizacja uruchomiona.")


@app.post("/sync/stop", dependencies=[Depends(require_auth)])
def sync_stop(request: Request):
    S().sync.request_stop()
    return flash(request, "Zatrzymywanie po bieżącym pliku…")


@app.post("/parts/retry", dependencies=[Depends(require_auth)])
def parts_retry(request: Request):
    S().db.execute("UPDATE parts SET status='new', error=NULL WHERE status='error'")
    S().sync.trigger()
    return flash(request, "Ponawiam części z błędami.")
