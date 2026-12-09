# Plan 1: Foundation and Data Access (through the go/no-go check) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
>
> **Git rule:** implementers and reviewers never run git commands that change anything (add, commit, stash, reset, checkout of files, etc.). At each **Commit checkpoint**, stop and hand the parent a copy-pasteable command block (fish-compatible, explicit paths). Read-only git (status, diff, log) is fine.
>
> **Real-data rule:** no agent ever runs `nicu` against the real (production) config, or reads its database, logs, probe output or shape dump. Sandbox config and synthetic data only.

**Goal:** Build the project skeleton, privacy guard rails, design principles, and a working Epic FHIR pipeline (OAuth login → full pull → raw storage with change detection), plus the `probe` and `shape-dump` tools. Then run them on Epic's sandbox and, run by the parent, on the real account, to make the go/no-go call.

**Architecture:** A Python package `nicu` (src layout) with a CLI (`nicu auth|sync|probe|shape-dump|wipe`). Config comes from a git-ignored TOML file. OAuth tokens go in the macOS Keychain via `keyring`. Data goes to a SQLite database in the configured data dir. Each FHIR resource is stored raw, keyed by type, id and content hash, which gives version history for free.

**Tech Stack:** Python 3.13 (project `.venv` built from `~/dev/.venv/bin/python`), httpx, keyring, sqlite3 (stdlib), tomllib (stdlib). Dev: pytest, respx, ruff.

**Spec:** `docs/superpowers/specs/2026-12-07-nicu-dashboard-design.md`. This plan covers spec milestones 1–3 (§7), and implements §6.2, §6.3 (raw layer + sync runs only), §6.11 (principles + reviewer agent definition) and §6.13.

## Global Constraints

- Public repo: no family names, emails, addresses, birth dates or domain in any committed file. Placeholders like "Twin A" and "Parent 1" are fine. Twins, NICU and Sutter Health may be named.
- Secrets (OAuth tokens) live only in the macOS Keychain. They are never printed, logged or written to disk.
- Logs and stored error fields contain counts, ids, resource types, HTTP status codes and exception class names only. Never record content or values.
- Database location: `<data_dir>/nicu.db`. The default `data_dir` is `~/Library/Application Support/nicu-dashboard/`.
- Config path resolution: explicit `--config` argument, then env `NICU_CONFIG`, then `~/Library/Application Support/nicu-dashboard/config.toml`.
- All `config*.toml` files except `config.example.toml` are git-ignored.
- Sutter FHIR base (example value only): `https://apiservices.sutterhealth.org/ifs/api/FHIR/R4/`. Epic sandbox base: `https://fhir.epic.com/interconnect-fhir-oauth/api/FHIR/R4/`.
- OAuth: SMART standalone launch, public client, PKCE S256, `aud` = FHIR base URL. Default scopes: `openid fhirUser launch/patient offline_access patient/*.read`.
- Every sync pulls everything for each patient (no date filters). Patients are newborns, so this equals "since birth".
- Every run is run from the repo root with `.venv/bin/...`.

## Review Focus

1. **Access token expiring in the middle of a long pull.** Expect: the client refreshes once and retries, and the sync continues. → Task 5 test `test_401_triggers_single_refresh_and_retry`.
2. **Sutter rejecting a query for a resource type it doesn't support** (403/400 with an OperationOutcome). Expect: the type is recorded as unavailable and the other types still pull. → Task 5 test `test_unsupported_query_is_recorded_not_fatal`.
3. **A long result list split across Bundle pages,** including a bad `next` link that repeats. Expect: every page is fetched once, and a loop stops at the page guard. → Task 5 tests `test_search_follows_next_links`, `test_search_stops_on_repeated_next`.
4. **An amended note,** or a change to `meta.lastUpdated` only. Expect: an amendment is CHANGED and both versions are kept; a change to meta only is UNCHANGED. → Task 4 tests `test_amended_resource_is_changed_and_both_versions_kept`, `test_meta_only_change_is_unchanged`.
5. **Free text in unexpected places** in the shape dump: `text.div`, `extension[].valueString`, `Identifier.value`, `Binary.data`, `display`, `note[].text`. Expect: none of these values appear in the output. → Task 7 test `test_shape_dump_never_leaks_values`.

---

## File structure

```
nicu-dashboard/
  pyproject.toml                 # package + deps + `nicu` entry point
  .gitignore
  config.example.toml            # placeholders only
  README.md                      # setup + safety rules
  scripts/privacy_check.py       # pre-commit guard (stdlib only)
  scripts/install-hooks.sh       # writes .git/hooks/pre-commit
  docs/design/principles.md      # blended design principles + CSS token names
  .claude/agents/design-reviewer.md
  src/nicu/__init__.py
  src/nicu/config.py             # Config dataclasses + load_config
  src/nicu/secrets.py            # TokenSet + TokenStore (keyring)
  src/nicu/store/db.py           # connect + schema
  src/nicu/store/raw.py          # content_hash, upsert_raw, Change
  src/nicu/store/runs.py         # sync run recording
  src/nicu/fhir/oauth.py         # discovery, PKCE, authorize URL, exchange, refresh, local login
  src/nicu/fhir/client.py        # TokenManager, FhirClient (paging, 401 retry, unavailable)
  src/nicu/fhir/pull.py          # QUERIES + pull_patient
  src/nicu/sync.py               # run_sync
  src/nicu/tools/probe.py        # counts-only report
  src/nicu/tools/shape.py        # redacted structure dump
  src/nicu/cli.py                # argparse CLI
  tests/...                      # mirrors src; fixtures are synthetic only
```

---

## Phase A: Foundation

