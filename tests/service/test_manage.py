from pathlib import Path
from types import SimpleNamespace

from service_fakes import LSOF_BAD, LSOF_OK, FakeLaunchctl, Runner

from nicu.config import ServiceConfig
from nicu.service import manage
from nicu.service.logs import MAX_BYTES, rotate_log
from nicu.store.db import connect


def _deps(tmp_path, lc=None, runner=None, zone="America/Los_Angeles"):
    ad = tmp_path / "LaunchAgents"
    ad.mkdir()
    return manage.Deps(launchctl=lc or FakeLaunchctl(), run=runner or Runner(), agents_dir=ad,
                       host_zone=lambda: zone, which=lambda n: "/bin/cloudflared")


def _cfg(tmp_path, tz="America/Los_Angeles"):
    return SimpleNamespace(data_dir=tmp_path / "data", timezone=tz,
                           service=ServiceConfig(label_prefix="pfx"))


def _install(tmp_path, deps, cfg=None, tunnel=False, out=None):
    out = [] if out is None else out
    code = manage.install(cfg or _cfg(tmp_path), deps, Path("/p/python"), Path("/c/c.toml"),
                          tunnel, out.append)
    return code, "\n".join(out)


def test_install_writes_boots_and_lints(tmp_path):
    deps = _deps(tmp_path)
    code, out = _install(tmp_path, deps)
    assert code == 0
    names = sorted(p.name for p in deps.agents_dir.iterdir())
    assert names == ["pfx.pipeline.plist", "pfx.summarize.plist", "pfx.web.plist"]
    assert [c[0] for c in deps.launchctl.calls] == ["bootstrap"] * 3
    assert sum(a[0] == "/usr/bin/plutil" for a in deps.run.argvs) == 3
    assert (tmp_path / "data/logs").stat().st_mode & 0o777 == 0o700
    assert "overwrit" not in out


def test_install_idempotent_overwrites_and_boots_out(tmp_path):
    deps = _deps(tmp_path, lc=FakeLaunchctl(loaded=["pfx.web"]))
    (deps.agents_dir / "pfx.web.plist").write_text("hand edited")
    code, out = _install(tmp_path, deps)
    assert code == 0
    assert ("bootout", "pfx.web") in deps.launchctl.calls
    assert deps.launchctl.calls.index(("bootout", "pfx.web")) < deps.launchctl.calls.index(
        ("bootstrap", "pfx.web.plist"))
    assert "pfx.web" in out and "overwrit" in out
    assert b"hand edited" not in (deps.agents_dir / "pfx.web.plist").read_bytes()
    assert not [p for p in deps.agents_dir.iterdir() if p.name.endswith(".tmp")]
    code2, _ = _install(tmp_path, deps)
    assert code2 == 0


def test_install_refuses_on_zone_mismatch(tmp_path):
    deps = _deps(tmp_path, zone="America/New_York")
    code, out = _install(tmp_path, deps)
    assert code != 0 and "time zone" in out
    assert list(deps.agents_dir.iterdir()) == [] and deps.launchctl.calls == []


def test_install_lint_failure_stops(tmp_path):
    deps = _deps(tmp_path, runner=Runner(lint_ok=False))
    code, out = _install(tmp_path, deps)
    assert code != 0 and "lint" in out
    assert list(deps.agents_dir.iterdir()) == [] and deps.launchctl.calls == []


def test_install_with_tunnel_needs_config_file(tmp_path):
    deps = _deps(tmp_path)
    code, out = _install(tmp_path, deps, tunnel=True)
    assert code != 0 and "tunnel" in out
    cf = tmp_path / "data/cloudflared"
    cf.mkdir(parents=True)
    (cf / "config.yml").write_text("x")
    code, out = _install(tmp_path, deps, tunnel=True)
    assert code == 0 and (deps.agents_dir / "pfx.tunnel.plist").exists()


def test_uninstall_only_own_prefix(tmp_path):
    lc = FakeLaunchctl(loaded=["pfx.web", "pfx.pipeline"])
    deps = _deps(tmp_path, lc=lc)
    for n in ("pfx.web", "pfx.pipeline", "other.web", "pfx.unrelated"):
        (deps.agents_dir / f"{n}.plist").write_text("x")
    out = []
    assert manage.uninstall(_cfg(tmp_path), deps, out.append) == 0
    left = sorted(p.name for p in deps.agents_dir.iterdir())
    assert left == ["other.web.plist", "pfx.unrelated.plist"]
    assert ("bootout", "pfx.web") in lc.calls and ("bootout", "other.web") not in lc.calls


