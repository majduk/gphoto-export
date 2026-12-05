"""Lightweight UI translations (EN / PL)."""

from __future__ import annotations

SUPPORTED_LANGS = ("en", "pl")

STRINGS: dict[str, dict[str, str]] = {
    "en": {
        "subtitle": "Google Photos → NAS",
        "warn_no_password": "Panel is not password-protected – set the",
        "warn_no_exiftool": "exiftool not found – metadata will not be written to media files.",
        "warn_takeout_stale": "No new Takeout export has arrived for over 75 days. Check whether your recurring export is still active (it expires after 1 year).",
        "sec_google": "1. Google Account",
        "upload_secret_hint": "Upload <code>client_secret.json</code> (OAuth client type <b>Desktop app</b>) from Google Cloud Console.",
        "btn_upload": "Upload",
        "btn_google_login": "Sign in with Google",
        "oauth_paste_hint": "After granting access, your browser will redirect to <code>{redirect_uri}</code> – it is normal if the page fails to load. <b>Copy the full URL from the address bar</b> and paste it below:",
        "btn_finish_login": "Finish sign-in",
        "connected_drive": "Connected to Google Drive",
        "btn_disconnect": "Disconnect account",
        "sec_sync": "2. Synchronization",
        "label_status": "Status:",
        "label_last_error": "Last error:",
        "btn_sync_now": "Sync now",
        "btn_stop": "Stop",
        "btn_retry_errors": "Retry failed ({count})",
        "sec_library": "Library",
        "stat_files": "files",
        "stat_size": "size",
        "stat_albums": "albums",
        "stat_without_json": "without JSON",
        "stat_deferred": "deferred",
        "stat_pending_parts": "parts queued",
        "meta_library": "Library:",
        "meta_albums": "Albums:",
        "meta_drive_folder": "Drive folder:",
        "meta_inbox": "Local inbox:",
        "meta_every": "every {mins} min",
        "meta_delete_drive": "delete from Drive:",
        "yes": "yes",
        "no": "no",
        "whole_drive": "(entire Drive)",
        "disabled": "(disabled)",
        "sec_exports": "Takeout Exports",
        "col_export": "Export",
        "col_parts": "Parts",
        "col_status": "Status",
        "col_completed": "Completed",
        "no_exports_hint": 'No exports yet. Schedule a recurring export in <a href="https://takeout.google.com/" target="_blank" rel="noopener">Google Takeout</a> (Google Photos only, destination "Add to Drive", every 2 months, <b>.zip</b>) or drop <code>takeout-*.zip</code> files into the local inbox.',
        "sec_log": "Log",
        "last_sync": "Last sync:",
        "next_sync": "next:",
        # activities
        "act_idle": "idle",
        "act_waiting_auth": "waiting for Google account connection",
        "act_checking_drive": "checking Google Drive",
        "act_checking_inbox": "scanning local inbox",
        "act_downloading": "downloading {name}",
        "act_processing": "processing {name}",
        "act_finalizing": "finalizing {set_id}",
        "act_stopped": "stopped",
        "act_auth_error": "authentication error",
        # flash messages
        "flash_secret_saved": "Saved client_secret.json. You can now connect your Google account.",
        "flash_error": "Error: {error}",
        "flash_auth_failed": "Sign-in failed: {error}",
        "flash_connected": "Connected to Google account. Starting synchronization.",
        "flash_disconnected": "Disconnected Google account.",
        "flash_sync_started": "Synchronization started.",
        "flash_stopping": "Stopping after the current file...",
        "flash_retrying": "Retrying failed parts.",
    },
    "pl": {
        "subtitle": "Zdjęcia Google → NAS",
        "warn_no_password": "Panel nie jest chroniony hasłem – ustaw zmienną",
        "warn_no_exiftool": "Brak exiftool – metadane nie będą zapisywane w plikach.",
        "warn_takeout_stale": "Od ponad 75 dni nie pojawił się nowy eksport Takeout. Sprawdź, czy cykliczny eksport jest aktywny (wygasa po roku).",
        "sec_google": "1. Konto Google",
        "upload_secret_hint": "Wgraj plik <code>client_secret.json</code> (klient OAuth typu <b>Desktop app</b>) z Google Cloud Console.",
        "btn_upload": "Wgraj",
        "btn_google_login": "Zaloguj w Google",
        "oauth_paste_hint": "Po zgodzie przeglądarka przejdzie na <code>{redirect_uri}</code> – jeśli strona się nie otworzy, to normalne. <b>Skopiuj cały adres z paska przeglądarki</b> i wklej poniżej:",
        "btn_finish_login": "Zakończ logowanie",
        "connected_drive": "Połączono z Google Drive",
        "btn_disconnect": "Odłącz konto",
        "sec_sync": "2. Synchronizacja",
        "label_status": "Status:",
        "label_last_error": "Ostatni błąd:",
        "btn_sync_now": "Synchronizuj teraz",
        "btn_stop": "Zatrzymaj",
        "btn_retry_errors": "Ponów błędne ({count})",
        "sec_library": "Biblioteka",
        "stat_files": "plików",
        "stat_size": "rozmiar",
        "stat_albums": "albumów",
        "stat_without_json": "bez JSON",
        "stat_deferred": "odroczonych",
        "stat_pending_parts": "części w kolejce",
        "meta_library": "Biblioteka:",
        "meta_albums": "Albumy:",
        "meta_drive_folder": "Folder na Drive:",
        "meta_inbox": "Lokalny inbox:",
        "meta_every": "co {mins} min",
        "meta_delete_drive": "usuwanie z Drive:",
        "yes": "tak",
        "no": "nie",
        "whole_drive": "(cały Drive)",
        "disabled": "(wyłączony)",
        "sec_exports": "Eksporty Takeout",
        "col_export": "Eksport",
        "col_parts": "Części",
        "col_status": "Status",
        "col_completed": "Zakończono",
        "no_exports_hint": 'Brak eksportów. Zaplanuj eksport w <a href="https://takeout.google.com/" target="_blank" rel="noopener">Google Takeout</a> (tylko Zdjęcia Google, cel „Dodaj do Dysku”, co 2 miesiące, <b>.zip</b>) lub wrzuć pliki <code>takeout-*.zip</code> do lokalnego folderu inbox.',
        "sec_log": "Dziennik",
        "last_sync": "Ostatnia synchronizacja:",
        "next_sync": "następna:",
        # activities
        "act_idle": "bezczynny",
        "act_waiting_auth": "czeka na połączenie z kontem Google",
        "act_checking_drive": "sprawdzanie Google Drive",
        "act_checking_inbox": "skanowanie lokalnego folderu inbox",
        "act_downloading": "pobieranie {name}",
        "act_processing": "przetwarzanie {name}",
        "act_finalizing": "finalizacja {set_id}",
        "act_stopped": "zatrzymano",
        "act_auth_error": "błąd autoryzacji",
        # flash messages
        "flash_secret_saved": "Zapisano client_secret.json. Teraz połącz konto Google.",
        "flash_error": "Błąd: {error}",
        "flash_auth_failed": "Logowanie nieudane: {error}",
        "flash_connected": "Połączono z kontem Google. Rozpoczynam synchronizację.",
        "flash_disconnected": "Odłączono konto Google.",
        "flash_sync_started": "Synchronizacja uruchomiona.",
        "flash_stopping": "Zatrzymywanie po bieżącym pliku...",
        "flash_retrying": "Ponawiam części z błędami.",
    },
}


def pick_lang(cookie_lang: str | None, accept_language: str | None, default: str = "en") -> str:
    if cookie_lang in SUPPORTED_LANGS:
        return cookie_lang
    if accept_language:
        for part in accept_language.split(","):
            code = part.split(";")[0].strip().lower().split("-")[0]
            if code in SUPPORTED_LANGS:
                return code
    return default if default in SUPPORTED_LANGS else "en"


def tr(lang: str, key: str, **kwargs) -> str:
    table = STRINGS.get(lang) or STRINGS["en"]
    text = table.get(key) or STRINGS["en"].get(key) or key
    return text.format(**kwargs) if kwargs else text
