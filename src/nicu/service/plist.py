"""launchd agent definitions and deterministic plist rendering."""

import plistlib
from dataclasses import dataclass
from pathlib import Path

from nicu.schedule import PIPELINE_STALE_MINUTES

SERVER_PORT = 8000  # shared with `nicu serve`'s default and the bind check
SUMMARY_FIRST = (7, 30)
ENV = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "PYTHONUNBUFFERED": "1"}


@dataclass(frozen=True)
class AgentSpec:
    name: str
    program_args: list[str]
    run_at_load: bool
    keep_alive: bool
    calendar: list[dict[str, int]] | None


def label_for(prefix: str, name: str) -> str:
    return f"{prefix}.{name}"


def render_agent(
    name: str,
    label_prefix: str,
    program_args: list[str],
    *,
    run_at_load: bool,
    keep_alive: bool,
    calendar: list[dict[str, int]] | None,
    log_path: Path,
) -> bytes:
    d: dict = {
        "Label": label_for(label_prefix, name),
        "ProgramArguments": list(program_args),
        "RunAtLoad": run_at_load,
        "StandardOutPath": str(log_path),
        "StandardErrorPath": str(log_path),
        "EnvironmentVariables": dict(ENV),
    }
    if keep_alive:
        d["KeepAlive"] = True
    if calendar:
        d["StartCalendarInterval"] = [dict(c) for c in calendar]
        d["ProcessType"] = "Background"
    return plistlib.dumps(d, sort_keys=True)


def _summary_slots(until: str) -> list[dict[str, int]]:
    uh, um = (int(x) for x in until.split(":"))
    slots = [{"Hour": SUMMARY_FIRST[0], "Minute": SUMMARY_FIRST[1]}]
    slots += [{"Hour": h, "Minute": 30} for h in range(8, 24) if (h, 30) <= (uh, um)]
    return slots


def agents(cfg, python: Path, config_path: Path, with_tunnel: bool,
           cloudflared: Path | None, start_now: bool = True) -> list[AgentSpec]:
    """`start_now=False` writes the pipeline and summarize agents without RunAtLoad, so
    installing starts no paid run; they then first run at their next calendar slot."""
    base = [str(python), "-m", "nicu.cli"]
    conf = ["--config", str(config_path)]
    specs = [
        AgentSpec("web", base + ["serve", "--deployed", "--port", str(SERVER_PORT)] + conf, False, True, None),
        AgentSpec(
            "pipeline",
            base + ["pipeline", "--yes", "--if-stale", str(PIPELINE_STALE_MINUTES)] + conf,
            start_now, False, [{"Hour": h, "Minute": 0} for h in range(0, 24, 2)],
        ),
        AgentSpec(
            "summarize", base + ["summarize", "--yes", "--if-due"] + conf, start_now, False,
            _summary_slots(cfg.service.hourly_summary_until),
        ),
    ]
    if with_tunnel:
        if cloudflared is None:
            raise ValueError("cloudflared path required for the tunnel agent")
        cf = Path(cfg.data_dir) / "cloudflared" / "config.yml"
        specs.append(AgentSpec(
            "tunnel", [str(cloudflared), "tunnel", "--no-autoupdate", "--loglevel", "warn",
             "--transport-loglevel", "warn",
             "--config", str(cf), "run"], False, True, None
        ))
    return specs
