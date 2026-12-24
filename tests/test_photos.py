"""The photo folder: dates, order, conversion (generated placeholder images only)."""
import os
from datetime import date

import pytest
from PIL import Image

from nicu.photos import PhotoLibrary, photo_date

TZ = "America/Los_Angeles"
BORN, TODAY = date(2031, 3, 10), date(2031, 4, 1)


def make(folder, name, taken=None, size=(80, 60), color="teal", gps=False, **kw):
    folder.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", size, color)
    exif = Image.Exif()
    if taken:
        exif.get_ifd(0x8769)[36867] = taken
    if gps:
        exif.get_ifd(0x8825)[1] = "N"
        exif.get_ifd(0x8825)[2] = (12.0, 34.0, 56.0)
    for tag, v in kw.items():
        exif[int(tag[1:])] = v
    im.save(folder / name, exif=exif)
    return folder / name


@pytest.fixture
def lib(tmp_path):
    return PhotoLibrary(tmp_path / "photos", tmp_path / "cache", TZ, BORN)


def test_date_comes_from_the_photo(tmp_path):
    assert photo_date(make(tmp_path, "a.jpg", "2031:03:14 09:30:00"), TZ).isoformat() == "2031-03-14T09:30:00"


@pytest.mark.parametrize(("name", "day"), [
    ("PXL_20310314_153012345.jpg", 14),
    ("PXL_20310315_033012345.jpg", 14),  # Pixel names are in UTC: this is the evening before
    ("20310314_153012.jpg", 14),
    ("IMG_20310314_153012.jpg", 14),
    ("IMG-20310314-WA0001.jpg", 14),
    ("Screenshot_20310314-153012.png", 14),
    ("2031-03-14 bath.jpg", 14),
])
def test_date_comes_from_the_file_name_when_the_photo_has_none(tmp_path, name, day):
    assert photo_date(make(tmp_path, name), TZ).date() == date(2031, 3, day)


def test_a_date_typed_in_front_of_the_name_wins(tmp_path):
    assert photo_date(make(tmp_path, "2031-03-20 x.jpg", "2031:03:14 09:30:00"), TZ).date() == date(2031, 3, 20)


@pytest.mark.parametrize("name", ["scan.jpg", "1931234567890.jpg", "20319999_000000.jpg", "IMG_1234.jpg"])
def test_no_date_is_never_guessed(tmp_path, name):
    assert photo_date(make(tmp_path, name), TZ) is None


def test_listed_oldest_first_and_the_rest_named(lib):
    f = lib.folder
    make(f, "b.jpg", "2031:03:14 09:30:00")
    make(f, "a.jpg", "2031:03:14 18:00:00")
    make(f / "more", "c.jpg", "2031:03:11 18:00:00")
    make(f, "undated.jpg")
    make(f, "before.jpg", "2031:03:01 18:00:00")
    make(f, "future.jpg", "2031:05:01 18:00:00")
    (f / "broken.jpg").write_bytes(b"not an image")
    (f / "clip.mp4").write_bytes(b"x")
    (f / ".hidden.jpg").write_bytes(b"x")
    found = lib.scan(TODAY)
    assert [p.path.name for p in found.photos] == ["c.jpg", "b.jpg", "a.jpg"]
    assert sorted(found.left_out) == ["before.jpg", "broken.jpg", "future.jpg", "undated.jpg"]


def test_a_missing_folder_is_empty(lib):
    assert lib.scan(TODAY).photos == []


def test_links_out_of_the_folder_are_ignored(lib, tmp_path):
    outside = make(tmp_path / "elsewhere", "x.jpg", "2031:03:14 09:30:00")
    lib.folder.mkdir()
    (lib.folder / "2031-03-14 x.jpg").symlink_to(outside)
    assert lib.scan(TODAY).photos == []


def test_the_copy_is_smaller_upright_and_carries_nothing(lib):
    src = make(lib.folder, "a.jpg", "2031:03:14 09:30:00", size=(3000, 2000), gps=True, t274=6, t271="Maker")
    before = src.read_bytes()
    p = lib.scan(TODAY).photos[0]
    out = lib.copy(p.id)
    with Image.open(out) as im:
        assert im.format == "JPEG" and max(im.size) == 1600 and im.size[1] > im.size[0]
        assert not dict(im.getexif()) and "comment" not in im.info
    assert b"Maker" not in out.read_bytes()
    assert src.read_bytes() == before
    assert os.stat(lib.cache).st_mode & 0o077 == 0


def test_iphone_photos_are_converted(lib):
    from pillow_heif import from_pillow

    lib.folder.mkdir()
    from_pillow(Image.new("RGB", (64, 48), "navy")).save(lib.folder / "2031-03-14 a.HEIC")
    p = lib.scan(TODAY).photos[0]
    with Image.open(lib.copy(p.id)) as im:
        assert im.format == "JPEG"


def test_removing_a_photo_removes_its_copy(lib):
    src = make(lib.folder, "a.jpg", "2031:03:14 09:30:00")
    pid = lib.scan(TODAY).photos[0].id
    out = lib.copy(pid)
    src.unlink()
    lib.scan(TODAY)
    assert not out.exists() and lib.copy(pid) is None


@pytest.mark.parametrize("bad", ["", "../a", "zz", "0" * 32])
def test_an_unknown_id_gives_nothing(lib, bad):
    make(lib.folder, "a.jpg", "2031:03:14 09:30:00")
    lib.scan(TODAY)
    assert lib.copy(bad) is None


def test_photo_of_the_day_holds_all_day_and_changes_between_days(lib):
    for n in range(11, 31):
        make(lib.folder, f"2031-03-{n} a.jpg")
    photos = lib.scan(TODAY).photos
    assert lib.of_the_day(photos, TODAY) == lib.of_the_day(list(photos), TODAY)
    assert len({lib.of_the_day(photos, date(2031, 4, d)).id for d in range(1, 20)}) > 5
    assert lib.of_the_day([], TODAY) is None
    assert all(lib.another(photos, photos[0].id).id != photos[0].id for _ in range(30))
    assert lib.another(photos[:1], photos[0].id) == photos[0]
