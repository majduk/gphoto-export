# gphoto-export

[![build](https://github.com/majduk/gphoto-export/actions/workflows/build.yml/badge.svg)](https://github.com/majduk/gphoto-export/actions/workflows/build.yml)

Image: `ghcr.io/majduk/gphoto-export:latest` (`linux/amd64`, `linux/arm64`) · License: [MIT](LICENSE)

Self-hosted appliance that automatically archives **Google Photos** (originals + full metadata + albums) to a local **NAS** (Synology Photos, Immich External Library, or plain folders). Runs in Docker or Kubernetes (k3s) with a multilingual web UI (`EN` / `PL`).

> **Why Google Takeout instead of the Google Photos API?**
> Since March 31, 2025, Google removed `photoslibrary.readonly` from the Google Photos Library API. Third-party apps can only read photos they uploaded themselves, Picker API requires manual selection, and API downloads strip GPS coordinates. Scheduled Google Takeout exports are the only official, automated way to archive an entire library with original metadata.
> See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for details.

## How it works

1. **Two archive sources:**
   - **Google Drive (automated):** Google Takeout exports `takeout-*.zip` archives to your Drive every 2 months. `gphoto-export` discovers new parts, downloads them with HTTP Range resume and MD5 verification.
   - **Local inbox (optional):** Drop manually downloaded `takeout-*.zip` archives (e.g. from email links when Drive quota is tight) into `INBOX_DIR` – they are processed through the exact same pipeline.
2. **Streaming deduplication:** Previously imported files are skipped directly from the ZIP central directory without extracting.
3. **Metadata restoration:** Matches Takeout JSON sidecars (including truncated names, duplicates, edited copies, and Live Photos) and writes missing EXIF/XMP tags via ExifTool (capture date, GPS, description, people, favorites). Existing embedded metadata is never overwritten.
4. **Clean library output:** Writes files into `YYYY/MM` folders (`LIBRARY_LAYOUT`) and represents Google albums as hardlinks, symlinks, copies, or **XMP/IPTC tags** (`ALBUM_LINK_MODE=tag` for Synology Photos / Immich External Library).

## Installation

- **Home Assistant OS (Add-on):** in Home Assistant go to *Settings → Add-ons → Add-on Store → (⋮) Repositories* and add `https://github.com/majduk/gphoto-export`, then install **gphoto-export** (includes Ingress sidebar panel & automatic Mosquitto MQTT discovery).
- **Kubernetes / k3s** (e.g. Raspberry Pi cluster + Synology NAS): see [docs/DEPLOY-K3S.md](docs/DEPLOY-K3S.md).
- **Docker Compose:** follow the steps below.

### 1. Google Cloud project (one-time, ~5 min)

1. Open [Google Cloud Console](https://console.cloud.google.com/) and create a project (e.g. `gphoto-export`).
2. **APIs & Services → Library** → enable **Google Drive API**.
3. **Google Auth Platform → Overview / Audience**: select **External**, fill in app name and email.
4. **Data Access (Scopes)**: add `https://www.googleapis.com/auth/drive.readonly` (or `.../auth/drive` if you enable `DELETE_FROM_DRIVE=true`).
5. **Important:** under **Audience**, click **Publish app** (status *In production*). In *Testing* mode refresh tokens expire after 7 days. Google verification is not required for personal use – click *Advanced → Go to gphoto-export* during your one-time sign-in.
6. **Clients (Credentials) → Create OAuth client ID** → type **Desktop app** → download JSON.

### 2. Scheduled Google Takeout

Open [takeout.google.com](https://takeout.google.com/) → *Deselect all* → select only **Google Photos** → *Next step*:

- Destination: **Add to Drive** (or **Send download link via email** for a one-off initial import via `INBOX_DIR` if Drive quota is full)
- Frequency: **Export every 2 months for 1 year**
- File type: **`.zip`** (`.tgz` is not supported), size: **2 GB** or **10 GB**

> Takeout exports to Drive count against your Google storage quota. Enable `DELETE_FROM_DRIVE=true` to clean up archives after import, and use incremental exports (*Only new and updated items*) for recurring runs. After 1 year the schedule expires – the web panel warns if no new export appears for 75 days.

### 3. Docker Compose

1. Create host directories for config, staging (needs free space ≈ 1 ZIP part + a few GB), and photos.
2. Copy `.env.example` to `.env` and set at least `PANEL_PASSWORD`.
3. Set `user:` in `docker-compose.yml` to your host `UID:GID` (`id <username>`).
4. Start the container:
   ```bash
   docker compose up -d
   ```

### 4. Sign in

1. Open `http://<host>:8080` and log in (`PANEL_USER` / `PANEL_PASSWORD`).
2. Upload your `client_secret.json`.
3. Click **Sign in with Google** and grant access. The browser redirects to `http://localhost:8080/oauth/callback?...` (it is normal if the page fails to load). **Copy the full URL from the address bar**, paste it into the panel, and click **Finish sign-in**.

## Configuration

See [.env.example](.env.example) for all options. Key variables:

| Variable | Default | Description |
|---|---|---|
| `PANEL_PASSWORD` | – | HTTP Basic password for the web panel |
| `DEFAULT_LANG` | `en` | Fallback UI language (`en` / `pl`); overridden by browser or switcher |
| `POLL_INTERVAL_MINUTES` | `360` | How often to check Drive and local inbox |
| `DRIVE_FOLDER_NAME` | `Takeout` | Drive folder containing Takeout ZIPs (empty = entire Drive) |
| `DELETE_FROM_DRIVE` | `false` | Delete Drive ZIPs after import (requires `drive` scope; reconnect account) |
| `INBOX_DIR` | – | Optional local folder for manually downloaded `takeout-*.zip` files |
| `DELETE_FROM_INBOX` | `true` | Delete local inbox ZIPs after successful processing |
| `ALBUM_LINK_MODE` | `hardlink` | `hardlink` / `symlink` / `copy` / `tag` / `none` |
| `ALBUM_TAG_PREFIX` | – | Optional prefix for album tags in `tag` mode |
| `LIBRARY_LAYOUT` | `{year}/{month}` | Directory layout inside `LIBRARY_DIR` |
| `EXPORT_STABLE_HOURS` | `6` | Hours with no new Drive parts before finalizing deferred files |
| `WRITE_JSON_SIDECARS` | `false` | Write original Takeout JSON next to each imported file |

### Synology Photos & Immich External Library

- Mount your shared `photo` folder and set `LIBRARY_DIR=/photos/GooglePhotos`.
- Use `ALBUM_LINK_MODE=tag`: Google album names are written into `XMP-dc:Subject` and `IPTC:Keywords`, avoiding duplicate timeline entries (hardlinks appear twice in Synology Photos).
- For Synology Photos automatic indexing, write over **SMB** (or locally) – files written over NFS are not auto-indexed by DSM.

### Home Assistant integration (MQTT Discovery + sidebar panel)

`gphoto-export` integrates natively with Home Assistant (no HACS install needed):

1. **MQTT Discovery:** set `MQTT_HOST` (and optional `MQTT_USERNAME`/`MQTT_PASSWORD`) to your MQTT broker (e.g. Mosquitto). A **gphoto-export** device appears automatically in Home Assistant with sensors (status, media count, library size, albums, progress, last sync, last error), binary sensors (running, error, Takeout stale >75d), and buttons (Sync now, Stop, Retry failed).
2. **Sidebar panel (iframe):** in Home Assistant go to *Settings → Dashboards → Add Dashboard → Webpage*, enter your HTTPS panel URL, choose an icon (e.g. `mdi:google-photos`), and enable *Show in sidebar*. Set `PANEL_FRAME_ANCESTORS` to your Home Assistant origin and (if only exposed on a private VPN/tailnet) leave `PANEL_PASSWORD` empty with `PANEL_TRUST_NETWORK=true` so browsers and the HA Companion App don't block Basic Auth in iframes.

## Tests

```bash
docker compose run --rm --no-deps gphoto-export python -m pytest -q tests
```
