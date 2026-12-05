# gphoto-export – Architecture

## 1. Goal

Automated, recurring backup of a Google Photos library (original media + metadata + albums)
to a local NAS, requiring no user intervention after one-time setup.

## 2. Core constraint: Google Photos API deprecation

On **March 31, 2025**, Google removed `photoslibrary.readonly`, `photoslibrary`, and
`photoslibrary.sharing` from the Google Photos Library API. Third-party apps can only read
media they uploaded themselves, Picker API requires manual user selection every time, and
API downloads strip GPS coordinates.

**Scheduled Google Takeout exports (to Google Drive, plus optional local inbox for email exports)
are the only official way to back up a complete library with original files and metadata:**

| Criterion | Library API | Picker API | **Takeout → Drive / Inbox (chosen)** |
|---|---|---|---|
| Whole library | ❌ (since 03.2025) | ❌ manual pick | ✅ |
| Automation | ❌ | ❌ | ✅ (every 2 months for 1 year) |
| Originals + GPS | ❌ GPS stripped | ❌ GPS stripped | ✅ |
| Metadata (description, people, favorites) | partial | partial | ✅ JSON sidecars |
| Albums | ✅ | ❌ | ✅ folders / tags |

## 3. High-level overview

```mermaid
flowchart LR
    GP["Google Photos"] -- "Takeout: every 2 months" --> GD["Google Drive /Takeout/*.zip"]
    EM["Manual email ZIPs"] --> IN["Local Inbox (INBOX_DIR)"]
    subgraph HOST["Docker / k3s"]
        subgraph APP["gphoto-export"]
            WEB["Web UI (FastAPI, EN/PL)"]
            SCH["Scheduler"]
            DRV["Drive client (Range resume, MD5)"]
            TKO["Takeout processor (ZIP, JSON matcher)"]
            META["ExifTool (metadata writer)"]
            IMP["Importer (dedup, Library, Albums/Tags)"]
            DB[("SQLite /config/state.db")]
        end
    end
    GD -- "Drive API (OAuth)" --> DRV
    IN --> SCH
    SCH --> DRV --> TKO --> META --> IMP
    IMP --> NAS["NAS: /photos/GooglePhotos/YYYY/MM"]
    WEB --- DB
    IMP --- DB
```

## 4. Streaming, part-by-part processing

Large libraries are split by Takeout into multiple 2/10/50 GB ZIP parts. Because ZIP files
have a central directory with per-entry CRC32 and uncompressed size:

1. Already-imported files are skipped **without extracting**.
2. New files are extracted one at a time to staging (`work/`), tagged with ExifTool, and
   moved atomically (`.<name>.partial` → `os.replace`) into the library.
3. Files whose JSON sidecar is in another ZIP part are held in a `deferred` queue and
   imported once all parts of the export set are processed.
4. Peak staging space ≈ 1 ZIP part + deferred files.

## 5. JSON sidecar matching (`app/matcher.py`)

Takeout sidecar filenames are inconsistent (`.supplemental-metadata.json`, duplicate indices
`(1)` moved before `.json`, `-edited` / localized suffixes, Live Photo `.MP4` paired with
`.HEIC.json`, names truncated at 51 chars).

Instead of guessing filenames, `FolderIndex` parses the `title` field of every JSON in a
folder and matches in cascade: exact `(title, dup)` → stripped edited suffix → truncated stem
prefix → same stem with different extension (Live Photo) → truncated JSON filename prefix.

## 6. Metadata (`app/metadata.py`)

Reads `photoTakenTime`, `geoData`/`geoDataExif`, `description`, `people[]`, `favorited`.
**Existing embedded tags are never overwritten** – only missing fields are populated.

| Field | Images (JPEG/HEIC/PNG/…) | Video (MP4/MOV) |
|---|---|---|
| Capture date | `DateTimeOriginal`, `CreateDate`, `OffsetTimeOriginal` | `QuickTime:CreateDate` (UTC), `Keys:CreationDate` |
| GPS | `GPSLatitude/Longitude/Altitude` | `Keys:GPSCoordinates` |
| Description | `XMP-dc:Description`, `EXIF:ImageDescription` | `XMP-dc:Description` |
| People / Album tags | `XMP-iptcExt:PersonInImage`, `XMP-dc:Subject`, `IPTC:Keywords` | `XMP-dc:Subject` |
| Favorites | `XMP-xmp:Rating=5` | `XMP-xmp:Rating=5` |
| Filesystem mtime | set to capture timestamp | set to capture timestamp |

## 7. Synology Photos & Immich External Library notes

- Synology Photos treats hardlinks as separate files (showing duplicates on the timeline).
  Use `ALBUM_LINK_MODE=tag` to store album names in `XMP-dc:Subject` and `IPTC:Keywords`,
  which both Synology Photos (conditional albums) and Immich External Library index cleanly.
- Synology DSM only triggers automatic Synology Photos indexing for writes via **SMB**, AFP,
  or File Station – not NFS. Staging work happens on local/iSCSI storage and final files are
  written as `.<name>.partial` → `rename` so indexers only see complete files.

## 8. State & resilience

SQLite (`/config/state.db`, WAL mode) tracks `exports`, `parts`, `set_json`, `media`,
`media_alias`, `albums`, and `deferred`. Every step is idempotent: downloads resume via
HTTP `Range`, interrupted ZIP processing restarts cleanly without duplicating media.
