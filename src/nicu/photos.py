"""Family photos from one local folder: which day each is from, and smaller copies to show.

The originals are only read. Copies are JPEGs without any of the original's metadata (location,
camera, comments); they live in the private data folder and go away with their original. File
names and dates never reach a log.
"""

import hashlib
import os
import random
import re
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pillow_heif
from PIL import Image, ImageOps

pillow_heif.register_heif_opener()
Image.MAX_IMAGE_PIXELS = 200_000_000  # phones take up to 200 MP; Pillow refuses twice this

SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"})
MAX_SIDE = 1600
QUALITY = 82
_EXIF_IFD, _TAKEN, _DIGITIZED = 0x8769, 36867, 36868
_TYPED = re.compile(r"(20\d\d)-(\d\d)-(\d\d)(?!\d)")
_STAMP = re.compile(r"(?<!\d)(20\d\d)(\d\d)(\d\d)(?:[_-](\d\d)(\d\d)(\d\d)\d*)?(?!\d)")


@dataclass(frozen=True)
class Photo:
    id: str
    path: Path = field(repr=False)
    at: datetime  # local, naive

    @property
    def day(self) -> date:
        return self.at.date()


@dataclass(frozen=True)
class Found:
    photos: list[Photo] = field(default_factory=list)  # oldest first
    left_out: list[str] = field(default_factory=list, repr=False)  # file names


def _made(*parts) -> datetime | None:
    try:
        return datetime(*(int(p) for p in parts))
    except ValueError:
        return None


def _exif_date(path: Path) -> datetime | None:
    with Image.open(path) as im:
        ifd = im.getexif().get_ifd(_EXIF_IFD)
    for tag in (_TAKEN, _DIGITIZED):
        try:
            return datetime.strptime(str(ifd.get(tag, "")).strip("\x00 ")[:19], "%Y:%m:%d %H:%M:%S")
        except ValueError:
            continue
    return None


def photo_date(path: Path, tz: str) -> datetime | None:
    """When a photo was taken, local time: a date typed in front of its name, else the photo's own
    date, else the stamp phones put in the name. None when none of them gives one.

    Raises when the file is not a readable image.
    """
    own = _exif_date(path)
    typed = _TYPED.match(path.name)
    if typed and (day := _made(*typed.groups())):
        return own if own and own.date() == day.date() else day
    if own:
        return own
    stamp = _STAMP.search(path.stem)
    if not stamp:
        return None
    at = _made(*(g or 0 for g in stamp.groups()))
    if at and stamp.group(4) and path.name.startswith("PXL_"):  # Pixel phones name files in UTC
        at = at.replace(tzinfo=UTC).astimezone(ZoneInfo(tz)).replace(tzinfo=None)
    return at


class PhotoLibrary:
    def __init__(self, folder: Path, cache: Path, tz: str, born: date):
        self.folder, self.cache, self.tz, self.born = folder, cache, tz, born
        self._lock = threading.Lock()
        self._dates: dict[str, datetime | None] = {}  # by id, so each file is read once
        self._known: dict[str, Photo] = {}

    def _files(self):
        for path in self.folder.rglob("*") if self.folder.is_dir() else ():
            hidden = any(part.startswith(".") for part in path.relative_to(self.folder).parts)
            if path.suffix.lower() in SUFFIXES and not hidden and not path.is_symlink() and path.is_file():
                yield path

    def scan(self, today: date) -> Found:
        """Every photo dated from the birth to today, oldest first, and the names of the rest."""
        with self._lock:
            photos, left_out, dates = [], [], {}
            for path in self._files():
                try:
                    st = path.stat()
                    name = path.relative_to(self.folder)
                    pid = hashlib.sha256(f"{name}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()[:32]
                    at = self._dates[pid] if pid in self._dates else photo_date(path, self.tz)
                except Exception:  # noqa: BLE001 - an unreadable file is left out, whatever is wrong with it
                    left_out.append(path.name)
                    continue
                dates[pid] = at
                if at is None or not self.born <= at.date() <= today:
                    left_out.append(path.name)
                else:
                    photos.append(Photo(pid, path, at))
            photos.sort(key=lambda p: (p.at, p.path.name))
            self._dates, self._known = dates, {p.id: p for p in photos}
            for old in self.cache.glob("*.jpg") if self.cache.is_dir() else ():
                if old.stem not in self._known:
                    old.unlink(missing_ok=True)
            return Found(photos, sorted(left_out))

    def copy(self, pid: str) -> Path | None:
        """The smaller copy of a photo the last scan found, made on first use."""
        photo = self._known.get(pid)
        if photo is None:
            return None
        out = self.cache / f"{photo.id}.jpg"
        if out.is_file():
            return out
        self.cache.mkdir(parents=True, exist_ok=True)
        os.chmod(self.cache, 0o700)
        with Image.open(photo.path) as im:
            icc = im.info.get("icc_profile")
            im.draft("RGB", (MAX_SIDE, MAX_SIDE))
            im = ImageOps.exif_transpose(im)
            im.thumbnail((MAX_SIDE, MAX_SIDE))
            if im.mode != "RGB":
                im, icc = im.convert("RGB"), None
            clean = Image.new("RGB", im.size)  # a new image: nothing of the original's metadata
            clean.paste(im)
        fd, tmp = tempfile.mkstemp(dir=self.cache, suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                clean.save(f, "JPEG", quality=QUALITY, optimize=True, icc_profile=icc)
            os.replace(tmp, out)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return out

    @staticmethod
    def of_the_day(photos: list[Photo], today: date) -> Photo | None:
        """One photo per date, the same for everyone; a new photo rarely changes today's."""
        return min(photos, key=lambda p: hashlib.sha256(f"{today}|{p.id}".encode()).digest(), default=None)

    @staticmethod
    def another(photos: list[Photo], after: str) -> Photo | None:
        others = [p for p in photos if p.id != after] or photos
        return random.choice(others) if others else None