### Task 1: Skeleton, config, git hygiene

**Files:**
- Create: `pyproject.toml`, `.gitignore`, `config.example.toml`, `README.md`, `src/nicu/__init__.py`, `src/nicu/config.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces:
  - `PatientConfig(key: str, label: str, birth_date: date, ga_weeks: int, ga_days: int)` (frozen dataclass)
  - `FhirConfig(base_url: str, client_id: str, redirect_uri: str, scopes: str)`
  - `Config(fhir: FhirConfig, patients: tuple[PatientConfig, ...], data_dir: Path, keychain_service: str)`
  - `load_config(path: Path | None = None) -> Config`, which raises `ConfigError` with a message naming the missing key, never its value
  - `DEFAULT_DATA_DIR = Path.home() / "Library/Application Support/nicu-dashboard"`

- [ ] **Step 1: Create the venv and package metadata.**
  - `pyproject.toml`: name `nicu-dashboard`, `requires-python = ">=3.13"`, deps `httpx`, `keyring`; optional `dev` = `pytest`, `respx`, `ruff`; script `nicu = "nicu.cli:main"`; src layout.
  - Run: `~/dev/.venv/bin/python -m venv .venv && .venv/bin/pip install -e '.[dev]'`
  - Expected: install succeeds.
- [ ] **Step 2: Write `.gitignore`.** It must include: `.venv/`, `__pycache__/`, `*.db`, `*.db-wal`, `*.db-shm`, `config*.toml`, `!config.example.toml`, `.env*`, `.superpowers/`, `out/`, `*.log`, `.DS_Store`, `.pytest_cache/`, `.ruff_cache/`.
- [ ] **Step 3: Write `config.example.toml`**
  - `[fhir]`: `base_url` = the Sutter base, `client_id = "YOUR-CLIENT-ID"`, `redirect_uri = "http://localhost:8765/callback"`, `scopes` = the default
  - top-level: `data_dir` (commented out to show the default), `keychain_service = "nicu-dashboard"`
  - two `[[patients]]`: keys `twin_a` and `twin_b`, labels "Twin A" and "Twin B", `birth_date = 2026-01-01`, `ga_weeks = 32`, `ga_days = 0`
- [ ] **Step 4: Write failing tests** in `tests/test_config.py`:
  - `test_loads_example_config`: `load_config(Path("config.example.toml"))` returns 2 patients with keys `("twin_a","twin_b")`, `birth_date == date(2026,1,1)`, and `data_dir == DEFAULT_DATA_DIR`.
  - `test_env_var_path_used`: with `monkeypatch.setenv("NICU_CONFIG", str(tmp_file))`, `load_config()` reads that file.
  - `test_missing_key_message_names_key_not_value`: a config with `client_id` removed raises `ConfigError` whose message contains `"fhir.client_id"`.
  - `test_duplicate_patient_keys_rejected`: raises `ConfigError`.
- [ ] **Step 5:** Run `.venv/bin/pytest tests/test_config.py -v`. Expected: FAIL (module missing).
- [ ] **Step 6:** Implement `src/nicu/config.py` using `tomllib`. Expand `~` in `data_dir`.
- [ ] **Step 7:** Run `.venv/bin/pytest tests/test_config.py -v`. Expected: PASS.
- [ ] **Step 8:** Write `README.md`: what it is (one paragraph), setup (venv, config copy to the default path, `scripts/install-hooks.sh`), the safety rules from Global Constraints, and the sandbox vs real configs (`NICU_CONFIG=config.sandbox.toml` with its own `data_dir` and `keychain_service = "nicu-dashboard-sandbox"`).

### Task 2: Pre-commit privacy guard

**Files:**
- Create: `scripts/privacy_check.py`, `scripts/install-hooks.sh`
- Test: `tests/test_privacy_check.py` (imports the script via `importlib` from its path)

**Interfaces:**
- Produces (in `scripts/privacy_check.py`, stdlib only):
  - `config_values(paths: list[Path]) -> dict[str, str]`: maps each sensitive value to its key label, e.g. `"patients[0].label"`. Strings ≥ 4 chars and dates (as ISO strings). Keys in `PUBLIC_KEYS = {"base_url", "redirect_uri", "scopes", "keychain_service", "data_dir"}` are skipped.
  - `find_violations(files: dict[str, str], values: dict[str, str]) -> list[Violation]`
  - `Violation(path: str, kind: str)`, where `kind` is like `"config value patients[0].label"`, `"email address"` or `"street address"`. The matched text itself is never included.
  - `main() -> int`: scans config files from `NICU_CONFIG`, every `config*.toml` in the repo root except the example, and the default path. Reads staged files with `git diff --cached --name-only --diff-filter=ACM -z` and `git show :<path>`, and skips files that don't decode as UTF-8. Prints violations (path + kind), and returns 1 if there are any, else 0. If no config is found, it prints a one-line warning and still runs the pattern checks.

- [ ] **Step 1: Write failing tests:**
  - `test_config_value_match_case_insensitive`: values `{"Rosalind": "patients[0].label"}`, file text `"hello rosalind"` → 1 violation with kind `"config value patients[0].label"`, and `"rosalind"` appears nowhere in `repr(violation)`.
  - `test_public_keys_ignored`: a config with only `base_url`/`redirect_uri`/`scopes` → `config_values` returns `{}`.
  - `test_short_values_ignored`: `"Al"` is not collected.
  - `test_birth_date_collected_as_iso`: a TOML date `2026-03-04` is collected as `"2026-03-04"`.
  - `test_email_flagged_except_allowlist`: a gmail.com address is flagged; addresses at the allowlisted domains (example.com, users.noreply.github.com, anthropic.com) are not. The test builds its sample addresses by string concatenation so the guard doesn't flag the test file itself.
  - `test_street_address_flagged`: "number + capitalized street name + Street/Ave" samples are flagged; `"see section 2 Street"` is not (the pattern needs number + capitalized word + street suffix). Samples are built by concatenation, as above.
- [ ] **Step 2:** Run `.venv/bin/pytest tests/test_privacy_check.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement. Address regex: `\b\d{1,5}\s+[A-Z][a-z]+\s+(Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Drive|Dr|Lane|Ln|Way|Court|Ct)\b`. Email allowlist domains: `example.com`, `example.org`, `users.noreply.github.com`, `anthropic.com`.
- [ ] **Step 4:** Run `.venv/bin/pytest tests/test_privacy_check.py -v`. Expected: PASS.
- [ ] **Step 5:** Write `scripts/install-hooks.sh`. It writes `.git/hooks/pre-commit` containing `#!/bin/sh` and `exec .venv/bin/python scripts/privacy_check.py`, then runs `chmod +x`. It exits with a message if `.git` is missing. The parent runs it; agents don't.

