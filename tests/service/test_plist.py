import plistlib
from pathlib import Path
from types import SimpleNamespace

from nicu.config import ServiceConfig
from nicu.service.plist import agents, render_agent

LOGS = Path("/data/logs/x.log")
PY = Path("/proj/.venv/bin/python")
CFG_PATH = Path("/conf/c.toml")


def _cfg(until="22:30"):
    return SimpleNamespace(
        data_dir=Path("/data"), service=ServiceConfig(label_prefix="pfx", hourly_summary_until=until)
    )


def _load(spec_bytes):
    return plistlib.loads(spec_bytes)


def test_render_is_deterministic_and_complete():
    a = render_agent("web", "pfx", ["/p", "x"], run_at_load=False, keep_alive=True,
                     calendar=None, log_path=LOGS)
    b = render_agent("web", "pfx", ["/p", "x"], run_at_load=False, keep_alive=True,
                     calendar=None, log_path=LOGS)
    assert a == b
    d = _load(a)
    assert d["Label"] == "pfx.web"
    assert d["ProgramArguments"] == ["/p", "x"]
    assert d["KeepAlive"] is True
    assert d["RunAtLoad"] is False
    assert d["StandardOutPath"] == str(LOGS) == d["StandardErrorPath"]
    assert "StartCalendarInterval" not in d
    assert "ProcessType" not in d


def test_scheduled_render():
    d = _load(render_agent("pipeline", "pfx", ["/p"], run_at_load=True, keep_alive=False,
                           calendar=[{"Hour": 0, "Minute": 0}], log_path=LOGS))
    assert d["ProcessType"] == "Background"
    assert d["RunAtLoad"] is True
    assert "KeepAlive" not in d
    assert d["StartCalendarInterval"] == [{"Hour": 0, "Minute": 0}]


def test_environment_minimal_no_secrets():
    for spec in agents(_cfg(), PY, CFG_PATH, True, Path("/bin/cloudflared")):
        d = _load(spec_render(spec))
        assert set(d["EnvironmentVariables"]) <= {"PATH", "PYTHONUNBUFFERED"}
        assert "NICU" not in repr(d["EnvironmentVariables"]).upper().replace("PYTHON", "")


def spec_render(spec):
    return render_agent(spec.name, "pfx", spec.program_args, run_at_load=spec.run_at_load,
                        keep_alive=spec.keep_alive, calendar=spec.calendar,
                        log_path=Path("/data/logs") / f"{spec.name}.log")


def test_agents_values():
    specs = {s.name: s for s in agents(_cfg(), PY, CFG_PATH, False, None)}
    assert list(specs) == ["web", "pipeline", "summarize"]
    web, pipe, summ = specs["web"], specs["pipeline"], specs["summarize"]
    assert web.keep_alive and not web.run_at_load and web.calendar is None
    assert web.program_args[:4] == [str(PY), "-m", "nicu.cli", "serve"]
    assert "--deployed" in web.program_args
    assert not pipe.keep_alive and pipe.run_at_load
    assert pipe.program_args[3:] == ["pipeline", "--yes", "--if-stale", "110",
                                     "--config", str(CFG_PATH)]
    assert "110" in pipe.program_args
    assert pipe.calendar == [{"Hour": h, "Minute": 0} for h in range(0, 24, 2)]
    assert len(pipe.calendar) == 12
    assert not summ.keep_alive and summ.run_at_load
    assert "--if-due" in summ.program_args and "--yes" in summ.program_args
    assert summ.calendar[0] == {"Hour": 7, "Minute": 30}
    assert summ.calendar[1:] == [{"Hour": h, "Minute": 30} for h in range(8, 23)]
    for s in specs.values():
        assert str(CFG_PATH) in s.program_args


def test_summarize_until_respected():
    summ = next(s for s in agents(_cfg("10:15"), PY, CFG_PATH, False, None) if s.name == "summarize")
    assert summ.calendar == [{"Hour": 7, "Minute": 30}, {"Hour": 8, "Minute": 30},
                             {"Hour": 9, "Minute": 30}]


def test_tunnel_agent():
    specs = agents(_cfg(), PY, CFG_PATH, True, Path("/bin/cloudflared"))
    t = specs[-1]
    assert t.name == "tunnel" and t.keep_alive and not t.calendar
    assert t.program_args[0] == "/bin/cloudflared"
    assert t.program_args == [
        "/bin/cloudflared", "tunnel", "--no-autoupdate", "--loglevel", "warn",
        "--transport-loglevel", "warn",
        "--config", str(Path("/data/cloudflared/config.yml")), "run",
    ]  # quiet log (no tunnel or connector ids), no self-update behind the user's back


def test_web_agent_pins_the_port_and_runs_deployed():
    web = agents(_cfg(), PY, CFG_PATH, False, None)[0]
    assert web.program_args == [str(PY), "-m", "nicu.cli", "serve", "--deployed",
                                "--port", "8000", "--config", str(CFG_PATH)]


def test_no_start_drops_run_at_load_for_the_paid_agents_only():
    specs = {s.name: s for s in agents(_cfg(), PY, CFG_PATH, False, None, start_now=False)}
    assert not specs["pipeline"].run_at_load and not specs["summarize"].run_at_load
    assert specs["pipeline"].calendar and specs["summarize"].calendar  # still scheduled
    default = {s.name: s for s in agents(_cfg(), PY, CFG_PATH, False, None)}
    assert default["pipeline"].run_at_load and default["summarize"].run_at_load
