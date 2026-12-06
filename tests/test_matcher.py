from app.matcher import FolderIndex, json_core, json_dup_index


def sc(title, ts=1_600_000_000):
    return {"title": title, "photoTakenTime": {"timestamp": str(ts)}}


def idx(*items):
    return FolderIndex.from_json(items, ["-edited", "-edytowano", "-edytowane"])


def test_json_core_variants():
    assert json_core("IMG_1.jpg.json") == "IMG_1.jpg"
    assert json_core("IMG_1.jpg.supplemental-metadata.json") == "IMG_1.jpg"
    assert json_core("IMG_1.jpg.supplemental-metadata(2).json") == "IMG_1.jpg"
    assert json_core("IMG_1.jpg.supplemental-me.json") == "IMG_1.jpg"
    assert json_core("IMG_1.jpg(1).json") == "IMG_1.jpg"
    assert json_dup_index("IMG_1.jpg.supplemental-metadata(2).json") == 2
    assert json_dup_index("IMG_1.jpg.json") is None


def test_exact_and_duplicates():
    i = idx(
        ("IMG_1.jpg.json", sc("IMG_1.jpg", 1)),
        ("IMG_1.jpg(1).json", sc("IMG_1.jpg", 2)),
        ("IMG_2.jpg.supplemental-metadata.json", sc("IMG_2.jpg", 3)),
    )
    assert i.match("IMG_1.jpg").data["photoTakenTime"]["timestamp"] == "1"
    assert i.match("IMG_1(1).jpg").data["photoTakenTime"]["timestamp"] == "2"
    assert i.match("IMG_2.jpg").data["photoTakenTime"]["timestamp"] == "3"
    assert i.match("IMG_3.jpg") is None


def test_edited_uses_original():
    i = idx(("IMG_1.jpg.json", sc("IMG_1.jpg")))
    assert i.match("IMG_1-edited.jpg") is not None
    assert i.match("IMG_1-edytowano.jpg") is not None
    assert i.match("IMG_1-edytowane.jpg") is not None


def test_live_photo_and_pixel_motion_video():
    i = idx(
        ("IMG_9.HEIC.supplemental-metadata.json", sc("IMG_9.HEIC")),
        ("PXL_20250526_085125765.MP.jpg.supplemental-metadata.json", sc("PXL_20250526_085125765.MP.jpg")),
    )
    assert i.match("IMG_9.MP4").title == "IMG_9.HEIC"
    assert i.match("PXL_20250526_085125765.MP").title == "PXL_20250526_085125765.MP.jpg"


def test_truncated_names():
    title = "Screenshot_20240101-101010_Some Very Long Application Name.png"
    json_name = (title + ".supplemental-metadata")[:46] + ".json"
    i = idx((json_name, sc(title)))
    # media file truncated too
    assert i.match(title[:47] + ".png") is not None
    assert i.match(title) is not None


def test_title_with_unsafe_chars():
    i = idx(("a_b.jpg.json", sc("a/b.jpg")))
    assert i.match("a_b.jpg") is not None


def test_case_insensitive():
    i = idx(("IMG_1.JPG.json", sc("IMG_1.JPG")))
    assert i.match("img_1.jpg") is not None


def test_album_json_ignored():
    i = FolderIndex.from_json([("metadata.json", {"title": "Wakacje", "access": "protected"})])
    assert i.sidecars == []