### Task 3: Design principles and the design-reviewer agent

**Files:**
- Create: `docs/design/principles.md`, `.claude/agents/design-reviewer.md`

- [ ] **Step 1: Write `docs/design/principles.md`.** It blends the sources named in spec §6.11. Required content, as numbered, checkable rules:
  - **Calm clinical:** red/alert color only for follow-ups and lab-flagged values; normal values are never colored; no blinking or motion; empty follow-up state reads "Nothing flagged. The care team is the authority."
  - **Glanceability:** each twin card answers "how are they doing" in 5 seconds; the key number is the largest text on the card; units always shown; tabular numerals for numbers.
  - **Provenance:** every value extracted from a note shows a "from note" tag and links to its source; every timestamp shows both relative and absolute time ("2 h ago · 5:30 AM").
  - **Data display (Tufte):** sparklines without axes on cards; full charts start the y-axis where honest for the measure (weight is not forced to zero, but the axis is labeled); no 3D, no gradients, no chart borders.
  - **Accessibility (WCAG 2.2 AA):** text contrast ≥ 4.5:1 (≥ 3:1 for large text and UI); body text ≥ 16 px; touch targets ≥ 44×44 pt; color is never the only signal (flags carry an icon or word).
  - **Platform (Apple HIG):** iPhone-first; single column under 640 px; safe-area padding; respects the system light/dark setting.
  - **Usability (Nielsen):** sync status is always visible; errors say what happened and what to do ("Sign in to MyChart again"); no destructive action without confirmation.
  - **CSS token names** (values are chosen when the pages are built):
    - color: `--color-bg`, `--color-surface`, `--color-text`, `--color-muted`, `--color-border`, `--color-accent`, `--color-alert`, `--color-alert-bg`
    - type: `--font-size-xs`, `--font-size-sm`, `--font-size-md`, `--font-size-lg`, `--font-size-xl`
    - spacing: `--space-1` … `--space-6`
    - radius: `--radius-sm`, `--radius-md`, `--radius-lg`
- [ ] **Step 2: Write `.claude/agents/design-reviewer.md`**
  - frontmatter: `name: design-reviewer`; `description`: reviews rendered dashboard screenshots against docs/design/principles.md; `tools: Read, Glob, Grep`
  - body: read the principles; read each screenshot path given (phone 390 px and laptop 1280 px widths); return findings ranked by severity (blocker / should-fix / nit), each citing the rule number and the screen; never request or read real patient data (synthetic or sandbox screenshots only); never run git.
- [ ] **Step 3:** Verify:
  - `grep -cE '^[0-9]+\.' docs/design/principles.md` shows ≥ 15 numbered rules
  - `head -6 .claude/agents/design-reviewer.md` shows a closed `---` frontmatter block containing `name`, `description` and `tools`

- [ ] **Commit checkpoint A.** Stop. Give the parent:

