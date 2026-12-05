"""Google OAuth 2.0 handling (Drive scope) with token persistence.

Works with both OAuth client types:
* "Desktop app" (recommended) - redirect goes to http://localhost:<port>/... ; if the
  browser is not on the NAS the user simply pastes the final URL into the panel.
* "Web application" - when the panel is reachable under a registered redirect URI.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path

from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow

from .config import Settings

log = logging.getLogger(__name__)

# The callback may be plain http inside a LAN; the code exchange itself goes over https.
os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")


class AuthError(RuntimeError):
    pass


class AuthManager:
    def __init__(self, settings: Settings):
        self.s = settings
        self._lock = threading.Lock()
        self._creds: Credentials | None = None
        self._pending: dict[str, tuple[str | None, float]] = {}  # state -> (code_verifier, ts)

    # -- client secret -----------------------------------------------------
    def has_client_secret(self) -> bool:
        return self.s.client_secret_path.exists()

    def save_client_secret(self, raw: bytes) -> None:
        data = json.loads(raw.decode("utf-8"))
        if not ({"installed", "web"} & data.keys()):
            raise AuthError("File does not look like client_secret.json (missing 'installed' or 'web' key).")
        _write_private(self.s.client_secret_path, json.dumps(data))

    def _client_config(self) -> dict:
        if not self.has_client_secret():
            raise AuthError("Missing client_secret.json in /config.")
        return json.loads(self.s.client_secret_path.read_text("utf-8"))

    # -- flow --------------------------------------------------------------
    def _flow(self, state: str | None = None, code_verifier: str | None = None) -> Flow:
        flow = Flow.from_client_config(
            self._client_config(),
            scopes=self.s.oauth_scopes,
            state=state,
            code_verifier=code_verifier,
            autogenerate_code_verifier=code_verifier is None,
        )
        flow.redirect_uri = self.s.oauth_redirect_uri
        return flow

    def start(self) -> str:
        flow = self._flow()
        url, state = flow.authorization_url(
            access_type="offline", prompt="consent", include_granted_scopes="true"
        )
        now = time.time()
        with self._lock:
            self._pending = {k: v for k, v in self._pending.items() if now - v[1] < 3600}
            self._pending[state] = (flow.code_verifier, now)
        return url

    def finish(self, authorization_response: str) -> None:
        """Accepts the full redirect URL (from the callback or pasted by the user)."""
        from urllib.parse import parse_qs, urlparse

        q = parse_qs(urlparse(authorization_response.strip()).query)
        if "error" in q:
            raise AuthError(f"Google rejected authorization: {q['error'][0]}")
        state = (q.get("state") or [None])[0]
        if not state or "code" not in q:
            raise AuthError("URL is missing 'code' or 'state' query parameters.")
        with self._lock:
            pending = self._pending.pop(state, None)
        if pending is None:
            raise AuthError("Unknown or expired 'state' parameter – please start sign-in again.")
        flow = self._flow(state=state, code_verifier=pending[0])
        flow.fetch_token(code=q["code"][0])
        creds = flow.credentials
        if not creds.refresh_token:
            raise AuthError("Google did not return a refresh token. Revoke app access in your Google Account and try again.")
        with self._lock:
            self._creds = creds
            _write_private(self.s.token_path, creds.to_json())
        log.info("Saved OAuth token.")

    # -- credentials -------------------------------------------------------
    def credentials(self) -> Credentials:
        with self._lock:
            if self._creds is None:
                if not self.s.token_path.exists():
                    raise AuthError("Application is not connected to a Google account.")
                self._creds = Credentials.from_authorized_user_file(str(self.s.token_path))
            creds = self._creds
            if not creds.valid:
                try:
                    creds.refresh(Request())
                except Exception as e:  # google.auth.exceptions.RefreshError
                    raise AuthError(f"Failed to refresh token ({e}). Please reconnect your account.") from e
                _write_private(self.s.token_path, creds.to_json())
            return creds

    def session(self) -> AuthorizedSession:
        return AuthorizedSession(self.credentials())

    def is_connected(self) -> bool:
        return self.s.token_path.exists()

    def account_email(self) -> str | None:
        try:
            r = self.session().get("https://www.googleapis.com/drive/v3/about", params={"fields": "user"}, timeout=30)
            r.raise_for_status()
            return r.json().get("user", {}).get("emailAddress")
        except Exception:
            return None

    def disconnect(self) -> None:
        with self._lock:
            self._creds = None
            if self.s.token_path.exists():
                self.s.token_path.unlink()


def _write_private(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content, "utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
