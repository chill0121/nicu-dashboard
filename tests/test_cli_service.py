
from service_fakes import LSOF_OK, FakeLaunchctl, Runner

from nicu import cli
from nicu.cli import main
from nicu.service import manage

CONFIG = """
data_dir = "{d}"
keychain_service = "svc-cli-service"

[fhir]
base_url = "https://fhir.example.test/R4/"
client_id = "c"
redirect_uri = "http://127.0.0.1:8765/callback"
scopes = "openid"

[[patients]]
key = "twin_a"
label = "Twin A"
birth_date = 2026-01-01
ga_weeks = 30
ga_days = 0

[service]
label_prefix = "pfx"
"""


def _setup(tmp_path, monkeypatch, zone="America/Los_Angeles"):
    data = tmp_path / "private-data-dir"
    cfgf = tmp_path / "private-conf.toml"
    cfgf.write_text(CONFIG.format(d=data))
    agents = tmp_path / "private-agents"
    agents.mkdir()
    deps = manage.Deps(launchctl=FakeLaunchctl(), run=Runner(lsof_out=LSOF_OK),
                       agents_dir=agents, host_zone=lambda: zone,
                       which=lambda n: "/bin/cloudflared")
    monkeypatch.setattr(cli, "_service_deps", lambda: deps)
    return cfgf, deps


def test_install_status_logs_uninstall_print_labels_only(tmp_path, monkeypatch, capsys):
    cfgf, deps = _setup(tmp_path, monkeypatch)
    outs = []
    for argv in (["install"], ["status"], ["logs"], ["uninstall"]):
        assert main(["service", *argv, "--config", str(cfgf)]) == 0
        outs.append(capsys.readouterr().out)
    assert "pfx.web" in outs[0] and "3" in outs[0]
    for out in outs:
        for secret in ("private-data-dir", "private-conf", "private-agents", str(tmp_path)):
            assert secret not in out
    assert list(deps.agents_dir.iterdir()) == []


def test_install_zone_mismatch(tmp_path, monkeypatch, capsys):
    cfgf, deps = _setup(tmp_path, monkeypatch, zone="Europe/Paris")
    assert main(["service", "install", "--config", str(cfgf)]) != 0
    assert "time zone" in capsys.readouterr().out
    assert list(deps.agents_dir.iterdir()) == []


def test_logs_lines_option(tmp_path, monkeypatch, capsys):
    cfgf, _ = _setup(tmp_path, monkeypatch)
    logs = tmp_path / "private-data-dir/logs"
    logs.mkdir(parents=True)
    (logs / "web.log").write_text("".join(f"l{i}\n" for i in range(30)))
    assert main(["service", "logs", "--lines", "3", "--config", str(cfgf)]) == 0
    out = capsys.readouterr().out
    assert "l29" in out and "l27" in out and "l26" not in out


def _big_log(data_dir, name):
    logs = data_dir / "logs"
    logs.mkdir(parents=True)
    f = logs / f"{name}.log"
    f.write_bytes(b"x" * 1_000_100)
    return f


def test_scheduled_commands_rotate_their_log(tmp_path, monkeypatch):
    from unittest.mock import patch

    cfgf, _ = _setup(tmp_path, monkeypatch)
    data = tmp_path / "private-data-dir"
    f = _big_log(data, "pipeline")
    monkeypatch.setattr(cli, "pipeline_is_fresh", lambda *a: True)
    assert main(["pipeline", "--yes", "--if-stale", "5", "--config", str(cfgf)]) == 0
    assert f.stat().st_size == 0 and (f.parent / "pipeline.log.1").exists()
    g = f.parent / "summarize.log"
    g.write_bytes(b"x" * 1_000_100)
    monkeypatch.setattr(cli, "summary_due", lambda *a: (False, "too_early"))
    assert main(["summarize", "--yes", "--if-due", "--config", str(cfgf)]) == 0
    assert g.stat().st_size == 0 and (f.parent / "summarize.log.1").exists()
    w = f.parent / "web.log"
    w.write_bytes(b"x" * 1_000_100)
    with patch("uvicorn.run"):
        assert main(["serve", "--config", str(cfgf)]) == 0
    assert w.stat().st_size == 0 and (f.parent / "web.log.1").exists()


def test_install_no_start_writes_agents_without_run_at_load(tmp_path, monkeypatch, capsys):
    import plistlib

    cfgf, deps = _setup(tmp_path, monkeypatch)
    assert main(["service", "install", "--no-start", "--config", str(cfgf)]) == 0
    for name in ("pipeline", "summarize"):
        data = plistlib.loads((deps.agents_dir / f"pfx.{name}.plist").read_bytes())
        assert data["RunAtLoad"] is False and "StartCalendarInterval" in data