```fish
cd ~/dev/nicu-dashboard
git add .gitignore pyproject.toml config.example.toml README.md src/nicu/__init__.py src/nicu/config.py tests/test_config.py scripts/privacy_check.py scripts/install-hooks.sh tests/test_privacy_check.py docs/design/principles.md .claude/agents/design-reviewer.md
git commit -m "Add project skeleton, config loader, privacy pre-commit guard and design principles

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

## Phase B: Data pipeline

### Task 4: SQLite raw store with change detection, and run records

**Files:**
- Create: `src/nicu/store/__init__.py`, `src/nicu/store/db.py`, `src/nicu/store/raw.py`, `src/nicu/store/runs.py`
- Test: `tests/store/test_raw.py`, `tests/store/test_runs.py`

**Interfaces:**
- Produces:
  - `connect(data_dir: Path) -> sqlite3.Connection`: creates the dir, opens `nicu.db`, sets WAL, `row_factory = sqlite3.Row`, applies the schema idempotently.
  - `class Change(StrEnum): NEW, CHANGED, UNCHANGED`
  - `content_hash(resource: dict) -> str`: sha256 hex of `json.dumps(resource without top-level "meta", sort_keys=True, separators=(",", ":"))`.
  - `upsert_raw(conn, patient_key: str, resource: dict, seen_at: datetime) -> Change`
  - `latest_resources(conn, patient_key: str, resource_type: str) -> list[dict]`: the newest version of each id.
  - `PatientResult(status: Literal["ok", "auth_expired", "error"], new: int = 0, changed: int = 0, unchanged: int = 0, unavailable: tuple[str, ...] = (), error: str | None = None)`
  - `start_run(conn, trigger: str, started_at: datetime) -> int`
  - `record_patient_result(conn, run_id: int, patient_key: str, result: PatientResult) -> None`
  - `finish_run(conn, run_id: int, finished_at: datetime) -> str`: computes and stores the run status: `"ok"` if all patients are ok, `"failed"` if none are, else `"partial"`.
- Schema:
  - `raw_resources(patient_key, resource_type, resource_id, version_hash, json, first_seen, last_seen, PRIMARY KEY(patient_key, resource_type, resource_id, version_hash))`
  - `sync_runs(id INTEGER PK, trigger, started_at, finished_at, status)`
  - `sync_patient_results(run_id, patient_key, status, new_count, changed_count, unchanged_count, unavailable_json, error)`

- [ ] **Step 1: Write failing tests** (`tests/store/test_raw.py`, using `tmp_path`):
  - `test_first_insert_is_new`
  - `test_same_content_is_unchanged_and_updates_last_seen`
  - `test_amended_resource_is_changed_and_both_versions_kept`: same id, different `text`. `Change.CHANGED`, two rows, and `latest_resources` returns the amended one.
  - `test_meta_only_change_is_unchanged`: only `meta.lastUpdated` differs → `Change.UNCHANGED`.
  - `test_patients_are_isolated`: the same resource id under `twin_a` and `twin_b` gives NEW for both.
- [ ] **Step 2: Write failing tests** (`tests/store/test_runs.py`):
  - `test_run_status_ok_partial_failed`: three runs with results (ok, ok), (ok, auth_expired) and (error, auth_expired) → `"ok"`, `"partial"`, `"failed"`.
  - `test_error_field_stores_only_what_is_given`: round-trips `error="HTTPStatusError"`.
- [ ] **Step 3:** Run `.venv/bin/pytest tests/store -v`. Expected: FAIL.
- [ ] **Step 4:** Implement `db.py`, `raw.py` and `runs.py`.
- [ ] **Step 5:** Run `.venv/bin/pytest tests/store -v`. Expected: PASS.

### Task 5: Keychain token store, OAuth, and the FHIR client

**Files:**
- Create: `src/nicu/secrets.py`, `src/nicu/fhir/__init__.py`, `src/nicu/fhir/oauth.py`, `src/nicu/fhir/client.py`
- Test: `tests/conftest.py` (in-memory keyring backend fixture), `tests/fhir/test_oauth.py`, `tests/fhir/test_client.py`

**Interfaces:**
- Consumes: `FhirConfig` (Task 1).
- Produces:
  - `TokenSet(access_token: str, refresh_token: str | None, expires_at: datetime, patient_fhir_id: str, scope: str, extra_expiry: dict[str, int])`. Custom `__repr__` masks both tokens.
  - `TokenStore(service: str)` with `.save(patient_key, tokens)`, `.load(patient_key) -> TokenSet | None` and `.delete(patient_key)`. JSON goes into `keyring` under account = `patient_key`.
  - `class AuthExpired(Exception)`
  - `SmartEndpoints(authorize: str, token: str)`
  - `discover(http: httpx.Client, base_url: str) -> SmartEndpoints`: GET `{base_url}.well-known/smart-configuration`.
  - `make_pkce() -> tuple[str, str]`: (verifier, challenge).
  - `authorize_url(ep: SmartEndpoints, cfg: FhirConfig, state: str, challenge: str) -> str`
  - `exchange_code(http, ep, cfg, code: str, verifier: str, now: datetime) -> TokenSet`
  - `refresh(http, ep, cfg, tokens: TokenSet, now: datetime) -> TokenSet`: raises `AuthExpired` if there is no refresh token or the response is 400/401. It keeps the old refresh token if the response omits one.
  - `run_local_login(cfg: FhirConfig, store: TokenStore, patient_key: str, open_browser=webbrowser.open) -> TokenSet`: one-shot `http.server` on the redirect URI's port; checks `state`; 5-minute timeout. Verified manually in Task 8.
  - `TokenManager(store: TokenStore, patient_key: str, ep: SmartEndpoints, cfg: FhirConfig, http: httpx.Client, now: Callable[[], datetime])` with `.access_token() -> str` (refreshes when < 60 s remain, saves) and `.force_refresh() -> str`.
  - `class QueryUnavailable(Exception)` with attributes `resource_type: str` and `status: int`.
  - `FhirClient(http: httpx.Client, base_url: str, tokens: TokenManager)`:
    - `.search(resource_type: str, params: dict[str, str]) -> Iterator[dict]`: yields only `entry[].resource` where `search.mode` is `"match"` or missing; follows `link[relation=next]`; stops after 200 pages or on a repeated next URL.
    - `.read(path: str) -> dict`: `path` like `"Patient/abc"` or `"Binary/xyz"`, or an absolute URL under `base_url`.
  - On 401: `force_refresh()` once and retry; a second 401 → `AuthExpired`. Other 4xx → `QueryUnavailable`. 5xx and network errors propagate. Requests send `Accept: application/fhir+json`.

- [ ] **Step 1: Write failing tests** (`tests/fhir/test_oauth.py`, using `respx` and the in-memory keyring):
  - `test_pkce_challenge_is_s256_of_verifier`: `43 <= len(verifier) <= 128` and `challenge == base64url(sha256(verifier))` without padding.
  - `test_authorize_url_params`: query has `response_type=code`, `client_id`, `redirect_uri`, `scope`, `state`, `aud=<base_url>`, `code_challenge`, `code_challenge_method=S256`.
  - `test_exchange_code_builds_tokenset`: a token response with `access_token`, `refresh_token`, `expires_in=3600`, `patient="P1"`, `scope` and `refresh_token_expires_in=7776000` → `expires_at == now + 3600 s`, `patient_fhir_id == "P1"`, `extra_expiry == {"refresh_token_expires_in": 7776000}`. The posted form includes `grant_type=authorization_code`, `code_verifier` and `client_id`.
  - `test_refresh_keeps_old_refresh_token_when_omitted`
  - `test_refresh_400_raises_auth_expired`
  - `test_tokenset_repr_masks_tokens`: neither token string appears in `repr(tokens)`.
  - `test_token_store_roundtrip_and_delete`
- [ ] **Step 2: Write failing tests** (`tests/fhir/test_client.py`):
  - `test_search_follows_next_links`: 3 pages → all entries yielded in order.
  - `test_search_stops_on_repeated_next`: page 2's next link points back to page 2 → stops, no infinite loop.
  - `test_outcome_entries_are_skipped`: an entry with `search.mode="outcome"` is not yielded.
  - `test_401_triggers_single_refresh_and_retry`: first call 401, refresh succeeds, retry 200 → results returned, token refreshed exactly once.
  - `test_second_401_raises_auth_expired`
  - `test_unsupported_query_is_recorded_not_fatal`: a 403 with an OperationOutcome body → `QueryUnavailable(resource_type="Procedure", status=403)`.
  - `test_access_token_refreshed_when_near_expiry`: `expires_at = now + 30 s` → refresh called before the request.
- [ ] **Step 3:** Run `.venv/bin/pytest tests/fhir -v`. Expected: FAIL.
- [ ] **Step 4:** Implement `secrets.py`, `oauth.py` and `client.py`.
- [ ] **Step 5:** Run `.venv/bin/pytest tests/fhir -v`. Expected: PASS.

### Task 6: Pull, sync orchestration, CLI (`auth`, `sync`, `wipe`)

**Files:**
- Create: `src/nicu/fhir/pull.py`, `src/nicu/sync.py`, `src/nicu/cli.py`
- Test: `tests/fhir/test_pull.py`, `tests/test_sync.py`, `tests/test_cli_wipe.py`

**Interfaces:**
- Consumes: Tasks 1, 4 and 5.
- Produces:
  - `QUERIES: tuple[tuple[str, str, dict[str, str]], ...]`: (label, resource_type, params), with `{patient}` substituted. Exactly:
    - `("encounters", "Encounter", {"patient": ...})`
    - `("vitals", "Observation", {"patient": ..., "category": "vital-signs"})`
    - `("labs", "Observation", {"patient": ..., "category": "laboratory"})`
    - `("reports", "DiagnosticReport", {"patient": ...})`
    - `("notes", "DocumentReference", {"patient": ..., "category": "clinical-note"})`
    - `("medications", "MedicationRequest", {"patient": ...})`
    - `("conditions", "Condition", {"patient": ...})`
    - `("procedures", "Procedure", {"patient": ...})`
  - `PullResult(resources: list[dict], unavailable: list[str])`: `unavailable` holds query labels.
  - `pull_patient(client: FhirClient, patient_fhir_id: str) -> PullResult`: reads `Patient/{id}`, runs every query, then reads each `DocumentReference.content[].attachment.url` (relative or absolute) as a resource. A `QueryUnavailable` on a query adds its label to `unavailable`; on a Binary it adds `"note-content"` once. `AuthExpired` propagates.
  - `run_sync(cfg: Config, conn, store: TokenStore, http: httpx.Client, trigger: str, now: Callable[[], datetime]) -> int`: returns the run id. Per patient:
    - no tokens → `auth_expired`
    - `AuthExpired` → `auth_expired`
    - any other exception → `error` with `error=type(exc).__name__`
    - otherwise upsert everything and count the changes

    One patient's failure never stops the others.
  - CLI `main(argv: list[str] | None = None) -> int`, with `--config PATH` on every subcommand:
    - `nicu auth PATIENT_KEY`: discover, then `run_local_login`, then print `"Authorized <label>."` (no ids, no tokens)
    - `nicu sync`: prints the run status and per-patient counts
    - `nicu wipe --yes`: deletes `nicu.db*` in `data_dir` and the Keychain entries for every configured patient; keeps `config.toml`; without `--yes` it prints what would be deleted and returns 1

- [ ] **Step 1: Write failing tests** (`tests/fhir/test_pull.py`, respx-backed `FhirClient` with fake tokens):
  - `test_pull_reads_patient_queries_and_note_binaries`: 2 DocumentReferences with `Binary/b1` and an absolute `<base>Binary/b2` → resources include Patient, both DocumentReferences and both Binaries.
  - `test_unavailable_query_does_not_stop_others`: Procedure 403 → `unavailable == ["procedures"]` and the other resources are present.
  - `test_auth_expired_propagates`
- [ ] **Step 2: Write failing tests** (`tests/test_sync.py`, monkeypatching `pull_patient` with synthetic resources):
  - `test_sync_records_counts_per_patient`: first run gives `new == n`; a second identical run gives `unchanged == n` and `new == 0`.
  - `test_one_patient_failing_does_not_block_other`: `twin_a` raises `RuntimeError`, `twin_b` ok → run status `"partial"`, `twin_a.error == "RuntimeError"`, and `twin_b`'s resources are stored.
  - `test_missing_tokens_is_auth_expired`
  - `test_network_error_keeps_prior_data`: a stored resource survives a run where pull raises `httpx.ConnectError`.
- [ ] **Step 3: Write failing tests** (`tests/test_cli_wipe.py`):
  - `test_wipe_requires_yes`
  - `test_wipe_removes_db_and_tokens_keeps_config`: `config.toml` sits in `data_dir` and survives.
- [ ] **Step 4:** Run `.venv/bin/pytest tests -v`. Expected: the new tests FAIL.
- [ ] **Step 5:** Implement `pull.py`, `sync.py` and `cli.py`.
- [ ] **Step 6:** Run `.venv/bin/pytest -v && .venv/bin/ruff check .`. Expected: all PASS, no lint errors.

- [ ] **Commit checkpoint B.** Stop. Give the parent:

```fish
cd ~/dev/nicu-dashboard
git add src/nicu/store src/nicu/secrets.py src/nicu/fhir src/nicu/sync.py src/nicu/cli.py tests/conftest.py tests/store tests/fhir tests/test_sync.py tests/test_cli_wipe.py
git commit -m "Add FHIR OAuth login, full-pull sync with versioned raw storage, and CLI

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

