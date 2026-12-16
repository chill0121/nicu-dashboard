import fcntl
import os
import threading

import pytest

from nicu.locking import AlreadyRunning, file_lock


def test_file_lock_second_acquire_raises_already_running(tmp_path):
    path = tmp_path / "sync.lock"
    with file_lock(path), pytest.raises(AlreadyRunning), file_lock(path):
        pass
    with file_lock(path):  # free again after release
        pass


def test_lock_file_mode_is_private(tmp_path):
    path = tmp_path / "sync.lock"
    with file_lock(path):
        assert (os.stat(path).st_mode & 0o777) == 0o600


def test_lock_released_on_exception(tmp_path):
    path = tmp_path / "sync.lock"
    with pytest.raises(RuntimeError), file_lock(path):
        raise RuntimeError("boom")
    fd = os.open(path, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # would raise if still held
    finally:
        os.close(fd)


def test_second_acquire_fails_fast_instead_of_blocking(tmp_path):
    path = tmp_path / "sync.lock"
    outcome: list[str] = []

    def second():
        try:
            with file_lock(path):
                outcome.append("acquired")
        except AlreadyRunning:
            outcome.append("already_running")

    with file_lock(path):
        t = threading.Thread(target=second, daemon=True)
        t.start()
        t.join(timeout=2)
        assert not t.is_alive(), "second acquire blocked instead of failing"
    assert outcome == ["already_running"]
