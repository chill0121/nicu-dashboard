"""install / uninstall / status / logs for the launchd agents.

Output carries labels, counts and times only: never a path taken from the config.
Everything that touches the system (launchctl, plutil, lsof, the agents directory, the
host zone) comes in through `Deps`, so tests use fakes and a temp directory.
"""

import os
import re
import shutil
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from nicu.schedule import last_good_sync
from nicu.service import logs as logmod
from nicu.service.launchctl import (
    LSOF,
    PLUTIL,
    Launchctl,
    LaunchctlError,
    RealLaunchctl,
    Runner,
    real_runner,
)
from nicu.service.plist import SERVER_PORT, AgentSpec, agents, label_for, render_agent
from nicu.store.db import connect_readonly

ALL_NAMES = ("web", "pipeline", "summarize", "tunnel")
SCHEDULED = ("pipeline", "summarize")


def default_agents_dir() -> Path:
    return Path.home() / "Library" / "LaunchAgents"


def real_host_zone() -> str | None:
    try:
        target = os.path.realpath("/etc/localtime")
    except OSError:
        return None
    m = re.search(r"zoneinfo/(.+)$", target)
    return m.group(1) if m else None


@dataclass
class Deps:
    launchctl: Launchctl = field(default_factory=RealLaunchctl)
    run: Runner = real_runner
    agents_dir: Path = field(default_factory=default_agents_dir)
    host_zone: Callable[[], str | None] = real_host_zone
    which: Callable[[str], str | None] = shutil.which
    sleep: Callable[[float], None] = time.sleep


Out = Callable[[str], None]


def _same_zone(a: str | None, b: str) -> bool:
    if a is None:
        return False
    if a == b:
        return True
    try:  # aliases such as US/Pacific: same UTC offsets through the year
        year = datetime.now(UTC).year
        za, zb = ZoneInfo(a), ZoneInfo(b)
        return all(
            datetime(year, m, 15, 12, tzinfo=za).utcoffset()
            == datetime(year, m, 15, 12, tzinfo=zb).utcoffset()
            for m in range(1, 13)
        )
    except Exception:  # noqa: BLE001
        return False


def _plist_path(deps: Deps, label: str) -> Path:
    return deps.agents_dir / f"{label}.plist"


def _log_names(specs) -> list[str]:
    return [s if isinstance(s, str) else s.name for s in specs]


def install(cfg, deps: Deps, python: Path, config_path: Path, with_tunnel: bool, out: Out,
            start_now: bool = True) -> int:
    if not _same_zone(deps.host_zone(), cfg.timezone):
        out("Refusing: this Mac's time zone differs from the configured time zone (or could "
            "not be detected), and the schedule is written in local time. "
            "Nothing was installed.")
        return 2
    cloudflared = None
    if with_tunnel:
        found = deps.which("cloudflared")
        cf_cfg = Path(cfg.data_dir) / "cloudflared" / "config.yml"
        if not found or not cf_cfg.is_file():
            out("Refusing: the tunnel agent needs cloudflared on PATH and its config file "
                "in the data directory. Nothing was installed.")
            return 2
        cloudflared = Path(found)
    prefix = cfg.service.label_prefix
    specs: list[AgentSpec] = agents(cfg, python, config_path, with_tunnel, cloudflared, start_now)
    log_dir = logmod.logs_dir(cfg.data_dir)
    deps.agents_dir.mkdir(parents=True, exist_ok=True)
    logmod.rotate_all(cfg.data_dir, _log_names(specs))
    done = 0
    for spec in specs:
        label = label_for(prefix, spec.name)
        data = render_agent(spec.name, prefix, spec.program_args, run_at_load=spec.run_at_load,
                            keep_alive=spec.keep_alive, calendar=spec.calendar,
                            log_path=log_dir / f"{spec.name}.log")
        final = _plist_path(deps, label)
        tmp = deps.agents_dir / f".{label}.plist.tmp"
        try:
            tmp.write_bytes(data)
            if deps.run([PLUTIL, "-lint", str(tmp)]).returncode != 0:
                out(f"{label}: plist failed lint; stopped. {done} installed.")
                return 1
            if final.exists():
                out(f"{label}: overwriting the existing plist (hand edits are not kept).")
            try:
                if deps.launchctl.print(label) is not None:
                    deps.launchctl.bootout(label)
            except LaunchctlError:
                out(f"{label}: launchctl error; stopped. {done} installed.")
                return 1
            os.replace(tmp, final)
        finally:
            tmp.unlink(missing_ok=True)
        if not _bootstrap(deps, final):
            out(f"{label}: launchctl bootstrap failed; stopped. {done} installed.")
            return 1
        done += 1
        out(f"{label}: installed and loaded.")
    out(f"{done} agents installed.")
    return 0