## Phase C: Inspection tools and the go/no-go

### Task 7: `probe` and `shape-dump`

**Files:**
- Create: `src/nicu/tools/__init__.py`, `src/nicu/tools/probe.py`, `src/nicu/tools/shape.py`; modify `src/nicu/cli.py` (add two subcommands)
- Test: `tests/tools/test_probe.py`, `tests/tools/test_shape.py`

**Interfaces:**
- Consumes: `latest_resources`, run tables (Task 4), `TokenStore` (Task 5).
- Produces:
  - `build_probe(conn, store: TokenStore, cfg: Config, now: datetime) -> dict`: per patient:
    - `counts`: resource_type → number of distinct ids
    - `unavailable`: from the latest run
    - `note_types`: `DocumentReference.type.coding[0].display` or `"(none)"` → count
    - `note_content_types`: attachment contentType → count
    - `newest_note_age_hours`: from `DocumentReference.date`, rounded to 0.1
    - `median_note_release_lag_hours_upper`: median of (`first_seen` − `DocumentReference.date`) over notes first seen in any run after the patient's first *finished* successful run; `None` if there are none yet
    - `median_note_release_lag_hours_lower`: the same notes, using the previous finished successful run's `finished_at` instead of `first_seen` (floored at 0)
    - `median_sync_interval_hours`: median gap between finished successful runs
    - `token`: `{present: bool, has_refresh_token: bool, access_expires_in_min: int, token_lifetimes_at_issue_days: dict}`
  - Codes in the shape dump are kept only on the measurement, lab, note-type and encounter paths (`CODE_KEEP_PATHS`); everywhere else they become `"<code>"` (final-review fix).
  - `format_probe(report: dict) -> str`: plain text; uses the patient *key* (`twin_a`), not the label.
  - `shape_of(value) -> object` and `merge_shapes(a, b) -> object`:
    - dicts keep keys and recurse
    - lists become a one-element list with the merged shape of all items
    - string values are kept only when their key is one of `KEEP_VALUE_KEYS = {"resourceType", "system", "code", "contentType"}`; every other scalar becomes `"<str>"`, `"<number>"` or `"<bool>"`
  - `shape_dump(conn, cfg: Config) -> dict[str, object]`: resource_type → merged shape across all patients. `Binary` is reduced to `{"resourceType": "Binary", "contentType": <kept>, "data": "<str>"}` by the same rules.
  - CLI: `nicu probe` prints `format_probe`; `nicu shape-dump` prints indented JSON to stdout.

