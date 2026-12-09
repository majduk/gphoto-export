import json
import os
import zipfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.config import Settings
from app.db import Database
from app.importer import Importer
from app.metadata import PhotoMeta, build_assignments, meta_from_json, parse_exif_date
from app.takeout import TakeoutProcessor

ROOT = "Takeout/Google Photos"
TS = 1_720_000_000  # 2024-07-03


def sidecar(title, ts=TS, **extra):
    d = {"title": title, "photoTakenTime": {"timestamp": str(ts)}, "url": "https://photos.google.com/x"}
    d.update(extra)
    return json.dumps(d)


def make_zip(path: Path, files: dict[str, bytes | str]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return path


@pytest.fixture
def env(tmp_path):
    s = Settings(
        config_dir=tmp_path / "config",
        staging_dir=tmp_path / "staging",
        library_dir=tmp_path / "photos" / "Library",
        albums_dir=tmp_path / "photos" / "Albums",
        album_link_mode="hardlink",
        timezone="Europe/Warsaw",
    )
    s.ensure_dirs()
    db = Database(s.db_path)
    imp = Importer(s, db, exiftool=None)
    return s, db, TakeoutProcessor(s, db, imp)


def test_full_flow_with_cross_part_sidecar_and_dedup(env, tmp_path):
    s, db, proc = env
    set_id = "takeout-20240801T000000Z"
    # part 1: photo in year folder + same photo in album; video whose JSON is in part 2
    p1 = make_zip(tmp_path / "p1.zip", {
        f"{ROOT}/Photos from 2024/IMG_1.jpg": b"jpeg-1",
        f"{ROOT}/Photos from 2024/IMG_1.jpg.supplemental-metadata.json": sidecar("IMG_1.jpg"),
        f"{ROOT}/Wakacje 2024/IMG_1.jpg": b"jpeg-1",
        f"{ROOT}/Wakacje 2024/IMG_1.jpg.supplemental-metadata.json": sidecar("IMG_1.jpg"),
        f"{ROOT}/Wakacje 2024/metadata.json": json.dumps({"title": "Wakacje 2024", "access": "protected"}),
        f"{ROOT}/Photos from 2024/VID_2.mp4": b"mp4-2",
        f"{ROOT}/Photos from 2023/no_json.png": b"png-3",
    })
    p2 = make_zip(tmp_path / "p2.zip", {
        f"{ROOT}/Photos from 2024/VID_2.mp4.json": sidecar("VID_2.mp4", ts=TS + 3600),
    })

    c1 = proc.process_part(set_id, p1)
    assert c1["imported"] == 1           # IMG_1 from the year folder
    assert c1["skipped"] == 1            # same IMG_1 in the album -> only a hardlink
    assert c1["deferred"] == 2           # VID_2 (JSON in part 2) + no_json
    c2 = proc.process_part(set_id, p2)
    assert c2["imported"] == 0
    f = proc.finalize_set(set_id)
    assert f["imported"] == 2 and f["without_json"] == 1 and f["errors"] == 0

    assert db.scalar("SELECT COUNT(*) FROM media") == 3
    lib = s.library_dir
    img = lib / "2024" / "07" / "IMG_1.jpg"
    assert img.read_bytes() == b"jpeg-1"
    assert int(img.stat().st_mtime) == TS
    assert (lib / "2024" / "07" / "VID_2.mp4").exists()
    assert (lib / "2023" / "01" / "no_json.png").exists()  # date from "Photos from 2023"

    link = s.albums_dir / "Wakacje 2024" / "IMG_1.jpg"
    assert link.exists()
    if os.name != "nt":
        assert link.stat().st_ino == img.stat().st_ino   # hardlink, not a copy

    assert db.scalar("SELECT COUNT(*) FROM deferred") == 0
    assert db.scalar("SELECT COUNT(*) FROM set_json") == 0

    # next (full) export: everything known -> nothing extracted, nothing new
    set2 = "takeout-20241001T000000Z"
    p3 = make_zip(tmp_path / "p3.zip", {
        f"{ROOT}/Photos from 2024/IMG_1.jpg": b"jpeg-1",
        f"{ROOT}/Photos from 2024/IMG_1.jpg.supplemental-metadata.json": sidecar("IMG_1.jpg"),
        f"{ROOT}/Photos from 2024/VID_2.mp4": b"mp4-2",
        f"{ROOT}/Photos from 2024/VID_2.mp4.json": sidecar("VID_2.mp4", ts=TS + 3600),
        f"{ROOT}/Photos from 2024/NEW.jpg": b"jpeg-new",
        f"{ROOT}/Photos from 2024/NEW.jpg.json": sidecar("NEW.jpg"),
    })
    c3 = proc.process_part(set2, p3)
    assert c3["skipped"] == 2 and c3["imported"] == 1 and c3["deferred"] == 0
    assert db.scalar("SELECT COUNT(*) FROM media") == 4


def test_name_collision_different_content(env, tmp_path):
    s, db, proc = env
    p = make_zip(tmp_path / "p.zip", {
        f"{ROOT}/Photos from 2024/IMG.jpg": b"a",
        f"{ROOT}/Photos from 2024/IMG.jpg.json": sidecar("IMG.jpg"),
        f"{ROOT}/Photos from 2024/IMG(1).jpg": b"b",
        f"{ROOT}/Photos from 2024/IMG.jpg(1).json": sidecar("IMG.jpg"),
    })
    proc.process_part("takeout-20240101T000000Z", p)
    d = s.library_dir / "2024" / "07"
    assert sorted(x.name for x in d.iterdir()) == ["IMG(1).jpg", "IMG.jpg"]


def test_meta_from_json():
    m = meta_from_json({
        "photoTakenTime": {"timestamp": "100"},
        "geoData": {"latitude": 0.0, "longitude": 0.0},
        "geoDataExif": {"latitude": 52.2, "longitude": 21.0, "altitude": 100.0},
        "description": " opis ", "people": [{"name": "Ala"}], "favorited": True,
    })
    assert m.taken_ts == 100 and m.lat == 52.2 and m.description == "opis" and m.people == ["Ala"] and m.favorited


def test_build_assignments_only_fills_missing():
    tz = ZoneInfo("Europe/Warsaw")
    meta = PhotoMeta(taken_ts=TS, lat=-33.9, lon=18.4, description="a\nb", favorited=True)
    a, extra = build_assignments(Path("x.jpg"), meta, {}, tz)
    assert "-DateTimeOriginal=2024:07:03 11:46:40" in a
    assert "-OffsetTimeOriginal=+02:00" in a
    assert "-GPSLatitudeRef=S" in a
    assert "-XMP-dc:Description=a&#10;b" in a
    assert "-XMP-xmp:Rating=5" in a
    existing = {"DateTimeOriginal": "2020:01:01 10:00:00", "GPSLatitude": 1.0, "GPSLongitude": 2.0, "Rating": 3}
    a2, _ = build_assignments(Path("x.jpg"), meta, existing, tz)
    assert not any(x.startswith(("-DateTimeOriginal", "-GPS", "-XMP-xmp:Rating")) for x in a2)

    v, extra = build_assignments(Path("x.mp4"), meta, {}, tz)
    assert "-QuickTime:CreateDate=2024:07:03 09:46:40+00:00" in v
    assert extra == ["-api", "QuickTimeUTC=1"]


def test_keywords_people_and_albums():
    tz = ZoneInfo("Europe/Warsaw")
    meta = PhotoMeta(taken_ts=TS, people=["Ala"])
    a, _ = build_assignments(Path("x.jpg"), meta, {"DateTimeOriginal": "2024:07:03 11:46:40"}, tz,
                             keywords=["Wakacje 2024", "Ala"])
    assert "-XMP-iptcExt:PersonInImage+=Ala" in a
    assert a.count("-XMP-dc:Subject+=Ala") == 1
    assert "-IPTC:Keywords+=Wakacje 2024" in a
    v, _ = build_assignments(Path("x.mp4"), PhotoMeta(), {}, tz, keywords=["Wakacje"])
    assert "-XMP-dc:Subject+=Wakacje" in v and not any(x.startswith("-IPTC") for x in v)


def test_tag_mode_no_album_dirs(tmp_path):
    s = Settings(
        config_dir=tmp_path / "config", staging_dir=tmp_path / "staging",
        library_dir=tmp_path / "photo" / "GooglePhotos", albums_dir=tmp_path / "photo" / "Albums",
        album_link_mode="tag", timezone="Europe/Warsaw",
    )
    s.ensure_dirs()
    db = Database(s.db_path)
    proc = TakeoutProcessor(s, db, Importer(s, db, exiftool=None))
    p = make_zip(tmp_path / "p.zip", {
        f"{ROOT}/Photos from 2024/IMG.jpg": b"a",
        f"{ROOT}/Photos from 2024/IMG.jpg.json": sidecar("IMG.jpg"),
        f"{ROOT}/Lato/IMG.jpg": b"a",
        f"{ROOT}/Lato/IMG.jpg.json": sidecar("IMG.jpg"),
        f"{ROOT}/Lato/metadata.json": json.dumps({"title": "Lato", "access": "protected"}),
    })
    proc.process_part("takeout-20240101T000000Z", p)
    assert not s.albums_dir.exists()
    assert db.scalar("SELECT album FROM albums") == "Lato"
    assert db.scalar("SELECT COUNT(*) FROM media") == 1
    assert s.library_tmp_dir.is_relative_to(s.staging_dir)
    assert list(s.library_tmp_dir.iterdir()) == []


def test_parse_exif_date():
    tz = ZoneInfo("Europe/Warsaw")
    expected = int(datetime(2024, 7, 3, 11, 46, 40, tzinfo=tz).timestamp())
    assert parse_exif_date("2024:07:03 11:46:40", tz) == expected
    assert parse_exif_date("2024:07:03 11:46:40+02:00", tz) == expected
    assert parse_exif_date("2024:07:03 09:46:40", tz, is_utc=True) == expected
    assert parse_exif_date("2024:07:03 11:46:40.123+02:00", tz) == expected


def test_flash_cookie_non_ascii():
    from urllib.parse import unquote
    from app.web import flash

    resp = flash(None, "Zapisano client_secret.json. Teraz połącz konto Google.", "ok")
    header = dict((k.decode(), v.decode()) for k, v in resp.raw_headers)["set-cookie"]
    raw_val = header.split("flash=", 1)[1].split(";", 1)[0]
    assert unquote(raw_val) == "ok|Zapisano client_secret.json. Teraz połącz konto Google."


def test_i18n_selection_and_strings():
    from app.i18n import STRINGS, pick_lang, tr

    assert pick_lang(None, "pl-PL,pl;q=0.9,en;q=0.8", "en") == "pl"
    assert pick_lang("en", "pl-PL,pl;q=0.9", "pl") == "en"
    assert pick_lang(None, "de-DE", "en") == "en"
    assert set(STRINGS["en"]) == set(STRINGS["pl"])
    assert "downloading foo.zip" == tr("en", "act_downloading", name="foo.zip")
    assert "pobieranie foo.zip" == tr("pl", "act_downloading", name="foo.zip")


def test_local_inbox_end_to_end(tmp_path):
    from app.auth import AuthManager
    from app.drive import DriveClient
    from app.sync import SyncService

    inbox = tmp_path / "inbox"
    s = Settings(
        config_dir=tmp_path / "config", staging_dir=tmp_path / "staging",
        library_dir=tmp_path / "photos" / "GooglePhotos", albums_dir=tmp_path / "photos" / "Albums",
        inbox_dir=inbox, delete_from_inbox=True, inbox_settle_seconds=0,
        album_link_mode="tag", timezone="Europe/Warsaw",
    )
    s.ensure_dirs()
    db = Database(s.db_path)
    auth = AuthManager(s)  # not connected to Drive – inbox should still work
    proc = TakeoutProcessor(s, db, Importer(s, db, exiftool=None))
    svc = SyncService(s, db, auth, DriveClient(auth), proc)

    # Part 1 has media, Part 2 has its JSON sidecar
    p1 = make_zip(inbox / "takeout-20261205T080000Z-1-001.zip", {
        f"{ROOT}/Photos from 2024/IMG_A.jpg": b"img-a",
    })
    p2 = make_zip(inbox / "takeout-20261205T080000Z-1-002.zip", {
        f"{ROOT}/Photos from 2024/IMG_A.jpg.json": sidecar("IMG_A.jpg"),
    })
    svc.run_cycle()

    assert not p1.exists() and not p2.exists()
    assert db.scalar("SELECT COUNT(*) FROM media") == 1
    assert db.scalar("SELECT has_json FROM media") == 1
    assert db.scalar("SELECT status FROM exports") == "done"
    assert (s.library_dir / "2024" / "07" / "IMG_A.jpg").exists()


def test_skip_trash_and_strip_album_names(env, tmp_path):
    s, db, proc = env
    p = make_zip(tmp_path / "p.zip", {
        f"{ROOT}/Kosz/DELETED.jpg": b"del",
        f"{ROOT}/Kosz/DELETED.jpg.json": sidecar("DELETED.jpg"),
        f"{ROOT}/My Album /IMG.jpg": b"img",
        f"{ROOT}/My Album /IMG.jpg.json": sidecar("IMG.jpg"),
    })
    c = proc.process_part("takeout-20261206T000000Z", p)
    assert c["skipped"] == 1 and c["imported"] == 1
    assert db.scalar("SELECT COUNT(*) FROM media") == 1
    assert db.scalar("SELECT album FROM albums") == "My Album"


def test_mqtt_discovery_and_state():
    from app.mqtt import build_discovery_configs, format_state_payload

    s = Settings(mqtt_host="mosquitto", mqtt_prefix="gphoto_export", panel_url="https://gphoto.example.ts.net")
    cfgs = dict(build_discovery_configs(s))
    assert "homeassistant/sensor/gphoto_export/media_count/config" in cfgs
    assert "homeassistant/binary_sensor/gphoto_export/takeout_stale/config" in cfgs
    assert "homeassistant/button/gphoto_export/sync_now/config" in cfgs
    assert cfgs["homeassistant/sensor/gphoto_export/status/config"]["device"]["configuration_url"] == "https://gphoto.example.ts.net"

    payload = format_state_payload({
        "running": True,
        "activity": "processing foo.zip",
        "progress": (50, 200),
        "connected": True,
        "takeout_stale": False,
        "last_error": "",
        "last_cycle_end": 1_720_000_000.0,
        "next_run_at": 1_720_021_600.0,
        "stats": {"media": 100, "media_bytes": 2 * 1024**3, "albums": 3, "without_json": 0, "deferred": 0, "parts_pending": 1, "parts_error": 0},
    })
    assert payload["progress_pct"] == 25.0
    assert payload["media_gb"] == 2.0
    assert payload["has_error"] is False
    assert payload["last_sync"].endswith("+00:00")


def test_ha_options_json_and_ingress_prefix(tmp_path):
    from types import SimpleNamespace
    from app.web import flash, ingress_prefix

    opts = tmp_path / "options.json"
    opts.write_text(json.dumps({
        "library_dir": "/media/GooglePhotos",
        "inbox_dir": "/media/_takeout_inbox",
        "album_link_mode": "TAG",
        "poll_interval_minutes": 120,
        "delete_from_drive": True,
        "default_lang": "PL",
    }), "utf-8")
    s = Settings()
    assert s.apply_ha_options(opts) is True
    assert s.config_dir == Path("/data/config")
    assert s.panel_trust_network is True
    assert s.library_dir == Path("/media/GooglePhotos")
    assert s.inbox_dir == Path("/media/_takeout_inbox")
    assert s.album_link_mode == "tag"
    assert s.poll_interval_minutes == 120
    assert s.delete_from_drive is True
    assert s.default_lang == "pl"

    req = SimpleNamespace(headers={"x-ingress-path": "/api/hassio_ingress/abc123/"}, url=SimpleNamespace(scheme="http"))
    assert ingress_prefix(req) == "/api/hassio_ingress/abc123"
    resp = flash(req, "OK")
    assert resp.headers["location"] == "/api/hassio_ingress/abc123/"
