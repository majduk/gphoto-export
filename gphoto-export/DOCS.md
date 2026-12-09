# gphoto-export Home Assistant Add-on

Automatically archives your **Google Photos** library (originals + EXIF/XMP metadata + albums) via Google Takeout (Google Drive or local inbox) to local storage or a NAS share mounted in Home Assistant.

## Setup

1. *(Optional, recommended)* Mount your NAS photo share in Home Assistant:
   **Settings → System → Storage → Add network storage** (Usage: **Media**). It will appear under `/media/<share_name>`.
2. Set `library_dir` (e.g. `/media/<share_name>/GooglePhotos`) and `inbox_dir` in the **Configuration** tab, then start the add-on.
3. Open **gphoto-export** from the Home Assistant sidebar (Ingress).
4. Upload your Google Cloud `client_secret.json` (OAuth Desktop app with Google Drive API enabled) and sign in to Google.
5. Schedule a recurring Google Takeout export (`Google Photos` only → **Add to Drive**, `.zip`, every 2 months) – or drop manually downloaded `takeout-*.zip` files into `inbox_dir`.

## MQTT Discovery

If you run the Mosquitto broker add-on, `gphoto-export` automatically discovers it via Supervisor (`services: mqtt:want`) and registers a **gphoto-export** device with status/library sensors, a *Takeout stale (>75d)* problem sensor, and *Sync now / Stop / Retry* buttons.

Full documentation: <https://github.com/majduk/gphoto-export>