def _bootstrap(deps: Deps, plist: Path, attempts: int = 3) -> bool:
    """Bootstrap, retrying briefly: right after a bootout launchd can still be tearing down."""
    for n in range(attempts):
        try:
            deps.launchctl.bootstrap(plist)
            return True
        except RuntimeError:
            if n < attempts - 1:
                deps.sleep(1.0)
    return False


def uninstall(cfg, deps: Deps, out: Out) -> int:
    prefix = cfg.service.label_prefix
    removed = 0
    for name in ALL_NAMES:
        label = label_for(prefix, name)
        path = _plist_path(deps, label)
        try:
            loaded = deps.launchctl.print(label) is not None
        except LaunchctlError:
            out(f"{label}: launchctl error; stopped.")
            return 1
        if loaded:
            deps.launchctl.bootout(label)
        existed = path.exists()
        if existed:
            path.unlink()
        if loaded or existed:
            removed += 1
            out(f"{label}: unloaded and removed.")
    out(f"{removed} agents removed.")
    return 0


def _fmt(dt: datetime | None, tz: str) -> str:
    return dt.astimezone(ZoneInfo(tz)).strftime("%Y-%m-%d %H:%M") if dt else "never"


def _last_summary(conn) -> datetime | None:
    best = None
    for (c,) in conn.execute("SELECT created_at FROM summaries WHERE status='ok'"):
        try:
            at = datetime.fromisoformat(c)
        except ValueError:
            continue
        at = at.astimezone(UTC) if at.tzinfo else at.replace(tzinfo=UTC)
        if best is None or at > best:
            best = at
    return best


def _safe(fn, conn):
    """A database written before a table existed (status opens it read-only, with no
    schema work) has no rows to report: treat a missing table as 'never'."""
    try:
        return fn(conn)
    except sqlite3.OperationalError:
        return None


def check_bind(run: Runner, port: int = SERVER_PORT) -> tuple[str, bool]:
    """(message, ok). Fails when any listener on the port is bound beyond 127.0.0.1."""
    unavailable = f"server port {port}: bind check unavailable (lsof failed)", False
    try:
        r = run([LSOF, "-nP", "-iTCP", "-sTCP:LISTEN"])
    except Exception:  # noqa: BLE001 - missing binary, timeout, anything
        return unavailable
    err = (getattr(r, "stderr", "") or "").strip()
    if r.returncode != 0 and not (r.stdout or "").strip() and err:
        return unavailable  # lsof exits 1 for "no matches" but then prints nothing on stderr
    addrs = set()
    for line in (r.stdout or "").splitlines():
        m = re.search(r"(\S+):(\d+) \(LISTEN\)", line)
        if m and int(m.group(2)) == port:
            addrs.add(m.group(1))
    if not addrs:
        return f"server port {port}: not listening", True
    if addrs == {"127.0.0.1"}:
        return f"server port {port}: listens on 127.0.0.1 only", True
    return f"server port {port}: FAIL, listening beyond 127.0.0.1", False


def status(cfg, deps: Deps, out: Out) -> int:
    prefix = cfg.service.label_prefix
    logmod.rotate_all(cfg.data_dir, ALL_NAMES)
    conn = connect_readonly(cfg.data_dir)
    last = {}
    if conn is not None:
        last = {"pipeline": _safe(last_good_sync, conn), "summarize": _safe(_last_summary, conn)}
        conn.close()
    failed = False
    for name in ALL_NAMES:
        label = label_for(prefix, name)
        try:
            st = deps.launchctl.print(label)
        except LaunchctlError:
            out(f"{label}: launchctl error")
            failed = True
            continue
        if st is None:
            if name == "tunnel":
                continue
            out(f"{label}: not loaded")
            continue
        code = "n/a" if st.last_exit_code is None else str(st.last_exit_code)
        line = f"{label}: loaded, last exit {code}"
        if name in SCHEDULED:
            line += f", last success {_fmt(last.get(name), cfg.timezone)}"
        out(line)
    msg, ok = check_bind(deps.run)
    out(msg)
    return 0 if ok and not failed else 1


def logs(cfg, deps: Deps, lines: int, out: Out) -> int:
    prefix = cfg.service.label_prefix
    root = logmod.logs_dir(cfg.data_dir)
    logmod.rotate_all(cfg.data_dir, ALL_NAMES)
    shown = 0
    for name in ALL_NAMES:
        if name == "tunnel":  # tunnel ids, connector ids and edge addresses: never printed
            info = logmod.describe(root / "tunnel.log", root)
            if info is not None:
                count, age = info
                out(f"== {label_for(prefix, name)} ==")
                out(f"{count} lines, last written {age // 60} min ago. Contains tunnel and "
                    "connector ids: not shown, do not paste.")
                shown += 1
            continue
        tail = logmod.tail(root / f"{name}.log", root, lines)
        if not tail:
            continue
        out(f"== {label_for(prefix, name)} (last {len(tail)} lines) ==")
        for ln in tail:
            out(ln)
        shown += 1
    if not shown:
        out("No log entries yet.")
    return 0
