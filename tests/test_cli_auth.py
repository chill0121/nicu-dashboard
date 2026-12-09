from datetime import UTC, datetime

import pytest
from test_cli_wipe import CONFIG

from nicu import cli
from nicu.fhir.oauth import LoginError
from nicu.secrets import TokenSet, TokenStore

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _tokens(access, patient):
    return TokenSet(access, "R-" + access, NOW, patient, "openid")


@pytest.fixture
def cfg_path(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    path = data / "config.toml"
    path.write_text(CONFIG.format(data_dir=data))
    return path


def _login_as(tokens):
    def fake(cfg, store, key, **kw):
        store.save(key, tokens)
        return tokens

    return fake


def test_auth_success(cfg_path, memory_keyring, monkeypatch, capsys):
    monkeypatch.setattr(cli, "run_local_login", _login_as(_tokens("A1", "FID-1")))
    assert cli.main(["auth", "twin_a", "--config", str(cfg_path)]) == 0
    assert TokenStore("svc-wipe").load("twin_a").access_token == "A1"


def test_auth_same_patient_as_other_key_is_rejected(
    cfg_path, memory_keyring, monkeypatch, capsys
):
    store = TokenStore("svc-wipe")
    store.save("twin_a", _tokens("A-OLD", "FID-SAME"))
    store.save("twin_b", _tokens("B-OLD", "FID-B"))
    monkeypatch.setattr(cli, "run_local_login", _login_as(_tokens("B-NEW", "FID-SAME")))
    rc = cli.main(["auth", "twin_b", "--config", str(cfg_path)])
    out = capsys.readouterr().out
    assert rc != 0
    assert "same patient as twin_a" in out and "pick the other twin" in out
    assert "FID" not in out
    assert store.load("twin_b").access_token == "B-OLD"  # previous restored
    assert store.load("twin_a").access_token == "A-OLD"


def test_auth_same_patient_without_previous_deletes_new(
    cfg_path, memory_keyring, monkeypatch, capsys
):
    store = TokenStore("svc-wipe")
    store.save("twin_a", _tokens("A-OLD", "FID-SAME"))
    monkeypatch.setattr(cli, "run_local_login", _login_as(_tokens("B-NEW", "FID-SAME")))
    assert cli.main(["auth", "twin_b", "--config", str(cfg_path)]) != 0
    assert store.load("twin_b") is None


def test_auth_failure_messages(cfg_path, memory_keyring, monkeypatch, capsys):
    def boom(exc):
        def fake(*a, **kw):
            raise exc

        return fake

    monkeypatch.setattr(cli, "run_local_login", boom(LoginError("no patient selected")))
    assert cli.main(["auth", "twin_a", "--config", str(cfg_path)]) == 1
    assert "no patient selected" in capsys.readouterr().out

    monkeypatch.setattr(cli, "run_local_login", boom(RuntimeError("SECRET-TEXT https://u")))
    assert cli.main(["auth", "twin_a", "--config", str(cfg_path)]) == 1
    out = capsys.readouterr().out
    assert "RuntimeError" in out and "SECRET-TEXT" not in out
