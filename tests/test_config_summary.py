from pathlib import Path

import pytest

from nicu.config import ConfigError, SummaryConfig, load_config

EXAMPLE = Path(__file__).resolve().parent.parent / "config.example.toml"


def _cfg(tmp_path, ai_text: str):
    f = tmp_path / "c.toml"
    f.write_text(EXAMPLE.read_text() + "\n[ai]\n" + ai_text)
    return f


def test_defaults():
    cfg = load_config(EXAMPLE)
    assert cfg.summary == SummaryConfig("claude-sonnet-5-6", 1.0, 3)


def test_values_parsed_and_existing_ai_untouched(tmp_path):
    cfg = load_config(_cfg(tmp_path, 'summary_model = "m"\nsummary_max_usd_per_run = 0.5\n'
                                     "summary_recent_days = 5\nmax_workers = 2\n"))
    assert cfg.summary == SummaryConfig("m", 0.5, 5)
    assert cfg.ai.max_workers == 2 and cfg.ai.model == "claude-sonnet-5-6"


@pytest.mark.parametrize("line", [
    "summary_model = 3", 'summary_model = ""', 'summary_max_usd_per_run = "x"',
    "summary_max_usd_per_run = 0", "summary_max_usd_per_run = -1",
    "summary_max_usd_per_run = inf", "summary_max_usd_per_run = true",
    "summary_recent_days = 0", "summary_recent_days = 400", "summary_recent_days = 1.5",
    "summary_recent_days = true",
])
def test_bad_values_rejected_naming_key_only(tmp_path, line):
    with pytest.raises(ConfigError) as e:
        load_config(_cfg(tmp_path, line + "\n"))
    assert "summary_" in str(e.value)
