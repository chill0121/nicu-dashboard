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


def test_four_char_non_alphabetic_values_still_substring_match():
    # Ids, domains and the like (anything that is not purely letters) match as substrings.
    vals = {"ab12cd": "x.id", "team.test": "x.host"}
    assert len(pc.find_violations({"a": "xxab12cdxx"}, {"ab12cd": "x.id"})) == 1
    assert len(pc.find_violations({"a": "https://sub.team.test/path"}, {"team.test": "x.host"})) == 1
    assert len(vals) == 2


def test_alphabetic_values_match_whole_words_only():
    vals = {"Quill": "patients[0].label", "Brook": "patients[1].label"}
    for clean in ("Quilliam", "equilla", "Brooklyn", "brookside", "rebrooked", "a Brookfield road"):
        assert pc.find_violations({"a": clean}, vals) == [], clean
    for hit in ("Quill,", "quill.", "QUILL", "Quill's chart", "(brook)", "baby Brook", "Quill\nBrook"):
        assert pc.find_violations({"a": hit}, vals), hit


def test_alphabetic_multi_word_and_hyphenated_values_are_names_too():
    vals = {"Zed Person": "web.users[0].name", "Anne-Marie": "patients[0].label"}
    assert pc.find_violations({"a": "Zed Personable"}, vals) == []
    assert pc.find_violations({"a": "Anne-Marietta"}, vals) == []
    assert pc.find_violations({"a": "ask zed person today"}, vals)
    assert pc.find_violations({"a": "Anne-Marie's"}, vals)


def test_mixed_values_keep_substring_matching():
    vals = {
        "dashboard.team.test": "web.host",
        "pat1@example.com": "web.users[0].email",
        "Imaginary Place 7": "context.home",
        "2026-03-04": "patients[0].birth_date",
        "40.1234": "context.hospital_lat",
        "ab12cd34": "tunnel.id",
    }
    for text in ("https://dashboard.team.test/x", "mailto:pat1@example.com.", "at imaginary place 7,",
                 "born 2026-03-04.", "lat=40.12345", "id xab12cd34x"):
        assert pc.find_violations({"a": text}, vals), text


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
    monkeypatch.setattr(pc, "staged_names", lambda: ["notes.md"])
    monkeypatch.setattr(pc, "staged_files", lambda: {"notes.md": "Rosalind was here"})
    assert pc.main() == 1
    out = capsys.readouterr().out
    assert "notes.md" in out and "config value patients[0].label" in out
    assert "rosalind" not in out.lower()
    monkeypatch.setattr(pc, "staged_files", lambda: {"notes.md": "clean"})
    assert pc.main() == 0
    monkeypatch.setattr(pc, "staged_names", lambda: ["photos/a.jpg"])
    assert pc.main() == 1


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


def test_tree_scan_includes_the_root_example_files():
    files = pc.tree_files()
    assert str(EXAMPLE) in files
    assert pc.find_violations(files, {}) == []


def test_tree_scan_reaches_root_example_files_of_any_name(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "other.example.toml").write_text("email = 'a@" + "real-looking.org'\n")
    files = pc.tree_files(tmp_path)
    assert [Path(k).name for k in files] == ["other.example.toml"]
    assert pc.find_violations(files, {})  # the gate would flag it


def test_example_config_coordinates_are_plainly_invented():
    text = EXAMPLE.read_text()
    assert "hospital_lat = 12.34" in text and "hospital_lon = -56.78" in text


def test_coordinates_in_the_config_are_collected_and_caught(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text("[context]\nhospital_lat = 40.1234\nhospital_lon = -75.4321\n")
    vals = pc.config_values([p])
    assert {"40.1234", "-75.4321", "40.123", "-75.432"} <= set(vals)
    assert len(pc.find_violations({"a.md": "the hospital is at 40.1234, -75.4321"}, vals)) >= 2
    assert pc.find_violations({"a.md": "rounded to 40.123 here"}, vals)


def test_two_decimal_coordinate_by_key_name_and_long_float_by_shape(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text("[context]\nhospital_lat = 40.12\n[x]\nratio = 0.12345\nmax_usd = 2.0\nn = 7\n")
    vals = pc.config_values([p])
    assert "40.12" in vals and "0.12345" in vals
    assert "2.0" not in vals and "7" not in vals


def test_example_placeholder_coordinates_are_not_sensitive(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text("[context]\nhospital_lat = 12.34\nhospital_lon = -56.78\n")
    ex = tmp_path / "ex.toml"
    ex.write_text("[context]\nhospital_lat = 12.34\nhospital_lon = -56.78\n")
    assert pc.config_values([p], ex) == {}


def test_web_users_labels_hide_emails_and_roles_are_not_secrets(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '[web.users."zz.person@example.com"]\nname = "Zed Person"\nrole = "parent"\n'
        '[web.users."yy.person@example.com"]\nname = "Yan Person"\nrole = "family"\n'
    )
    values = pc.config_values([cfg])
    labels = " ".join(values.values())
    assert "example.com" not in labels and "zz.person" not in labels  # no email in any label
    assert "parent" not in values and "family" not in values  # role words are public
    assert "zz.person@example.com" in values  # but the emails and names are sensitive
    assert "Zed Person" in values
    files = {"docs/x.md": "A parent and a family member can sign in."}
    assert pc.find_violations(files, values) == []
    leak = {"docs/x.md": "contact zz.person@example.com"}
    found = pc.find_violations(leak, values)
    assert found and all("example.com" not in v.kind for v in found)


def test_sex_is_an_ordinary_word_but_the_rest_of_the_patient_stays_private(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text('[[patients]]\nkey = "twin_a"\nlabel = "Zebulon"\nbirth_date = 2031-02-03\nsex = "male"\n')
    assert set(pc.config_values([cfg])) == {"Zebulon", "2031-02-03"}


def test_photos_never_get_committed():
    bad = ["photos/2031-03-14 a.jpg", "photos/notes.txt", "docs/a.HEIC", "src/x.jpeg"]
    assert [v.path for v in pc.photo_violations([*bad, "src/nicu/photos.py", "tests/test_photos.py"])] == bad
