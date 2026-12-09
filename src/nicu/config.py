"""Load and validate the TOML config. Errors name keys, never values."""

import os
import tomllib
from dataclasses import dataclass
from datetime import date
from pathlib import Path

DEFAULT_DATA_DIR = Path.home() / "Library/Application Support/nicu-dashboard"
DEFAULT_CONFIG_PATH = DEFAULT_DATA_DIR / "config.toml"
DEFAULT_KEYCHAIN_SERVICE = "nicu-dashboard"
CLIENT_AUTH_MODES = ("none", "private_key_jwt")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class PatientConfig:
    key: str
    label: str
    birth_date: date
    ga_weeks: int
    ga_days: int


@dataclass(frozen=True)
class FhirConfig:
    base_url: str
    client_id: str
    redirect_uri: str
    scopes: str
    client_auth: str = "none"
    tls_cert: Path | None = None
    tls_key: Path | None = None


@dataclass(frozen=True)
class Config:
    fhir: FhirConfig
    patients: tuple[PatientConfig, ...]
    data_dir: Path
    keychain_service: str


def _get(table: dict, name: str, typ: type, where: str):
    full = f"{where}.{name}" if where else name
    if name not in table:
        raise ConfigError(f"missing config key: {full}")
    val = table[name]
    if not isinstance(val, typ) or (typ is int and isinstance(val, bool)):
        raise ConfigError(f"config key {full} must be {typ.__name__}")
    return val


def load_config(path: Path | None = None) -> Config:
    if path is None:
        env = os.environ.get("NICU_CONFIG")
        path = Path(env) if env else DEFAULT_CONFIG_PATH
    path = Path(path).expanduser()
    try:
        with path.open("rb") as f:
            raw = tomllib.load(f)
    except FileNotFoundError:
        raise ConfigError(f"config file not found: {path}") from None
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"config file is not valid TOML: {path}") from e

    fhir_raw = raw.get("fhir")
    if not isinstance(fhir_raw, dict):
        raise ConfigError("missing config section: fhir")
    base_url = _get(fhir_raw, "base_url", str, "fhir")
    if not base_url.endswith("/"):
        base_url += "/"  # endpoints are built by plain concatenation
    client_auth = fhir_raw.get("client_auth", "none")
    if not isinstance(client_auth, str) or client_auth not in CLIENT_AUTH_MODES:
        raise ConfigError(
            "config key fhir.client_auth must be one of: " + ", ".join(CLIENT_AUTH_MODES)
        )
    redirect_uri = _get(fhir_raw, "redirect_uri", str, "fhir")
    tls: dict[str, Path | None] = {}
    for name in ("tls_cert", "tls_key"):
        tls[name] = (
            Path(_get(fhir_raw, name, str, "fhir")).expanduser()
            if name in fhir_raw
            else None
        )
        if redirect_uri.startswith("https://") and tls[name] is None:
            raise ConfigError(f"missing config key: fhir.{name} (required for an https redirect_uri)")
    fhir = FhirConfig(
        base_url=base_url,
        client_id=_get(fhir_raw, "client_id", str, "fhir"),
        redirect_uri=redirect_uri,
        scopes=_get(fhir_raw, "scopes", str, "fhir"),
        client_auth=client_auth,
        tls_cert=tls["tls_cert"],
        tls_key=tls["tls_key"],
    )

    patients_raw = raw.get("patients")
    if not isinstance(patients_raw, list) or not patients_raw:
        raise ConfigError("missing config section: patients")
    patients = []
    for i, p in enumerate(patients_raw):
        where = f"patients[{i}]"
        patients.append(
            PatientConfig(
                key=_get(p, "key", str, where),
                label=_get(p, "label", str, where),
                birth_date=_get(p, "birth_date", date, where),
                ga_weeks=_get(p, "ga_weeks", int, where),
                ga_days=_get(p, "ga_days", int, where),
            )
        )
    keys = [p.key for p in patients]
    if any(k.startswith("__") for k in keys):
        raise ConfigError("patients.key must not start with '__' (reserved)")
    if len(set(keys)) != len(keys):
        raise ConfigError("duplicate patients.key values")

    data_dir = (
        Path(raw["data_dir"]).expanduser() if "data_dir" in raw else DEFAULT_DATA_DIR
    )
    return Config(
        fhir=fhir,
        patients=tuple(patients),
        data_dir=data_dir,
        keychain_service=raw.get("keychain_service", DEFAULT_KEYCHAIN_SERVICE),
    )