- [ ] **Step 1: Write failing tests** (`tests/tools/test_shape.py`):
  - `test_shape_dump_never_leaks_values`: a synthetic resource containing the sentinel strings `"SENTINEL-NAME"` (in `name[].given`), `"SENTINEL-DIV"` (in `text.div`), `"SENTINEL-EXT"` (`extension[].valueString`), `"SENTINEL-ID"` (`identifier[].value`), `"SENTINEL-DISPLAY"` (`coding[].display`), `"SENTINEL-NOTE"` (`note[].text`), `"SENTINEL-B64"` (Binary `data`), plus the date `"2026-02-03"` → none of these appear in `json.dumps(shape_dump(...))`.
  - `test_codes_and_systems_kept`: `{"system": "http://loinc.org", "code": "29463-7"}` survives, and so does `contentType: "text/html"`.
  - `test_list_shapes_merge_keys`: items `{a:1}` and `{b:"x"}` → `[{"a": "<number>", "b": "<str>"}]`.
- [ ] **Step 2: Write failing tests** (`tests/tools/test_probe.py`, seeding the DB via `upsert_raw` and the run functions):
  - `test_probe_counts_and_note_types`
  - `test_release_lag_ignores_initial_backfill`: notes from the first run are excluded; a note dated 10 h before its first-seen time in run 2 gives a median of 10.0.
  - `test_probe_output_has_no_labels_or_tokens`: `format_probe` output does not contain the configured label or either token string.
- [ ] **Step 3:** Run `.venv/bin/pytest tests/tools -v`. Expected: FAIL.
- [ ] **Step 4:** Implement, and add the CLI subcommands.
- [ ] **Step 5:** Run `.venv/bin/pytest -v && .venv/bin/ruff check .`. Expected: PASS.

- [ ] **Commit checkpoint C.** Stop. Give the parent:

```fish
cd ~/dev/nicu-dashboard
git add src/nicu/tools src/nicu/cli.py tests/tools
git commit -m "Add counts-only probe and redacted shape-dump tools

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

### Task 8: End-to-end against Epic's sandbox (parent + agent)

Sandbox data is fake, so the agent may read its output.

- [ ] **Step 1 (parent):** Create a free account at fhir.epic.com and register a **patient-facing** app:
  - APIs: R4 read for Patient, Encounter, Observation, DiagnosticReport, DocumentReference, Binary, MedicationRequest, Condition, Procedure
  - redirect URI `http://localhost:8765/callback`
  - public client (no secret)
  - request refresh tokens / persistent access if offered

  Share only the **non-production** client ID with the agent. It is not secret, but keep it out of git anyway.
