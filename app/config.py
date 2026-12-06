"""Runtime configuration read from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on", "tak"}


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return int(raw) if raw not in (None, "") else default


def _list(name: str, default: str) -> list[str]:
    raw = os.environ.get(name, default)
    return [x.strip() for x in raw.split(",") if x.strip()]


@dataclass
class Settings:
    config_dir: Path = field(default_factory=lambda: Path(os.environ.get("CONFIG_DIR", "/config")))
    staging_dir: Path = field(default_factory=lambda: Path(os.environ.get("STAGING_DIR", "/data/staging")))
    library_dir: Path = field(default_factory=lambda: Path(os.environ.get("LIBRARY_DIR", "/photos/Library")))
    albums_dir: Path = field(default_factory=lambda: Path(os.environ.get("ALBUMS_DIR", "/photos/Albums")))
    # Optional local folder where manually downloaded takeout-*.zip files can be dropped.
    inbox_dir: Path | None = field(
        default_factory=lambda: Path(v) if (v := os.environ.get("INBOX_DIR", "").strip()) else None
    )
    delete_from_inbox: bool = field(default_factory=lambda: _bool("DELETE_FROM_INBOX", True))
    inbox_settle_seconds: int = field(default_factory=lambda: _int("INBOX_SETTLE_SECONDS", 30))

    # hardlink | symlink | copy | tag | none
    #   tag = album names written as XMP/IPTC keywords (best for Synology Photos:
    #         build "conditional albums" from tags; no duplicate files)
    album_link_mode: str = field(default_factory=lambda: os.environ.get("ALBUM_LINK_MODE", "hardlink").lower())
    album_tag_prefix: str = field(default_factory=lambda: os.environ.get("ALBUM_TAG_PREFIX", ""))
    # Path pattern inside LIBRARY_DIR. Tokens: {year} {month} {day}
    library_layout: str = field(default_factory=lambda: os.environ.get("LIBRARY_LAYOUT", "{year}/{month}"))

    poll_interval_minutes: int = field(default_factory=lambda: _int("POLL_INTERVAL_MINUTES", 360))
    # An export set is considered complete when no new part appeared for this long.
    export_stable_hours: int = field(default_factory=lambda: _int("EXPORT_STABLE_HOURS", 6))
    delete_from_drive: bool = field(default_factory=lambda: _bool("DELETE_FROM_DRIVE", False))
    write_json_sidecars: bool = field(default_factory=lambda: _bool("WRITE_JSON_SIDECARS", False))
    # Optional: only look into this Drive folder (name). Empty = whole Drive.
    drive_folder_name: str = field(default_factory=lambda: os.environ.get("DRIVE_FOLDER_NAME", "Takeout"))

    timezone: str = field(default_factory=lambda: os.environ.get("TZ", "Europe/Warsaw"))

    # OAuth
    oauth_redirect_uri: str = field(
        default_factory=lambda: os.environ.get("OAUTH_REDIRECT_URI", "http://localhost:8080/oauth/callback")
    )

    # Web panel
    panel_user: str = field(default_factory=lambda: os.environ.get("PANEL_USER", "admin"))
    panel_password: str = field(default_factory=lambda: os.environ.get("PANEL_PASSWORD", ""))
    panel_trust_network: bool = field(default_factory=lambda: _bool("PANEL_TRUST_NETWORK", False))
    panel_frame_ancestors: str = field(default_factory=lambda: os.environ.get("PANEL_FRAME_ANCESTORS", "").strip())
    panel_url: str = field(default_factory=lambda: os.environ.get("PANEL_URL", "").strip())
    port: int = field(default_factory=lambda: _int("PORT", 8080))
    default_lang: str = field(default_factory=lambda: os.environ.get("DEFAULT_LANG", "en").lower())

    # MQTT (Home Assistant Discovery)
    mqtt_host: str = field(default_factory=lambda: os.environ.get("MQTT_HOST", "").strip())
    mqtt_port: int = field(default_factory=lambda: _int("MQTT_PORT", 1883))
    mqtt_username: str = field(default_factory=lambda: os.environ.get("MQTT_USERNAME", "").strip())
    mqtt_password: str = field(default_factory=lambda: os.environ.get("MQTT_PASSWORD", ""))
    mqtt_prefix: str = field(default_factory=lambda: os.environ.get("MQTT_PREFIX", "gphoto_export").strip().strip("/"))
    mqtt_discovery_prefix: str = field(
        default_factory=lambda: os.environ.get("MQTT_DISCOVERY_PREFIX", "homeassistant").strip().strip("/")
    )
    mqtt_publish_interval: int = field(default_factory=lambda: _int("MQTT_PUBLISH_INTERVAL", 30))

    # Localised suffixes Google adds to edited copies.
    edited_suffixes: list[str] = field(
        default_factory=lambda: _list(
            "EDITED_SUFFIXES",
            "-edited,-edytowano,-edytowane,-bearbeitet,-modifié,-modificato,-editado,-bewerkt,-redigerad,-upravené",
        )
    )
    skip_trash: bool = field(default_factory=lambda: _bool("SKIP_TRASH", True))

    @property
    def db_path(self) -> Path:
        return self.config_dir / "state.db"

    @property
    def token_path(self) -> Path:
        return self.config_dir / "token.json"

    @property
    def client_secret_path(self) -> Path:
        return self.config_dir / "client_secret.json"

    @property
    def library_tmp_dir(self) -> Path:
        # Files are extracted and tagged here (local/iSCSI disk), then copied into the
        # library under a non-media ".partial" name and renamed - so indexers such as
        # Synology Photos only ever see complete, final files.
        return self.staging_dir / "work"

    @property
    def uses_album_dirs(self) -> bool:
        return self.album_link_mode in {"hardlink", "symlink", "copy"}

    @property
    def oauth_scopes(self) -> list[str]:
        if self.delete_from_drive:
            return ["https://www.googleapis.com/auth/drive"]
        return ["https://www.googleapis.com/auth/drive.readonly"]

    def ensure_dirs(self) -> None:
        for d in (self.config_dir, self.staging_dir, self.library_dir, self.library_tmp_dir):
            d.mkdir(parents=True, exist_ok=True)
        if self.uses_album_dirs:
            self.albums_dir.mkdir(parents=True, exist_ok=True)
        if self.inbox_dir is not None:
            self.inbox_dir.mkdir(parents=True, exist_ok=True)


settings = Settings()
