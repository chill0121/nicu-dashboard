from datetime import date
from pathlib import Path

import pytest

from nicu.config import DEFAULT_DATA_DIR, AiConfig, ConfigError, load_config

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


def _https_config(tmp_path, extra=""):
    f = tmp_path / "c.toml"
    f.write_text(
        EXAMPLE.read_text().replace(
            'redirect_uri = "http://localhost:8765/callback"\n',
            'redirect_uri = "https://localhost:8765/callback"\n' + extra,
        )
    )
    return f


def test_http_config_needs_no_tls_files():
    fhir = load_config(EXAMPLE).fhir
    assert fhir.tls_cert is None and fhir.tls_key is None


@pytest.mark.parametrize(
    "extra, missing",
    [
        ("", "fhir.tls_cert"),
        ('tls_key = "/k.pem"\n', "fhir.tls_cert"),
        ('tls_cert = "/c.pem"\n', "fhir.tls_key"),
    ],
)
def test_https_without_cert_or_key_rejected(tmp_path, extra, missing):
    with pytest.raises(ConfigError) as e:
        load_config(_https_config(tmp_path, extra))
    assert missing in str(e.value)


def test_https_with_cert_and_key_expands_paths(tmp_path):
    f = _https_config(tmp_path, 'tls_cert = "~/tls/c.pem"\ntls_key = "~/tls/k.pem"\n')
    fhir = load_config(f).fhir
    assert fhir.tls_cert == Path.home() / "tls/c.pem"
    assert fhir.tls_key == Path.home() / "tls/k.pem"


def test_tls_key_wrong_type_names_key(tmp_path):
    with pytest.raises(ConfigError) as e:
        load_config(_https_config(tmp_path, "tls_cert = 5\n"))
    assert "fhir.tls_cert" in str(e.value)


def test_config_ai_and_timezone_defaults_and_validation(tmp_path):
    cfg = load_config(EXAMPLE)
    assert cfg.timezone == "America/Los_Angeles"
    assert cfg.ai == AiConfig(
        model="claude-sonnet-5-6", max_notes_per_run=60, max_usd_per_run=2.0, max_workers=4
    )
    f = tmp_path / "c.toml"
    f.write_text('timezone = "Mars/Olympus"\n' + EXAMPLE.read_text())
    with pytest.raises(ConfigError) as e:
        load_config(f)
    assert "timezone" in str(e.value) and "Olympus" not in str(e.value)
    f.write_text(
        'timezone = "UTC"\n'
        + EXAMPLE.read_text()
        + "\n[ai]\nmodel = \"m\"\nmax_notes_per_run = 5\nmax_usd_per_run = 1\nmax_workers = 2\n"
    )
    cfg = load_config(f)
    assert cfg.timezone == "UTC"
    assert cfg.ai == AiConfig(model="m", max_notes_per_run=5, max_usd_per_run=1.0, max_workers=2)
    f.write_text(EXAMPLE.read_text() + "\n[ai]\nmax_workers = 0\n")
    with pytest.raises(ConfigError) as e:
        load_config(f)
    assert "ai.max_workers" in str(e.value)


@pytest.mark.parametrize("workers", [0, 9])
def test_ai_max_workers_must_be_1_to_8(tmp_path, workers):
    f = tmp_path / "c.toml"
    f.write_text(EXAMPLE.read_text() + f"\n[ai]\nmax_workers = {workers}\n")
    with pytest.raises(ConfigError) as e:
        load_config(f)
    assert "ai.max_workers" in str(e.value) and "between 1 and 8" in str(e.value)


@pytest.mark.parametrize("usd", ["0", "nan", "inf", "-inf", "-1.0"])
def test_ai_max_usd_must_be_finite_and_positive(tmp_path, usd):
    f = tmp_path / "c.toml"
    f.write_text(EXAMPLE.read_text() + f"\n[ai]\nmax_usd_per_run = {usd}\n")
    with pytest.raises(ConfigError) as e:
        load_config(f)
    assert "ai.max_usd_per_run" in str(e.value)


def test_example_with_ai_block_uncommented_parses():
    lines = EXAMPLE.read_text().splitlines()
    start = lines.index("# [ai]")
    end = lines.index("", start)  # the [ai] block ends at the first blank line
    for i in range(start, end):
        lines[i] = lines[i].removeprefix("# ")
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "c.toml"
        f.write_text("\n".join(lines) + "\n")
        cfg = load_config(f)
    assert cfg.keychain_service == "nicu-dashboard"
    assert cfg.ai == AiConfig()


def test_sex_is_optional_and_checked(tmp_path):
    EXAMPLE_TEXT = (Path(__file__).parents[1] / "config.example.toml").read_text()
    path = tmp_path / "c.toml"
    path.write_text(EXAMPLE_TEXT)
    assert load_config(path).patients[0].sex == ""
    path.write_text(EXAMPLE_TEXT.replace('label = "Twin A"\n', 'label = "Twin A"\nsex = "male"\n'))
    assert load_config(path).patients[0].sex == "male"
    path.write_text(EXAMPLE_TEXT.replace('label = "Twin A"\n', 'label = "Twin A"\nsex = "boy"\n'))
    with pytest.raises(ConfigError, match="sex"):
        load_config(path)
