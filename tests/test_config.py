from datetime import date
from pathlib import Path

import pytest

from nicu.config import DEFAULT_DATA_DIR, ConfigError, load_config

EXAMPLE = Path(__file__).resolve().parent.parent / "config.example.toml"


def test_loads_example_config():
    cfg = load_config(EXAMPLE)
    assert [p.key for p in cfg.patients] == ["twin_a", "twin_b"]
    assert cfg.patients[0].birth_date == date(2026, 1, 1)
    assert cfg.data_dir == DEFAULT_DATA_DIR
    assert cfg.keychain_service == "nicu-dashboard"
    assert cfg.fhir.client_id == "YOUR-CLIENT-ID"


def test_env_var_path_used(tmp_path, monkeypatch):
    f = tmp_path / "c.toml"
    f.write_text(EXAMPLE.read_text().replace("nicu-dashboard\"\n\n[fhir]", "other\"\n\n[fhir]"))
    monkeypatch.setenv("NICU_CONFIG", str(f))
    assert load_config().keychain_service == "other"


def test_missing_key_message_names_key_not_value(tmp_path):
    f = tmp_path / "c.toml"
    f.write_text(EXAMPLE.read_text().replace('client_id = "YOUR-CLIENT-ID"\n', ""))
    with pytest.raises(ConfigError) as e:
        load_config(f)
    assert "fhir.client_id" in str(e.value)


def test_duplicate_patient_keys_rejected(tmp_path):
    f = tmp_path / "c.toml"
    f.write_text(EXAMPLE.read_text().replace("twin_b", "twin_a"))
    with pytest.raises(ConfigError):
        load_config(f)


def test_base_url_gets_trailing_slash(tmp_path):
    text = Path(__file__).resolve().parents[1].joinpath("config.example.toml").read_text()
    import re

    text = re.sub(r'(base_url\s*=\s*"[^"]*?)/?"', r'\1"', text, count=1)
    p = tmp_path / "c.toml"
    p.write_text(text)
    assert load_config(p).fhir.base_url.endswith("/")
    assert not load_config(p).fhir.base_url.endswith("//")


def test_client_auth_defaults_to_none():
    assert load_config(EXAMPLE).fhir.client_auth == "none"


def test_client_auth_private_key_jwt_accepted(tmp_path):
    f = tmp_path / "c.toml"
    f.write_text(
        EXAMPLE.read_text().replace(
            'client_id = "YOUR-CLIENT-ID"\n',
            'client_id = "YOUR-CLIENT-ID"\nclient_auth = "private_key_jwt"\n',
        )
    )
    assert load_config(f).fhir.client_auth == "private_key_jwt"


@pytest.mark.parametrize("bad", ['"secret-value-xyz"', "5"])
def test_client_auth_invalid_names_key_not_value(tmp_path, bad):
    f = tmp_path / "c.toml"
    f.write_text(
        EXAMPLE.read_text().replace(
            'client_id = "YOUR-CLIENT-ID"\n',
            f'client_id = "YOUR-CLIENT-ID"\nclient_auth = {bad}\n',
        )
    )
    with pytest.raises(ConfigError) as e:
        load_config(f)
    assert "fhir.client_auth" in str(e.value)
    assert "secret-value-xyz" not in str(e.value)


def test_patient_key_starting_with_double_underscore_rejected(tmp_path):
    f = tmp_path / "c.toml"
    f.write_text(EXAMPLE.read_text().replace('"twin_b"', '"__client_signing_key__"'))
    with pytest.raises(ConfigError) as e:
        load_config(f)
    assert "patients" in str(e.value)
