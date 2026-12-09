import json

from nicu.cli import main
from nicu.fhir.client_auth import SigningKeyStore

CONFIG = """
data_dir = "{data_dir}"
keychain_service = "svc-keygen"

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
"""


def _cfg(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text(CONFIG.format(data_dir=tmp_path / "data"))
    return cfg


def test_keygen_creates_key_and_public_only_jwks(tmp_path, memory_keyring, capsys):
    out = tmp_path / "jwks.json"
    assert main(["keygen", "--config", str(_cfg(tmp_path)), "--out", str(out)]) == 0
    pem = SigningKeyStore("svc-keygen").load()
    assert pem and "PRIVATE KEY" in pem
    text = out.read_text()
    doc = json.loads(text)
    assert set(doc["keys"][0]) == {"kty", "n", "e", "kid", "alg", "use"}
    stdout = capsys.readouterr().out
    assert doc["keys"][0]["kid"] in stdout
    body = "".join(pem.splitlines()[1:-1])
    for blob in (stdout, text):
        assert "PRIVATE KEY" not in blob and body[:40] not in blob


def test_keygen_refuses_without_force_then_force_replaces(tmp_path, memory_keyring, capsys):
    cfg, out = str(_cfg(tmp_path)), tmp_path / "jwks.json"
    assert main(["keygen", "--config", cfg, "--out", str(out)]) == 0
    first = SigningKeyStore("svc-keygen").load()
    first_doc = out.read_text()
    capsys.readouterr()
    assert main(["keygen", "--config", cfg, "--out", str(out)]) == 1
    assert "--force" in capsys.readouterr().out
    assert SigningKeyStore("svc-keygen").load() == first
    assert out.read_text() == first_doc
    assert main(["keygen", "--force", "--config", cfg, "--out", str(out)]) == 0
    assert SigningKeyStore("svc-keygen").load() != first


def test_keygen_export_roundtrips(tmp_path, memory_keyring, capsys):
    cfg, out = str(_cfg(tmp_path)), tmp_path / "jwks.json"
    main(["keygen", "--config", cfg, "--out", str(out)])
    original = out.read_text()
    out.unlink()
    assert main(["keygen", "--export", "--config", cfg, "--out", str(out)]) == 0
    assert out.read_text() == original
    assert "PRIVATE KEY" not in capsys.readouterr().out


def test_keygen_export_without_key_fails(tmp_path, memory_keyring, capsys):
    out = tmp_path / "jwks.json"
    assert main(["keygen", "--export", "--config", str(_cfg(tmp_path)), "--out", str(out)]) == 1
    assert not out.exists()


def test_wipe_keeps_signing_key_and_says_so(tmp_path, memory_keyring, capsys):
    cfg, out = str(_cfg(tmp_path)), tmp_path / "jwks.json"
    main(["keygen", "--config", cfg, "--out", str(out)])
    capsys.readouterr()
    assert main(["wipe", "--yes", "--config", cfg]) == 0
    assert "signing key" in capsys.readouterr().out
    assert SigningKeyStore("svc-keygen").load() is not None