def _db(tmp_path):
    conn = connect(tmp_path / "data")
    conn.execute("INSERT INTO sync_runs(trigger,started_at,finished_at,status) "
                 "VALUES ('pipeline','2026-12-18T10:00:00+00:00','2026-12-18T10:05:00+00:00','ok')")
    conn.execute("INSERT INTO sync_runs(trigger,started_at,finished_at,status) "
                 "VALUES ('pipeline','2026-12-18T12:00:00+00:00','2026-12-18T12:05:00+00:00','failed')")
    conn.execute(
        "INSERT INTO summaries(patient_key,local_date,model,prompt_version,status,created_at) "
        "VALUES ('a','2026-12-18','m','v','ok','2026-12-18T15:30:00+00:00')")
    conn.commit()
    conn.close()


def test_status(tmp_path):
    _db(tmp_path)
    deps = _deps(tmp_path, lc=FakeLaunchctl(loaded=["pfx.web", "pfx.pipeline", "pfx.summarize"]),
                 runner=Runner(lsof_out=LSOF_OK))
    out = []
    code = manage.status(_cfg(tmp_path), deps, out.append)
    text = "\n".join(out)
    assert code == 0
    assert "pfx.web: loaded" in text and "pfx.tunnel" not in text
    assert "last exit 0" in text
    assert "2026-12-18 02:05" in text  # ok run 10:05Z in PT; the failed run is ignored
    assert "2026-12-18 07:30" in text  # summary 15:30Z
    assert "127.0.0.1 only" in text


def test_status_fails_on_wildcard_bind(tmp_path):
    deps = _deps(tmp_path, runner=Runner(lsof_out=LSOF_BAD))
    out = []
    assert manage.status(_cfg(tmp_path), deps, out.append) == 1
    assert "FAIL" in "\n".join(out)


def test_status_no_listener_and_no_db(tmp_path):
    deps = _deps(tmp_path, runner=Runner(lsof_out="COMMAND PID\n"))
    out = []
    assert manage.status(_cfg(tmp_path), deps, out.append) == 0
    assert "not listening" in "\n".join(out)
    assert not (tmp_path / "data/nicu.db").exists()  # status never creates the db


def test_logs_tail_cap_and_confinement(tmp_path):
    cfg = _cfg(tmp_path)
    logs = cfg.data_dir / "logs"
    logs.mkdir(parents=True)
    (logs / "web.log").write_text("\n".join(f"line{i}" for i in range(100)) + "\n")
    secret = tmp_path / "outside.log"
    secret.write_text("OUTSIDE-SECRET\n")
    (logs / "pipeline.log").symlink_to(secret)
    out = []
    deps = _deps(tmp_path)
    assert manage.logs(cfg, deps, 5, out.append) == 0
    text = "\n".join(out)
    assert "line99" in text and "line95" in text and "line94" not in text
    assert "OUTSIDE-SECRET" not in text


def test_logs_never_prints_the_tunnel_log(tmp_path):
    cfg = _cfg(tmp_path)
    logs = cfg.data_dir / "logs"
    logs.mkdir(parents=True)
    (logs / "tunnel.log").write_text("INF Registered tunnel connection TUNNEL-ID-SECRET\n" * 3)
    (logs / "pipeline.log").write_text("busy\n")
    out = []
    assert manage.logs(cfg, _deps(tmp_path), 50, out.append) == 0
    text = "\n".join(out)
    assert "TUNNEL-ID-SECRET" not in text and "Registered" not in text
    assert "busy" in text  # the other agents still show their lines
    assert "pfx.tunnel" in text and "3 lines" in text and "do not paste" in text


def test_logs_tunnel_only_log_is_not_reported_as_empty(tmp_path):
    cfg = _cfg(tmp_path)
    logs = cfg.data_dir / "logs"
    logs.mkdir(parents=True)
    (logs / "tunnel.log").write_text("x\n")
    out = []
    manage.logs(cfg, _deps(tmp_path), 50, out.append)
    assert "No log entries yet." not in "\n".join(out)


def test_rotate_log(tmp_path):
    f = tmp_path / "a.log"
    f.write_bytes(b"x" * (MAX_BYTES + 1))
    assert rotate_log(f) is True
    assert (tmp_path / "a.log.1").stat().st_size == MAX_BYTES + 1
    assert f.stat().st_size == 0
    f.write_bytes(b"y" * 10)
    assert rotate_log(f) is False
    f.write_bytes(b"z" * (MAX_BYTES + 5))
    rotate_log(f)  # keeps just one .1
    assert (tmp_path / "a.log.1").read_bytes()[:1] == b"z"
    assert not (tmp_path / "a.log.2").exists()
    assert rotate_log(tmp_path / "missing.log") is False


