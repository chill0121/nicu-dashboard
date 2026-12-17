from pathlib import Path

import pytest

from nicu.config import ConfigError, UserConfig, WebConfig, load_config

EXAMPLE = Path(__file__).resolve().parent.parent / "config.example.toml"


def _with_web(tmp_path, web_text: str):
    f = tmp_path / "c.toml"
    f.write_text(EXAMPLE.read_text() + "\n" + web_text)
    return f


def test_absent_web_section_is_empty():
    cfg = load_config(EXAMPLE)
    assert cfg.web == WebConfig(users={}, dev_user=None, refresh_cooldown_s=300)


def test_web_users_parsed_and_lowercased(tmp_path):
    f = _with_web(
        tmp_path,
        '[web]\ndev_user = "A@EXAMPLE.COM"\nrefresh_cooldown_s = 60\n'
        '[web.users]\n"A@EXAMPLE.COM" = { name = "Parent 1", role = "parent" }\n'
        '"b@example.com" = { name = "Family 1", role = "family" }\n',
    )
    web = load_config(f).web
    assert web.users == {
        "a@example.com": UserConfig(name="Parent 1", role="parent"),
        "b@example.com": UserConfig(name="Family 1", role="family"),
    }
    assert web.dev_user == "a@example.com"
    assert web.refresh_cooldown_s == 60


@pytest.mark.parametrize(
    "user",
    [
        '{ name = 5, role = "parent" }',
        '{ name = "", role = "parent" }',
        '{ role = "parent" }',
        '{ name = "P", role = "admin" }',
        '{ name = "P" }',
    ],
)
def test_bad_user_rejected(tmp_path, user):
    f = _with_web(tmp_path, f'[web.users]\n"a@example.com" = {user}\n')
    with pytest.raises(ConfigError) as e:
        load_config(f)
    assert "a@example.com" not in str(e.value)  # errors name keys, never values


def test_bad_cooldown_rejected(tmp_path):
    f = _with_web(tmp_path, '[web]\nrefresh_cooldown_s = "x"\n')
    with pytest.raises(ConfigError):
        load_config(f)
