"""launchctl access behind a small protocol. The real one uses fixed argv lists, no shell."""

import os
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

LAUNCHCTL = "/bin/launchctl"
PLUTIL = "/usr/bin/plutil"
LSOF = "/usr/sbin/lsof"
NOT_FOUND = 113  # launchctl print: "Could not find service"


class LaunchctlError(RuntimeError):
    """launchctl failed for a reason other than "service not loaded"."""


@dataclass(frozen=True)
class AgentState:
    loaded: bool
    last_exit_code: int | None


class Launchctl(Protocol):
    def bootstrap(self, plist: Path) -> None: ...
    def bootout(self, label: str) -> None: ...
    def print(self, label: str) -> AgentState | None: ...


Runner = Callable[[list[str]], "subprocess.CompletedProcess"]


def real_runner(argv: list[str]):
    return subprocess.run(argv, capture_output=True, text=True, check=False, timeout=30)


class RealLaunchctl:
    def __init__(self, run: Runner = real_runner, uid: int | None = None):
        self._run = run
        self._domain = f"gui/{os.getuid() if uid is None else uid}"

    def bootstrap(self, plist: Path) -> None:
        r = self._run([LAUNCHCTL, "bootstrap", self._domain, str(plist)])
        if r.returncode != 0:
            raise RuntimeError("launchctl bootstrap failed")

    def bootout(self, label: str) -> None:
        self._run([LAUNCHCTL, "bootout", f"{self._domain}/{label}"])

    def print(self, label: str) -> AgentState | None:
        r = self._run([LAUNCHCTL, "print", f"{self._domain}/{label}"])
        if r.returncode == NOT_FOUND:
            return None
        if r.returncode != 0:
            raise LaunchctlError("launchctl print failed")
        m = re.search(r"last exit (?:code|status) = (-?\d+)", r.stdout or "")
        return AgentState(loaded=True, last_exit_code=int(m.group(1)) if m else None)
