import re
from pathlib import Path

import pytest

from nicu.config import (
    AccessConfig,
    ConfigError,
    ContextConfig,
    ServiceConfig,
    load_config,
)

EXAMPLE = Path(__file__).resolve().parent.parent / "config.example.toml"

CONTEXT = (
    '[context]\nhome_address = "home-placeholder"\nhospital_address = "hospital-placeholder"\n'
    "hospital_lat = 12.34\nhospital_lon = -56.78\n"
)


def _load(tmp_path, text: str):
    f = tmp_path / "c.toml"
    f.write_text(EXAMPLE.read_text() + "\n" + text)
    return load_config(f)


def _ctx(**over):
    vals = {
        "home_address": '"home-placeholder"',
        "hospital_address": '"hospital-placeholder"',
        "hospital_lat": "12.34",
        "hospital_lon": "-56.78",
    }
    vals.update({k: str(v) for k, v in over.items()})
    return "[context]\n" + "".join(f"{k} = {v}\n" for k, v in vals.items())


def test_absent_sections_give_none_and_defaults():
    cfg = load_config(EXAMPLE)
    assert cfg.web.public_host is None
    assert cfg.web.access is None
    assert cfg.context is None
    assert cfg.service == ServiceConfig(label_prefix="nicu-dashboard", hourly_summary_until="22:30")


def test_web_public_host_and_access_parsed(tmp_path):
    cfg = _load(
        tmp_path,
        '[web]\npublic_host = "dashboard.example.com"\n'
        '[web.access]\nteam_domain = "team.example.cloudflareaccess.com"\naudience = "abc123"\n',
    )
    assert cfg.web.public_host == "dashboard.example.com"
    assert cfg.web.access == AccessConfig(
        team_domain="team.example.cloudflareaccess.com", audience="abc123"
    )


@pytest.mark.parametrize(
    "domain",
    [
        "https://team.example.cloudflareaccess.com",
        "team.example.cloudflareaccess.com/cdn-cgi",
        "team.example.com",
        "",
        ".cloudflareaccess.com",
    ],
)
def test_access_team_domain_must_be_bare_cloudflare_host(tmp_path, domain):
    with pytest.raises(ConfigError) as e:
        _load(tmp_path, f'[web.access]\nteam_domain = "{domain}"\naudience = "abc"\n')
    assert "web.access.team_domain" in str(e.value)
    assert "https" not in str(e.value) and "cdn-cgi" not in str(e.value)


def test_access_empty_audience_rejected(tmp_path):
    with pytest.raises(ConfigError) as e:
        _load(
            tmp_path,
            '[web.access]\nteam_domain = "team.example.cloudflareaccess.com"\naudience = " "\n',
        )
    assert "web.access.audience" in str(e.value)


def test_access_missing_audience_rejected(tmp_path):
    with pytest.raises(ConfigError) as e:
        _load(tmp_path, '[web.access]\nteam_domain = "team.example.cloudflareaccess.com"\n')
    assert "web.access.audience" in str(e.value)


def test_public_host_must_be_str_and_nonempty(tmp_path):
    with pytest.raises(ConfigError):
        _load(tmp_path, "[web]\npublic_host = 5\n")
    with pytest.raises(ConfigError):
        _load(tmp_path, '[web]\npublic_host = ""\n')


def test_context_parsed_with_default_cache(tmp_path):
    ctx = _load(tmp_path, CONTEXT).context
    assert ctx == ContextConfig("home-placeholder", "hospital-placeholder", 12.34, -56.78)
    assert ctx.cache_minutes == 15


def test_context_integer_coordinates_accepted(tmp_path):
    ctx = _load(tmp_path, _ctx(hospital_lat=40, hospital_lon=-120)).context
    assert ctx.hospital_lat == 40.0 and isinstance(ctx.hospital_lat, float)


def test_context_repr_hides_addresses(tmp_path):
    ctx = _load(tmp_path, CONTEXT).context
    text = repr(ctx)
    assert "home-placeholder" not in text and "hospital-placeholder" not in text


@pytest.mark.parametrize("key", ["home_address", "hospital_address", "hospital_lat", "hospital_lon"])
def test_context_required_keys(tmp_path, key):
    text = "".join(line + "\n" for line in CONTEXT.splitlines() if not line.startswith(key))
    with pytest.raises(ConfigError) as e:
        _load(tmp_path, text)
    assert f"context.{key}" in str(e.value)


