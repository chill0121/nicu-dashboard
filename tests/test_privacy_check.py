import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("privacy_check", ROOT / "scripts" / "privacy_check.py")
pc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pc)

EXAMPLE = ROOT / "config.example.toml"


def test_config_value_match_case_insensitive():
    vs = pc.find_violations({"a.md": "hello rosalind"}, {"Rosalind": "patients[0].label"})
    assert len(vs) == 1
    assert vs[0].kind == "config value patients[0].label"
    assert "rosalind" not in repr(vs[0]).lower()


def test_public_keys_ignored(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text(
        '[fhir]\nbase_url = "https://x.test/fhir/"\n'
        'redirect_uri = "http://localhost:1/cb"\nscopes = "openid fhirUser"\n'
    )
    assert pc.config_values([p]) == {}


def test_client_auth_and_patient_keys_are_public(tmp_path):
    # client_auth is an enum; patient keys must not be names (they appear in shared probe output).
    p = tmp_path / "config.toml"
    p.write_text(
        '[fhir]\nclient_auth = "private_key_jwt"\n'
        '[[patients]]\nkey = "sandbox_1"\nlabel = "Rosalind"\n'
    )
    assert set(pc.config_values([p])) == {"Rosalind"}


def test_tls_paths_are_public(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text(
        '[fhir]\ntls_cert = "~/Library/Application Support/x/tls/localhost.pem"\n'
        'tls_key = "~/Library/Application Support/x/tls/localhost-key.pem"\n'
    )
    assert pc.config_values([p]) == {}


def test_one_char_values_ignored_two_and_up_collected(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text('[[patients]]\nlabel = "A"\n')
    assert pc.config_values([p]) == {}
    p.write_text('[[patients]]\nlabel = "Al"\n')
    assert pc.config_values([p]) == {"Al": "patients[0].label"}


def test_short_values_match_whole_words_only():
    vals = {"Mia": "patients[0].label"}
    assert pc.find_violations({"a": "She has anemia."}, vals) == []
    assert pc.find_violations({"a": "Miami"}, vals) == []
    assert len(pc.find_violations({"a": "baby mia, 3 days"}, vals)) == 1
    assert len(pc.find_violations({"a": "(MIA)"}, vals)) == 1


def test_four_char_values_still_substring_match():
    vals = {"Rose": "patients[0].label"}
    assert len(pc.find_violations({"a": "primrose"}, vals)) == 1


def test_birth_date_collected_as_iso(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text("[[patients]]\nbirth_date = 2026-03-04\n")
    assert pc.config_values([p]) == {"2026-03-04": "patients[0].birth_date"}


def test_example_placeholder_values_ignored(tmp_path):
    same = tmp_path / "same.toml"
    same.write_text('[[patients]]\nlabel = "Twin A"\n')
    diff = tmp_path / "diff.toml"
    diff.write_text('[[patients]]\nlabel = "Rosalind"\n')
    assert pc.config_values([same], EXAMPLE) == {}
    assert pc.config_values([diff], EXAMPLE) == {"Rosalind": "patients[0].label"}


def test_email_flagged_except_allowlist():
    flagged = pc.find_violations({"f": "a@" + "gmail.com"}, {})
    assert [v.kind for v in flagged] == ["email address"]
    for ok in ("x@example.com", "123+me@users.noreply.github.com", "noreply@anthropic.com"):
        assert pc.find_violations({"f": ok}, {}) == []


def test_street_address_flagged():
    for text in ("1234 Oak " + "Street", "55 Elm " + "Ave"):
        assert [v.kind for v in pc.find_violations({"f": text}, {})] == ["street address"]
    assert pc.find_violations({"f": "see section 2 Street"}, {}) == []


def test_main_reports_without_leaking(monkeypatch, tmp_path, capsys):
    cfg = tmp_path / "config.toml"
    cfg.write_text('[[patients]]\nlabel = "Rosalind"\n')
    monkeypatch.setenv("NICU_CONFIG", str(cfg))
    monkeypatch.setattr(pc, "staged_files", lambda: {"notes.md": "Rosalind was here"})
    assert pc.main() == 1
    out = capsys.readouterr().out
    assert "notes.md" in out and "config value patients[0].label" in out
    assert "rosalind" not in out.lower()
    monkeypatch.setattr(pc, "staged_files", lambda: {"notes.md": "clean"})
    assert pc.main() == 0


def test_staged_files_git_argv(monkeypatch):
    calls = []

    class Result:
        def __init__(self, stdout):
            self.stdout = stdout

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return Result(b"a.txt\0" if argv[1] == "diff" else b"text")

    monkeypatch.setattr(pc.subprocess, "run", fake_run)
    assert pc.staged_files() == {"a.txt": "text"}
    assert calls[0] == [
        "git", "diff", "--cached", "--no-renames", "--name-only", "--diff-filter=ACM", "-z",
    ]
    assert calls[1] == ["git", "show", ":a.txt"]


def test_privacy_check_allows_timezone_and_ai_keys(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text(
        'timezone = "America/Los_Angeles"\n'
        '[ai]\nmodel = "claude-sonnet-5-5"\nmax_notes_per_run = 60\n'
        "max_usd_per_run = 2.0\nmax_workers = 4\n"
    )
    assert pc.config_values([p]) == {}
