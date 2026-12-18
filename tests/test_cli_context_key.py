import getpass

import keyring

from nicu import cli, secrets


def test_context_key_set_stores_without_echo(memory_keyring, monkeypatch, capsys):
    monkeypatch.setattr(getpass, "getpass", lambda prompt="": "fake-secret-value")
    assert cli.main(["context-key", "set"]) == 0
    out = capsys.readouterr()
    assert out.out.strip() == "stored"
    assert "fake-secret-value" not in out.out + out.err
    assert keyring.get_password(secrets.GOOGLE_KEYRING_SERVICE, secrets.GOOGLE_KEYRING_USERNAME) == "fake-secret-value"


def test_context_key_set_empty_is_refused(memory_keyring, monkeypatch, capsys):
    monkeypatch.setattr(getpass, "getpass", lambda prompt="": "  ")
    assert cli.main(["context-key", "set"]) == 1
    assert "stored" not in capsys.readouterr().out


def test_resolve_prefers_env(memory_keyring, monkeypatch):
    monkeypatch.delenv("GOOGLE_ROUTES_API_KEY", raising=False)
    assert secrets.resolve_google_key() is None
    keyring.set_password(secrets.GOOGLE_KEYRING_SERVICE, secrets.GOOGLE_KEYRING_USERNAME, "kc")
    assert secrets.resolve_google_key().reveal() == "kc"
    monkeypatch.setenv("GOOGLE_ROUTES_API_KEY", "envval")
    key = secrets.resolve_google_key()
    assert key.reveal() == "envval" and "envval" not in repr(key) and "envval" not in str(key)
