"""Load and validate the TOML config. Errors name keys, never values."""

import math
import os
import tomllib
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_DATA_DIR = Path.home() / "Library/Application Support/nicu-dashboard"
DEFAULT_CONFIG_PATH = DEFAULT_DATA_DIR / "config.toml"
DEFAULT_KEYCHAIN_SERVICE = "nicu-dashboard"
CLIENT_AUTH_MODES = ("none", "private_key_jwt")
DEFAULT_TIMEZONE = "America/Los_Angeles"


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
class AiConfig:
    model: str = "claude-sonnet-5-5"
    max_notes_per_run: int = 60
    max_usd_per_run: float = 2.0
    max_workers: int = 4


@dataclass(frozen=True)
class SummaryConfig:
    """Daily AI summary settings, read from the [ai] table (summary_* keys)."""

    model: str = "claude-sonnet-5-5"
    max_usd_per_run: float = 1.0
    recent_days: int = 3


MAX_SUMMARY_RECENT_DAYS = 30

ROLES = ("parent", "family")


@dataclass(frozen=True)
class UserConfig:
    name: str
    role: Literal["parent", "family"]


@dataclass(frozen=True)
class WebConfig:
    users: dict[str, UserConfig] = field(default_factory=dict)  # lowercase email -> user
    dev_user: str | None = None
    refresh_cooldown_s: int = 300


@dataclass(frozen=True)
class Config:
    fhir: FhirConfig
    patients: tuple[PatientConfig, ...]
    data_dir: Path
    keychain_service: str
    timezone: str = DEFAULT_TIMEZONE
    ai: AiConfig = AiConfig()
    summary: SummaryConfig = SummaryConfig()
    web: WebConfig = WebConfig()


def _get(table: dict, name: str, typ: type, where: str):
    full = f"{where}.{name}" if where else name
    if name not in table:
        raise ConfigError(f"missing config key: {full}")
    val = table[name]
    if not isinstance(val, typ) or (typ is int and isinstance(val, bool)):
        raise ConfigError(f"config key {full} must be {typ.__name__}")
    return val


def _parse_timezone(raw: dict) -> str:
    name = raw.get("timezone", DEFAULT_TIMEZONE)
    if not isinstance(name, str):
        raise ConfigError("config key timezone must be str")
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ConfigError("config key timezone must be an IANA time zone name") from None
    return name


def _parse_ai(raw: dict) -> AiConfig:
    table = raw.get("ai", {})
    if not isinstance(table, dict):
        raise ConfigError("config section ai must be a table")
    d = AiConfig()
    model = _get(table, "model", str, "ai") if "model" in table else d.model
    if not model:
        raise ConfigError("config key ai.model must not be empty")
    ints = {}
    for name in ("max_notes_per_run", "max_workers"):
        ints[name] = _get(table, name, int, "ai") if name in table else getattr(d, name)
        if ints[name] < 1:
            raise ConfigError(
                "config key ai.max_workers must be between 1 and 8"
                if name == "max_workers"
                else f"config key ai.{name} must be at least 1"
            )
    if ints["max_workers"] > 8:
        raise ConfigError("config key ai.max_workers must be between 1 and 8")
    usd = table.get("max_usd_per_run", d.max_usd_per_run)
    if isinstance(usd, bool) or not isinstance(usd, int | float):
        raise ConfigError("config key ai.max_usd_per_run must be a number")
    if not math.isfinite(usd) or usd <= 0:
        raise ConfigError("config key ai.max_usd_per_run must be finite and positive")
    return AiConfig(
        model=model,
        max_notes_per_run=ints["max_notes_per_run"],
        max_usd_per_run=float(usd),
        max_workers=ints["max_workers"],
    )


def _parse_summary(raw: dict) -> SummaryConfig:
    table = raw.get("ai", {})
    if not isinstance(table, dict):
        raise ConfigError("config section ai must be a table")
    d = SummaryConfig()
    model = _get(table, "summary_model", str, "ai") if "summary_model" in table else d.model
    if not model:
        raise ConfigError("config key ai.summary_model must not be empty")
    usd = table.get("summary_max_usd_per_run", d.max_usd_per_run)
    if isinstance(usd, bool) or not isinstance(usd, int | float):
        raise ConfigError("config key ai.summary_max_usd_per_run must be a number")
    if not math.isfinite(usd) or usd <= 0:
        raise ConfigError("config key ai.summary_max_usd_per_run must be finite and positive")
    days = (
        _get(table, "summary_recent_days", int, "ai")
        if "summary_recent_days" in table
        else d.recent_days
    )
    if not 1 <= days <= MAX_SUMMARY_RECENT_DAYS:
        raise ConfigError(
            f"config key ai.summary_recent_days must be between 1 and {MAX_SUMMARY_RECENT_DAYS}"
        )
    return SummaryConfig(model=model, max_usd_per_run=float(usd), recent_days=days)


def _parse_web(raw: dict) -> WebConfig:
    table = raw.get("web", {})
    if not isinstance(table, dict):
        raise ConfigError("config section web must be a table")
    users_raw = table.get("users", {})
    if not isinstance(users_raw, dict):
        raise ConfigError("config section web.users must be a table")
    users: dict[str, UserConfig] = {}
    for i, (email, u) in enumerate(users_raw.items()):
        where = f"web.users[{i}]"  # index, not the email: errors never carry values
        if not isinstance(u, dict):
            raise ConfigError(f"config key {where} must be a table")
        name = _get(u, "name", str, where)
        if not name.strip():
            raise ConfigError(f"config key {where}.name must not be empty")
        role = _get(u, "role", str, where)
        if role not in ROLES:
            raise ConfigError(f"config key {where}.role must be one of: " + ", ".join(ROLES))
        key = email.strip().lower()
        if key in users:
            raise ConfigError("duplicate web.users emails")
        users[key] = UserConfig(name=name, role=role)
    dev = _get(table, "dev_user", str, "web") if "dev_user" in table else None
    cooldown = (
        _get(table, "refresh_cooldown_s", int, "web")
        if "refresh_cooldown_s" in table
        else WebConfig().refresh_cooldown_s
    )
    if cooldown < 0:
        raise ConfigError("config key web.refresh_cooldown_s must not be negative")
    return WebConfig(
        users=users,
        dev_user=dev.strip().lower() if dev is not None else None,
        refresh_cooldown_s=cooldown,
    )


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
        timezone=_parse_timezone(raw),
        ai=_parse_ai(raw),
        summary=_parse_summary(raw),
        web=_parse_web(raw),
    )