@pytest.mark.parametrize("key", ["home_address", "hospital_address"])
def test_context_empty_address_rejected(tmp_path, key):
    with pytest.raises(ConfigError) as e:
        _load(tmp_path, _ctx(**{key: '"  "'}))
    assert f"context.{key}" in str(e.value)


@pytest.mark.parametrize(
    ("key", "val"),
    [
        ("hospital_lat", 90.5),
        ("hospital_lat", -91),
        ("hospital_lon", 180.5),
        ("hospital_lon", -181),
        ("hospital_lat", "nan"),
        ("hospital_lat", "true"),
        ("hospital_lon", '"x"'),
    ],
)
def test_context_coordinate_ranges(tmp_path, key, val):
    with pytest.raises(ConfigError) as e:
        _load(tmp_path, _ctx(**{key: val}))
    assert f"context.{key}" in str(e.value)


def test_context_coordinate_bounds_inclusive(tmp_path):
    ctx = _load(tmp_path, _ctx(hospital_lat=-90, hospital_lon=180)).context
    assert (ctx.hospital_lat, ctx.hospital_lon) == (-90.0, 180.0)


@pytest.mark.parametrize("val", [0, 241, -5, "true", '"15"'])
def test_context_cache_minutes_range(tmp_path, val):
    with pytest.raises(ConfigError) as e:
        _load(tmp_path, _ctx(cache_minutes=val))
    assert "context.cache_minutes" in str(e.value)


@pytest.mark.parametrize("val", [1, 240])
def test_context_cache_minutes_bounds_ok(tmp_path, val):
    assert _load(tmp_path, _ctx(cache_minutes=val)).context.cache_minutes == val


def test_context_section_must_be_table(tmp_path):
    f = tmp_path / "c.toml"
    text = EXAMPLE.read_text()
    # a top-level scalar named context must precede any table
    f.write_text('context = "x"\n' + text)
    with pytest.raises(ConfigError):
        load_config(f)


def test_service_parsed(tmp_path):
    svc = _load(tmp_path, '[service]\nlabel_prefix = "my-dash"\nhourly_summary_until = "21:05"\n').service
    assert svc == ServiceConfig("my-dash", "21:05")


@pytest.mark.parametrize("val", ["", "  ", "has space", "Bad/Slash"])
def test_service_label_prefix_validated(tmp_path, val):
    with pytest.raises(ConfigError) as e:
        _load(tmp_path, f'[service]\nlabel_prefix = "{val}"\n')
    assert "service.label_prefix" in str(e.value)


@pytest.mark.parametrize("val", ["", "9pm", "24:00", "22:60", "7:30", "22:30:00"])
def test_service_hourly_summary_until_validated(tmp_path, val):
    with pytest.raises(ConfigError) as e:
        _load(tmp_path, f'[service]\nhourly_summary_until = "{val}"\n')
    assert "service.hourly_summary_until" in str(e.value)


def test_unknown_keys_ignored(tmp_path):
    cfg = _load(
        tmp_path,
        '[web]\nbogus = 1\n[web.access]\nteam_domain = "team.example.cloudflareaccess.com"\n'
        'audience = "a"\nextra = 1\n'
        + _ctx()
        + "bogus = 1\n[service]\nbogus = 1\n",
    )
    assert cfg.context is not None and cfg.web.access is not None


def test_example_parses_with_new_keys_uncommented(tmp_path):
    text = EXAMPLE.read_text()
    start = text.index("# --- Optional sections")
    head, tail = text[:start], text[start:]
    tail = re.sub(r"^# ?(?=\S)", "", tail, flags=re.MULTILINE)
    # drop prose lines (those not TOML): keep only table headers and key = value lines
    kept = [
        ln
        for ln in tail.splitlines()
        if re.match(r'^(\[[\w.]+\]|("[^"]+"|\w+) = .+)$', ln) or not ln.strip()
    ]
    f = tmp_path / "c.toml"
    f.write_text(head + "\n".join(kept) + "\n")
    cfg = load_config(f)
    assert cfg.web.public_host and cfg.web.access and cfg.context and cfg.service
    assert cfg.summary.recent_days >= 1
