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
            raise AuthError("Plik nie wygląda na client_secret.json (brak klucza 'installed' lub 'web').")
        _write_private(self.s.client_secret_path, json.dumps(data))

    def _client_config(self) -> dict:
        if not self.has_client_secret():
            raise AuthError("Brak pliku client_secret.json w katalogu /config.")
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
            raise AuthError(f"Google odrzucił autoryzację: {q['error'][0]}")
        state = (q.get("state") or [None])[0]
        if not state or "code" not in q:
            raise AuthError("Adres nie zawiera parametrów 'code' i 'state'.")
        with self._lock:
            pending = self._pending.pop(state, None)
        if pending is None:
            raise AuthError("Nieznany lub wygasły parametr 'state' – rozpocznij logowanie ponownie.")
        flow = self._flow(state=state, code_verifier=pending[0])
        flow.fetch_token(code=q["code"][0])
        creds = flow.credentials
        if not creds.refresh_token:
            raise AuthError("Google nie zwrócił refresh tokenu. Usuń dostęp aplikacji w koncie Google i spróbuj ponownie.")
        with self._lock:
            self._creds = creds
            _write_private(self.s.token_path, creds.to_json())
        log.info("Zapisano token OAuth.")

    # -- credentials -------------------------------------------------------
    def credentials(self) -> Credentials:
        with self._lock:
            if self._creds is None:
                if not self.s.token_path.exists():
                    raise AuthError("Aplikacja nie jest połączona z kontem Google.")
                self._creds = Credentials.from_authorized_user_file(str(self.s.token_path))
            creds = self._creds
            if not creds.valid:
                try:
                    creds.refresh(Request())
                except Exception as e:  # google.auth.exceptions.RefreshError
                    raise AuthError(f"Nie udało się odświeżyć tokenu ({e}). Połącz konto ponownie.") from e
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
