"""Agent log files under <data_dir>/logs: size-capped rotation and a confined tail."""

import os
import shutil
import time
from pathlib import Path

MAX_BYTES = 1_000_000  # 1 MB
MAX_TAIL_LINES = 500


def logs_dir(data_dir: Path) -> Path:
    d = Path(data_dir) / "logs"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def rotate_log(path: Path, max_bytes: int = MAX_BYTES) -> bool:
    """When `path` exceeds max_bytes, copy it to `<path>.1` (replacing any older one) and
    truncate it in place. Copy-and-truncate keeps launchd's open file descriptor valid.
    Returns True when it rotated."""
    path = Path(path)
    try:
        if path.is_symlink() or path.stat().st_size <= max_bytes:
            return False
    except FileNotFoundError:
        return False
    old = path.with_name(path.name + ".1")
    shutil.copyfile(path, old)
    os.chmod(old, 0o600)
    with open(path, "r+b") as f:
        f.truncate(0)
    return True


def rotate_all(data_dir: Path, names: list[str]) -> int:
    d = logs_dir(data_dir)
    return sum(rotate_log(d / f"{n}.log") for n in names)


def tail(path: Path, root: Path, lines: int) -> list[str] | None:
    """Last `lines` lines of `path`, only when it resolves inside `root`; else None."""
    lines = max(1, min(int(lines), MAX_TAIL_LINES))
    try:
        real = Path(path).resolve(strict=True)
        if not real.is_file() or Path(root).resolve() not in real.parents:
            return None
        size = real.stat().st_size
        with open(real, "rb") as f:
            f.seek(max(0, size - 256_000))
            data = f.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    return data.splitlines()[-lines:]


def describe(path: Path, root: Path) -> tuple[int, int] | None:
    """(line count, seconds since last write) for a log inside `root`, never its text."""
    try:
        real = Path(path).resolve(strict=True)
        if not real.is_file() or Path(root).resolve() not in real.parents:
            return None
        st = real.stat()
        with open(real, "rb") as f:
            count = sum(1 for _ in f)
    except OSError:
        return None
    return count, max(0, int(time.time() - st.st_mtime))
