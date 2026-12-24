"""Pre-commit guard: block staged content that leaks private config values.

Stdlib only; must not import the nicu package. Violations report path and
kind, never the matched text.
"""

import os
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "config.example.toml"
DEFAULT_CONFIG = Path.home() / "Library/Application Support/nicu-dashboard/config.toml"
# Non-sensitive config keys. `client_auth` is an enum; patient `key`s must not be names
# (README) because they appear in probe output that is shared.
PUBLIC_KEYS = {"base_url", "redirect_uri", "scopes", "keychain_service", "data_dir", "photos_dir", "client_auth", "key", "tls_cert", "tls_key",
               "timezone", "ai", "model", "max_notes_per_run", "max_usd_per_run", "max_workers",
               "role",  # an enum ("parent"/"family"): a common word, not a secret
               "sex"}  # an enum ("male"/"female"): the growth standard code needs both words
EMAIL_ALLOW = {"example.com", "example.org", "users.noreply.github.com", "anthropic.com"}
EMAIL_RE = re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)")
ADDRESS_RE = re.compile(
    r"\b\d{1,5}\s+[A-Z][a-z]+\s+(?:Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|"
    r"Drive|Dr|Lane|Ln|Way|Court|Ct)\b"
)


@dataclass(frozen=True)
class Violation:
    path: str
    kind: str


def _walk(node, label=""):
    """Yield (key label, leaf value) for every scalar in a parsed TOML tree."""
    if isinstance(node, dict):
        if label == "web.users":
            # Keys are real emails: label by position (output never carries them) and treat
            # each email itself as a sensitive value.
            for i, (email, v) in enumerate(node.items()):
                yield f"web.users[{i}].email", email
                yield from _walk(v, f"web.users[{i}]")
            return
        for k, v in node.items():
            if k in PUBLIC_KEYS:
                continue
            yield from _walk(v, f"{label}.{k}" if label else k)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _walk(v, f"{label}[{i}]")
    else:
        yield label, node


def _load(path: Path) -> dict:
    with path.open("rb") as f:
        return tomllib.load(f)


COORD_LABEL_RE = re.compile(r"(?:^|[._])(?:lat|lon|lng|latitude|longitude)$", re.IGNORECASE)


def _float_forms(label: str, v: float) -> list[str]:
    """Text forms of a sensitive float: coordinates (by key name) and any float with 3 or more
    decimals. The truncated 3-decimal form also catches rounded copies."""
    text = repr(v)
    decimals = len(text.split(".")[1]) if "." in text and "e" not in text.lower() else 0
    if not (COORD_LABEL_RE.search(label) or decimals >= 3):
        return []
    forms = [text]
    if decimals > 3:
        forms.append(text[: text.index(".") + 4])
    return forms


def config_values(paths: list[Path], example: Path | None = None) -> dict[str, str]:
    """Map sensitive config values to key labels, skipping public placeholders."""
    placeholders = {}
    if example is not None and example.is_file():
        placeholders = dict(_walk(_load(example)))
    values: dict[str, str] = {}
    for path in paths:
        for label, v in _walk(_load(path)):
            if placeholders.get(label) == v:
                continue
            if isinstance(v, date):
                text = v.isoformat()
            elif isinstance(v, str) and len(v) >= 2:
                text = v
            elif isinstance(v, float):  # bool is not a float; coordinates are floats
                for text in _float_forms(label, v):
                    values[text] = label
                continue
            else:
                continue
            values[text] = label
    return values


# Purely alphabetic values (a name: letters, with single spaces, hyphens or apostrophes between
# words) are matched as whole words, so "Rosa" does not flag "prosaic". Everything else (emails,
# domains, addresses, ids, dates, coordinates) keeps substring matching.
NAME_RE = re.compile(r"[^\W\d_]+(?:[ '\u2019-][^\W\d_]+)*")


def _matches(value: str, lowered_text: str) -> bool:
    """Names and values under 4 chars match whole words; other values match as substrings."""
    if len(value) < 4 or NAME_RE.fullmatch(value):
        return re.search(rf"(?<![^\W_]){re.escape(value.lower())}(?![^\W_])", lowered_text) is not None
    return value.lower() in lowered_text


def find_violations(files: dict[str, str], values: dict[str, str]) -> list[Violation]:
    found = []
    for path, text in files.items():
        lowered = text.lower()
        for value, label in values.items():
            if _matches(value, lowered):
                found.append(Violation(path, f"config value {label}"))
        if any(m.group(1).lower() not in EMAIL_ALLOW for m in EMAIL_RE.finditer(text)):
            found.append(Violation(path, "email address"))
        if ADDRESS_RE.search(text):
            found.append(Violation(path, "street address"))
    return found


TREE_DIRS = ("src", "tests", "docs", "scripts")
TREE_SUFFIXES = {".py", ".md", ".html", ".css", ".js", ".toml", ".yml"}


def tree_files(root: Path = ROOT) -> dict[str, str]:
    """{path: text} for the whole-tree scan: the source folders plus the repo-root example
    files (`config.example.toml` and any other root `*.example.*`)."""
    files = {}
    for d in TREE_DIRS:
        for f in (root / d).rglob("*"):
            if f.is_file() and f.suffix in TREE_SUFFIXES:
                files[str(f)] = f.read_text(errors="ignore")
    for f in root.glob("*.example.*"):
        if f.is_file():
            files[str(f)] = f.read_text(errors="ignore")
    return files


PHOTO_SUFFIXES = {".jpg", ".jpeg", ".heic", ".heif"}


def photo_violations(names: list[str]) -> list[Violation]:
    """Anything in photos/, and any photo elsewhere: this repository is public."""
    return [Violation(n, "photo") for n in names
            if n.startswith("photos/") or Path(n).suffix.lower() in PHOTO_SUFFIXES]


def staged_names() -> list[str]:
    out = subprocess.run(
        ["git", "diff", "--cached", "--no-renames", "--name-only", "--diff-filter=ACM", "-z"],
        capture_output=True, check=True,
    ).stdout
    return list(filter(None, out.decode().split("\0")))


def staged_files() -> dict[str, str]:
    """Return {path: text} for staged added/copied/modified UTF-8 files."""
    files = {}
    for name in staged_names():
        blob = subprocess.run(["git", "show", f":{name}"], capture_output=True, check=True).stdout
        try:
            files[name] = blob.decode("utf-8")
        except UnicodeDecodeError:
            continue
    return files


def _config_paths() -> list[Path]:
    candidates = []
    if os.environ.get("NICU_CONFIG"):
        candidates.append(Path(os.environ["NICU_CONFIG"]).expanduser())
    candidates += sorted(p for p in ROOT.glob("config*.toml") if p != EXAMPLE)
    candidates.append(DEFAULT_CONFIG)
    seen, paths = set(), []
    for p in candidates:
        if p.is_file() and p.resolve() not in seen:
            seen.add(p.resolve())
            paths.append(p)
    return paths


def main() -> int:
    paths = _config_paths()
    if paths:
        values = config_values(paths, EXAMPLE)
    else:
        values = {}
        print("privacy_check: no private config found; running pattern checks only")
    violations = photo_violations(staged_names()) + find_violations(staged_files(), values)
    for v in violations:
        print(f"privacy_check: {v.path}: {v.kind}")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