def test_status_bind_check_unavailable_states(tmp_path):
    for runner in (
        Runner(lsof_rc=1, lsof_err="lsof: command failed"),
        Runner(lsof_raises=FileNotFoundError("lsof")),
        Runner(lsof_raises=TimeoutError()),
    ):
        out = []
        assert manage.status(_cfg(tmp_path), _deps_fresh(tmp_path, runner), out.append) == 1
        text = "\n".join(out)
        assert "bind check unavailable" in text and "not listening" not in text


def _deps_fresh(tmp_path, runner):
    d = tmp_path / f"la{id(runner)}"
    d.mkdir()
    return manage.Deps(launchctl=FakeLaunchctl(), run=runner, agents_dir=d,
                       host_zone=lambda: "America/Los_Angeles", which=lambda n: None)


def test_lsof_no_matches_is_not_unavailable(tmp_path):
    out = []
    deps = _deps(tmp_path, runner=Runner(lsof_rc=1, lsof_out=""))
    assert manage.status(_cfg(tmp_path), deps, out.append) == 0
    assert "not listening" in "\n".join(out)


def test_status_launchctl_error_is_not_not_loaded(tmp_path):
    out = []
    deps = _deps(tmp_path, lc=FakeLaunchctl(print_error=True), runner=Runner(lsof_out=LSOF_OK))
    assert manage.status(_cfg(tmp_path), deps, out.append) == 1
    text = "\n".join(out)
    assert "launchctl error" in text and "not loaded" not in text


def test_install_launchctl_error_stops(tmp_path):
    deps = _deps(tmp_path, lc=FakeLaunchctl(print_error=True))
    code, out = _install(tmp_path, deps)
    assert code != 0 and "launchctl error" in out
    assert not [p for p in deps.agents_dir.iterdir()]


def test_bootstrap_retries_then_succeeds(tmp_path):
    deps = _deps(tmp_path, lc=FakeLaunchctl(bootstrap_failures=2))
    slept = []
    deps.sleep = slept.append
    code, _ = _install(tmp_path, deps)
    assert code == 0 and len(slept) == 2


def test_bootstrap_gives_up_and_leaves_no_tmp(tmp_path):
    deps = _deps(tmp_path, lc=FakeLaunchctl(bootstrap_failures=99))
    deps.sleep = lambda s: None
    code, out = _install(tmp_path, deps)
    assert code != 0 and "bootstrap failed" in out
    assert not [p for p in deps.agents_dir.iterdir() if p.name.endswith(".tmp")]


def test_tmp_removed_when_replace_fails(tmp_path, monkeypatch):
    deps = _deps(tmp_path)
    monkeypatch.setattr(manage.os, "replace", lambda a, b: (_ for _ in ()).throw(OSError("x")))
    try:
        _install(tmp_path, deps)
    except OSError:
        pass
    assert not [p for p in deps.agents_dir.iterdir() if p.name.endswith(".tmp")]


def test_uninstall_includes_tunnel(tmp_path):
    lc = FakeLaunchctl(loaded=["pfx.tunnel"])
    deps = _deps(tmp_path, lc=lc)
    (deps.agents_dir / "pfx.tunnel.plist").write_text("x")
    assert manage.uninstall(_cfg(tmp_path), deps, [].append) == 0
    assert ("bootout", "pfx.tunnel") in lc.calls
    assert not (deps.agents_dir / "pfx.tunnel.plist").exists()


def test_status_tolerates_database_without_newer_tables(tmp_path):
    """A database made before the summaries table existed: status reads it read-only and must not crash."""
    import sqlite3

    data = tmp_path / "data"
    data.mkdir()
    conn = sqlite3.connect(data / "nicu.db")
    conn.execute("CREATE TABLE sync_runs (id INTEGER PRIMARY KEY, trigger TEXT NOT NULL, "
                 "started_at TEXT NOT NULL, finished_at TEXT, status TEXT)")
    conn.commit()
    conn.close()
    deps = _deps(tmp_path, lc=FakeLaunchctl(loaded=["pfx.web", "pfx.pipeline", "pfx.summarize"]),
                 runner=Runner(lsof_out=LSOF_OK))
    out = []
    assert manage.status(_cfg(tmp_path), deps, out.append) == 0
    text = "\n".join(out)
    assert "never" in text