- [ ] **Step 2 (agent):** Create `config.sandbox.toml` (git-ignored) with:
  - the Epic sandbox base URL and the non-production client ID
  - `data_dir = "~/Library/Application Support/nicu-dashboard-sandbox"`
  - `keychain_service = "nicu-dashboard-sandbox"`
  - one patient `sandbox_1` with placeholder dates
- [ ] **Step 3 (parent):** Run `NICU_CONFIG=config.sandbox.toml .venv/bin/nicu auth sandbox_1` and log in with a test patient's MyChart credentials from Epic's sandbox test-patient documentation. Expected: "Authorized …".
- [ ] **Step 4 (agent):** Run `NICU_CONFIG=config.sandbox.toml .venv/bin/nicu sync`, then `probe`, then `shape-dump`. Expected: run status `ok` or `partial`, with non-zero counts for Patient and Observation. Fix any bugs found (TDD: add a failing test first, from a sandbox-shaped fixture).
- [ ] **Step 5 (agent):** Run `sync` a second time. Expected: `new == 0` and everything `unchanged` (change detection is stable on real Epic responses).
- [ ] **Step 6 (agent):** Record the findings in `docs/decisions/2026-12-xx-sandbox-findings.md`: which queries returned data, which were unavailable, the scopes that worked, and the token lifetime fields seen. Sandbox only.

### Task 8b: Confidential client (private_key_jwt) and the sandbox findings

Added after the first sandbox run (2026-12-09), which found:
- Epic issues **no refresh token to a public client**. The app is now a confidential client with Persistent Access and rolling refresh tokens. Production only offers a JWK Set URL, so both environments use `private_key_jwt` (RS384).
- A MedicationRequest's US Core medication-adherence extension carries a `dateAsserted` stamp that changes on every read. It caused a false CHANGED.

**Files:**
- Create: `src/nicu/fhir/client_auth.py`, `tests/fhir/test_client_auth.py`
- Modify: `pyproject.toml` (add `PyJWT[crypto]`, `cryptography`), `src/nicu/config.py` (`client_auth`), `src/nicu/fhir/oauth.py`, `src/nicu/cli.py` (`keygen`), `src/nicu/store/raw.py` (volatile fields), `config.example.toml`, `README.md`
- Test: `tests/fhir/test_client_auth.py`, `tests/fhir/test_oauth.py`, `tests/store/test_raw.py`, `tests/test_config.py`, `tests/test_cli_keygen.py`

**Interfaces:**
- `FhirConfig` gains `client_auth: str`, either `"none"` (default, current behavior) or `"private_key_jwt"`. Any other value → `ConfigError` naming `fhir.client_auth`.
- `client_auth.py`:
  - `SIGNING_KEY_ACCOUNT = "__client_signing_key__"` (a Keychain account under `cfg.keychain_service`; config rejects patient keys starting with `__`)
  - `generate_signing_key() -> tuple[str, dict]`: a private PEM and a public JWK. RSA 2048, `alg="RS384"`, `use="sig"`, `kid` = RFC 7638 thumbprint.
  - `SigningKeyStore(service)` with `.save(pem)`, `.load() -> str | None` and `.delete()`. The repr never shows key material.
  - `public_jwk(pem) -> dict` and `jwks_document(pem) -> dict` (`{"keys": [jwk]}`, public members only: kty, n, e, kid, alg, use)
  - `client_assertion(pem, client_id, token_url, now, jti=None) -> str`: RS384 JWT with header `kid` and `typ=JWT`; claims `iss=sub=client_id`, `aud=token_url`, `jti` (uuid4 if None), `iat`, `nbf=iat`, `exp = now + 4 min`.
- `oauth.exchange_code(..., assertion: str | None = None)` and `oauth.refresh(..., assertion: str | None = None)`: when an assertion is given, the form also carries `client_assertion_type=urn:ietf:params:oauth:client-assertion-type:jwt-bearer` and `client_assertion`. `TokenManager` and `run_local_login` build a fresh assertion per token request when `cfg.client_auth == "private_key_jwt"`, and raise `LoginError("no signing key; run nicu keygen")` if the key is missing.
- `content_hash` ignores volatile fields listed in `VOLATILE_SUBEXTENSIONS = {("http://hl7.org/fhir/us/core/StructureDefinition/us-core-medication-adherence", "dateAsserted")}`. It drops those sub-extensions from a copy before hashing; the stored JSON is unchanged.
- CLI:
  - `nicu keygen [--force] [--out docs/jwks.json]`: creates and stores the key, writes the JWKS, prints `kid` and next steps. It refuses if a key exists unless `--force` is given.
  - `nicu keygen --export [--out …]`: rewrites the JWKS from the stored key.
  - `wipe` does not delete the signing key (it isn't patient data) and says so.

- [ ] Tests (TDD): assertion header/claims verified with the public key; exp ≤ 5 min; jti unique per call; JWKS has no private members (`d, p, q, dp, dq, qi`); exchange/refresh forms include the assertion fields only when given; TokenManager with private_key_jwt sends a fresh assertion per refresh; **rolling refresh: the new refresh token from a refresh response is saved before the access token is used** (`test_rolling_refresh_token_saved_immediately`); missing key → LoginError; MedicationRequest differing only in `dateAsserted` → UNCHANGED, while a change in `medicationAdherence` → CHANGED; config `client_auth` validation; keygen refuses without `--force`, `--export` round-trips, and the private key never appears in stdout or the JWKS file.
- [ ] Parent: commit and push `docs/jwks.json`, enable GitHub Pages from `/docs`, paste `https://<user>.github.io/nicu-dashboard/jwks.json` into both JWK Set URL fields, and save.
- [ ] Sandbox: set `client_auth = "private_key_jwt"` in `config.sandbox.toml`, re-run `nicu auth sandbox_1`, then `sync` twice and `probe`. Expected: `refresh=True`, and the second sync shows `changed=0`.

### Task 8c: https login callback (local TLS)

Epic production requires an https redirect URI. The registered production redirect is `https://localhost:8765/callback`. The certificate comes from mkcert (a local CA trusted by the Mac's browsers) and lives outside the repo.

**Files:**
- Modify: `src/nicu/config.py`, `src/nicu/fhir/oauth.py`, `config.example.toml`, `README.md`
- Test: `tests/test_config.py`, `tests/fhir/test_oauth.py`

**Interfaces:**
- `FhirConfig` gains `tls_cert: Path | None` and `tls_key: Path | None` (optional `[fhir]` keys, `~` expanded). If `redirect_uri` starts with `https://` and either is missing, raise `ConfigError` naming `fhir.tls_cert` / `fhir.tls_key`. Existence of the files is checked at login time, not config load.
- `oauth.tls_context(cert: Path, key: Path) -> ssl.SSLContext`: server context, TLS 1.2 minimum, `load_cert_chain`. A missing or unreadable file → `LoginError("TLS certificate or key not found; see README")`, with no path echoed beyond what the user configured.
- `run_local_login`: when the redirect scheme is https, wrap the listening socket with `tls_context(...)` (`server.socket = ctx.wrap_socket(server.socket, server_side=True)`) before serving. A TLS handshake failure on one connection (e.g. a browser probe) is ignored like the idle-connection case, and the loop continues. The http path is unchanged.
- README: a "Production login over https" section:
  - `mkcert -install` (once)
  - `mkcert -cert-file "<data_dir>/tls/localhost.pem" -key-file "<data_dir>/tls/localhost-key.pem" localhost 127.0.0.1 ::1`
  - set `tls_cert` and `tls_key` in the real config

  The key file stays outside the repo.

- [ ] Tests (TDD): config https without cert/key → ConfigError; with both → paths expanded; http config needs neither; `tls_context` with a test cert generated in-test (cryptography, self-signed) returns a server context with `minimum_version >= TLSv1_2`; a missing cert → LoginError without a traceback leak; `run_local_login` with an https redirect calls the wrap (fake server, monkeypatched context) and still completes the callback flow; a handshake `ssl.SSLError` on one request is ignored and the loop continues. No real ports.

### Task 9: Go/no-go on the real account (parent only)

The agent never runs these commands and never reads their output files.

- [ ] **Step 1 (parent):** Move the app toward production in fhir.epic.com (the production client ID and its activation for Sutter Health). Note how long activation takes.
- [ ] **Step 2 (parent):** Copy `config.example.toml` to `~/Library/Application Support/nicu-dashboard/config.toml`. Fill in the production client ID and the twins' labels, birth dates and gestational ages. Run `scripts/install-hooks.sh` if you haven't already.
- [ ] **Step 3 (parent):** For each twin, run `.venv/bin/nicu auth twin_a` (then `twin_b`) and log in with the MyChart account that has proxy access. Pick that twin on Epic's patient-selection screen, and choose the longest access duration offered.
- [ ] **Step 4 (parent):** Run `.venv/bin/nicu sync`, then `.venv/bin/nicu probe`. Repeat `sync` roughly every hour while you're at the Mac over the next 1–2 days (at least 4–5 syncs spread out), then run `probe`. Release lag is measured between syncs, so spacing them about an hour apart keeps the measurement accurate. `probe` reports an upper bound, a lower bound and the sync interval.
- [ ] **Step 5 (parent):** Run `.venv/bin/nicu shape-dump > out/shape.json`. **Read it.** It should contain only field names, `"<str>"` / `"<code>"` / `"<key>"` placeholders, code systems, content types, and codes for measurements, labs, note types and encounter types. Diagnosis, medication and procedure codes are replaced with `"<code>"`. If anything looks like a name, a date or sentence text, stop and report "the shape dump leaked at <field name>" instead of sharing it.
- [ ] **Step 6 (parent → agent):** Share the `probe` output and, if clean, `out/shape.json`.
- [ ] **Step 7 (agent + parent): Decision.**
  - **GO** if, for each twin, the notes count > 0, the note types include physician/provider progress notes **and** nursing **and** dietitian/nutrition notes (the parents report that weights, vitals and feeds are mostly written in these care-team notes, and that labs/imaging are now rare), and the median release lag is ≤ about 24 h, judged on the lower bound when the sync interval is long (or the newest note age is consistently < 24 h when the lag isn't measurable yet).
  - **STOP and rethink** if notes are missing or consistently later than that.
  - Also record whether the access lifetime is days or months; that decides whether the spec §6.2 phone re-login gets added.
  - Write `docs/decisions/2026-12-xx-go-no-go.md` with counts, types and lag only. Then write Plan 2 (normalization → notes AI → follow-ups → pages) from the shape dump.

- [ ] **Commit checkpoint D.** Stop. Give the parent a command block that adds the two decision docs plus any bug-fix files from Task 8, listed by explicit path (check `git status` first). Never add `out/`, `config*.toml` or anything under the data dirs.
