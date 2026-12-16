# NICU Dashboard Plan 2: Data Pipeline Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the raw Epic data in SQLite into the facts the dashboard shows (growth, feeding and IDFS, bradycardia tracker, specialist visits, follow-ups, age and NICU stay), with one command that syncs, normalizes, extracts from new notes with the Claude API and derives, all proven on synthetic data.

**Architecture:** Raw FHIR stays the source of truth (Plan 1). A rebuildable normalization layer fills typed tables from raw. A notes AI step (Sonnet 5.5, structured output, a verbatim-quote guard) writes persistent `note_facts`, which are normalized into fact tables. Pure derivation functions read those tables and return small dataclasses for the web app (Plan 3). A synthetic stay generator plus a fake client exercise the whole path offline.

**Tech Stack:** Python 3.13 in the project `.venv`, SQLite, httpx, pydantic, the `anthropic` SDK (2.21.0, installed), pytest, ruff.

**Spec:** `docs/superpowers/specs/2026-12-07-nicu-dashboard-design.md` (§10 wins over §6 where they differ). Findings: `docs/decisions/2026-12-09-sandbox-findings.md`. Plan 1: `docs/superpowers/plans/2026-12-08-plan-1-foundation-and-data-access.md`. Existing code: `src/nicu/` (store/raw.py, fhir/pull.py, sync.py, tools/notes.py, tools/probe.py).

## Global Constraints

- Privacy (memory rules): Claude (and every subagent) never reads the real database, real config, real API responses, or real logs. Tests use synthetic data only. Real notes go only to the Claude API from the user's Mac, run by the user. Anything printed by a command that the user may paste into an assistant is counts and sanitized labels only (reuse the sanitizers in `src/nicu/tools/probe.py` and `src/nicu/tools/notes_report.py`).
- Public repo: no family names, emails, addresses, birth dates or domain in any committed file. Synthetic data uses "Twin A" / "Twin B" only.
- Official FHIR API only; no scraping.
- Run Python with the project `.venv` (`.venv/bin/python`, `.venv/bin/pytest`, `.venv/bin/ruff`). Do not install into the shared env. Ruff must stay clean; the suite (245 tests today) must stay green.
- Notes AI: default model `claude-sonnet-5-5`, `output_config={"effort": "low"}`, structured outputs, no forced `tool_choice`, no prefill, no `thinking: disabled`. The JSON schema carries only fixed enums, booleans and numbers (no patient text). Note text goes inside `<note>` tags and is data, never instructions. Never log or print the key or note text.
- Every AI-extracted item carries a verbatim quote that must appear in the note text; failures are dropped and counted. Values from notes are tagged source `note`; a structured API value always wins over the same value from a note. Never infer or compute a value the note does not state ("not stated" is the display value).
- Day of life = days since birth date (birth day is day 0). Corrected age = gestational age at birth + day of life. NICU stay = days since the Encounter start (config may override).
- Git: nothing is staged or committed by Claude or subagents. Commit commands are handed to the user at the checkpoints below, as fish-compatible blocks, with the attribution line `Co-Authored-By: Claude <model> <noreply@anthropic.com>` matching the session.
- The pre-commit privacy check blocks config values in committed files. New non-secret config keys must be added to `PUBLIC_KEYS` in `scripts/privacy_check.py` (Task 1).

## Commit checkpoints (the user runs the commands)

- **A** after Tasks 1-4 (sync hardening and shared AI helpers).
- **B** after Tasks 5-7 (normalization, extraction, fact tables).
- **C** after Tasks 8-11 (derivations, follow-ups, synthetic stay).
- **D** after Task 12 (pipeline command, real-data check, decision note).

## Review Focus

1. **Bradycardia double counting.** Several notes (MD, nursing, rounding) can report the same overnight events. Rule: per local calendar day take the **maximum** count across that day's notes, never the sum. A note with a count but no times gives a count and "time not stated"; "time since last" is computed only from a stated time. (Tests in Task 9.)
2. **Quote guard false drops and fabrication.** Quotes differ from the note by whitespace, HTML entities, curly quotes or case; a fabricated number must never survive. Normalize both sides (NFKC, collapse whitespace, casefold, unify quotes) and require a minimum quote length. (Task 6.)
3. **Weight conflicts and units.** Observation weights arrive in kg or g; a note weight and an API weight on the same day must resolve to the API value (source tagged); implausible values (below 300 g or above 8,000 g) are dropped. (Tasks 5, 9.)
4. **Time zones and "today".** Notes and Observations carry UTC or offset times; "today", day boundaries and the 7-day strip use the configured IANA time zone across a DST change; naive timestamps are treated as UTC. (Task 9.)
5. **Rebuilds and review state.** Re-running normalization must not duplicate rows; reviewed follow-ups stay reviewed after a rebuild and when a note is amended; a partial sync (one patient failed) leaves that patient's last good derived data in place. (Tasks 5, 10, 11.)

---

### Task 1: Retries, sync lock, and new config keys

**Files:**
- Modify: `src/nicu/fhir/client.py` (retry in `_send`), `src/nicu/sync.py` (lock), `src/nicu/config.py` (optional `timezone`, `[ai]`), `src/nicu/cli.py`, `scripts/privacy_check.py` (`PUBLIC_KEYS`), `config.example.toml`
- Create: `src/nicu/locking.py`
- Test: `tests/fhir/test_client.py`, `tests/test_sync.py`, `tests/test_locking.py`, `tests/test_config.py`, `tests/test_privacy_check.py`

**Interfaces:**
- Produces: `FhirClient(http, base_url, tokens, sleep: Callable[[float], None] = time.sleep, jitter: Callable[[], float] = lambda: random.uniform(0, 0.25))`; `locking.file_lock(path: Path) -> ContextManager` raising `locking.AlreadyRunning`; `Config.timezone: str` (IANA, default `"America/Los_Angeles"`); `Config.ai: AiConfig(model: str = "claude-sonnet-5-5", max_notes_per_run: int = 60, max_usd_per_run: float = 2.0, max_workers: int = 4)`.

- [ ] **Step 1: Failing tests.**
  - `test_send_retries_connect_timeout_then_succeeds`: the fake transport raises `httpx.ConnectTimeout` twice then returns 200; assert 3 calls and sleeps `[1, 2]` (jitter off via injected sleep; backoff is `1 * 2**attempt`, plus up to 0.25 s of jitter that the test seeds to zero through a `jitter` parameter).
  - `test_send_retries_5xx_but_never_4xx`: 503, 503, 200 succeeds; 404 raises `QueryUnavailable` after exactly one call; a 401 still triggers one token refresh and no backoff.
  - `test_send_gives_up_after_three_attempts_and_raises_original_class`.
  - `test_file_lock_second_acquire_raises_already_running` (use two lock handles in one process via `fcntl.flock` on separate file descriptors) and `test_lock_released_on_exception`.
  - `test_run_sync_exits_with_already_running_status` (CLI returns exit code 3 and prints one line, no tokens or paths).
  - `test_config_ai_and_timezone_defaults_and_validation` (unknown time zone name raises `ConfigError` naming the key only).
  - `test_privacy_check_allows_timezone_and_ai_keys`.
- [ ] **Step 2: Run them, expect failures.**
- [ ] **Step 3: Implement.** Retry on `httpx.ConnectTimeout`, `ConnectError`, `ReadTimeout`, `RemoteProtocolError` and HTTP 502/503/504 only, 3 attempts, delays 1 s then 2 s (plus jitter up to 0.25 s). The lock is `fcntl.flock(LOCK_EX | LOCK_NB)` on `<data_dir>/sync.lock` (mode 0o600), held for the whole `nicu sync` and `nicu pipeline` run. Parse `timezone` with `zoneinfo.ZoneInfo`. Add `timezone`, `ai`, `model`, `max_notes_per_run`, `max_usd_per_run`, `max_workers` to `PUBLIC_KEYS`; document them in `config.example.toml` as commented examples.
- [ ] **Step 4: Run `.venv/bin/pytest -q` and `.venv/bin/ruff check`; all green.**

### Task 2: Fetch each note's content once

**Files:**
- Modify: `src/nicu/fhir/pull.py`, `src/nicu/sync.py`, `src/nicu/cli.py` (`--full-binaries`)
- Test: `tests/fhir/test_pull.py`, `tests/test_sync.py`

**Interfaces:**
- Consumes: `store.raw.content_hash(resource) -> str`, `store.raw.upsert_raw`.
- Produces: `pull_patient(client, patient_fhir_id, skip_binary: Callable[[dict, str], bool] = lambda d, u: False) -> PullResult`; `sync.binary_is_current(conn, patient_key, docref: dict, url: str) -> bool` (true when the Binary row for that URL's id exists and the stored current DocumentReference has the same `content_hash`).

- [ ] **Step 1: Failing tests.**
  - `test_pull_skips_binary_when_callback_says_current` (the Binary is not requested; the DocumentReference still is returned).
  - `test_binary_is_current_false_when_docref_changed`, `..._false_when_binary_missing`, `..._true_when_unchanged_and_present`.
  - `test_second_sync_fetches_zero_binaries_when_nothing_changed` (counts the fake client's Binary reads), `test_changed_docref_refetches_its_binary_only`, `test_full_binaries_flag_refetches_all`.
  - `test_unchanged_run_reports_changed_zero` (the 25-per-child volatile Binary changes no longer appear).
- [ ] **Step 2: Run them, expect failures.**
- [ ] **Step 3: Implement** `skip_binary` in the attachment loop of `pull_patient` (the callback receives the DocumentReference and the attachment URL) and wire `binary_is_current` in `_sync_patient`. `nicu sync --full-binaries` passes a callback that always returns False. Binaries are still upserted by `upsert_raw` when fetched.
- [ ] **Step 4: Full suite and ruff green.**

### Task 3: Shared AI helpers (behavior-preserving refactor)

**Files:**
- Create: `src/nicu/ai/__init__.py`, `src/nicu/ai/client.py`, `src/nicu/ai/text.py`
- Modify: `src/nicu/tools/notes.py` (import from the new modules; keep the same public names importable from `nicu.tools.notes`)
- Test: `tests/ai/test_client.py`, `tests/ai/test_text.py` (move the matching tests from `tests/tools/test_notes.py`; no assertion weakens)

**Interfaces:**
- Produces in `nicu.ai.client`: `ApiKey`, `resolve_api_key() -> ApiKey | None`, `make_anthropic_client(key, http_client=None)`, `quiet_sdk_logs()`, `sdk_debug_logging_requested() -> bool`, `error_kind(exc) -> tuple[str, int | None]`, `KEYRING_SERVICE`, `KEYRING_USERNAME`, `API_BASE_URL`. In `nicu.ai.text`: `html_to_text(html: str) -> str`, `name_like_words(text: str) -> set[str]`.

- [ ] **Step 1:** Run the full suite and note the count. Write no new behavior; first move the tests that target these helpers to `tests/ai/` and confirm they fail only on import.
- [ ] **Step 2: Move the code** with its comments; `tools/notes.py` re-exports the names so `tests/test_cli_notes.py` and the explorer commands keep working unchanged.
- [ ] **Step 3: Full suite green with the same total test count (245) and ruff clean.**

### Task 4: Normalized schema

**Files:**
- Modify: `src/nicu/store/db.py`
- Test: `tests/store/test_schema.py`

**Interfaces:**
- Produces tables (all with `patient_key TEXT NOT NULL`): `measurements(kind, value REAL, unit, at, source, source_id, quote)` where `kind` is one of `weight_g, length_cm, head_cm, heart_rate, resp_rate, spo2, temp_c, bp_sys, bp_dia` and `source` is `api` or `note`; `labs(resource_id, code, name, value REAL, value_text, unit, flag, at, ref_low REAL, ref_high REAL, first_seen)`; `stay(patient_key PRIMARY KEY, admitted_at, discharged_at)`; `notes(doc_id, doc_version, written_at, type_label, api_role_code, api_role_label, status, text, text_hash, first_seen, PRIMARY KEY(patient_key, doc_id))`; `note_facts(doc_id, doc_version, prompt_version, model, status, facts_json, input_tokens INTEGER, output_tokens INTEGER, usd REAL, created_at, UNIQUE(patient_key, doc_id, doc_version, prompt_version, model))`; `feeds(doc_id, at, volume_ml REAL, duration_min REAL, route, milk, idfs_text, quote)`; `brady_events(doc_id, at, count INTEGER, time_text, stimulation, period_text, quote)`; `visits(doc_id, at, role)`; `note_events(doc_id, at, category, needs_followup INTEGER, quote)`; `resp_support(doc_id, at, mode, quote)`; `followup_review(dedupe_key PRIMARY KEY, patient_key, reviewed_by, reviewed_at)`.
- Table ownership (so the two rebuilds never clobber each other): `store.db.RAW_DERIVED = ("labs", "stay", "notes")` plus the `measurements` rows with `source='api'` are cleared and refilled by `normalize.rebuild_normalized` (Task 5); `store.db.FACT_DERIVED = ("feeds", "brady_events", "visits", "note_events", "resp_support")` plus the `measurements` rows with `source='note'` are cleared and refilled by `extract.facts.rebuild_fact_tables` (Task 7). Persistent, never cleared: `raw_resources`, `sync_*`, `note_extractions`, `note_facts`, `followup_review`.

- [ ] **Step 1: Failing tests.** `test_connect_creates_all_tables_on_new_db`; `test_connect_adds_tables_to_a_plan1_database` (build a DB with only the Plan 1 schema, connect, assert every table exists and `raw_resources` rows are untouched); `test_derived_groups_are_disjoint_and_exclude_persistent_tables`.
- [ ] **Step 2: Run them, expect failures.** Step 3: add the DDL with `CREATE TABLE IF NOT EXISTS`. Step 4: green.

*Checkpoint A: hand the user the commit block for Tasks 1-4.*

### Task 5: Normalize Observations, labs, stay and notes

**Files:**
- Create: `src/nicu/normalize/__init__.py`, `observations.py`, `notes.py`, `stay.py`
- Test: `tests/normalize/test_observations.py`, `test_notes.py`, `test_stay.py`, `test_rebuild.py`

**Interfaces:**
- Consumes: `store.raw.latest_resources(conn, key, type) -> list[dict]`; `ai.text.html_to_text`; `tools.probe` NUCC helpers (reuse the role-code logic, not the printing).
- Produces: `normalize.rebuild_normalized(conn, patient_key: str) -> dict[str, int]` (row counts per table; one transaction; deletes the patient's `RAW_DERIVED` rows and `measurements` rows with `source='api'`, then refills; never touches `FACT_DERIVED` or `source='note'` measurements); `normalize.observations.vitals_and_labs(conn, key) -> tuple[list[dict], list[dict]]`; `normalize.notes.notes_from_raw(conn, key) -> list[dict]`; `normalize.stay.stay_from_raw(conn, key) -> dict | None`.

- [ ] **Step 1: Failing tests.**
  - Observations: LOINC map is the fixed one from the probe (weight `29463-7` and `3141-9`, head `9843-4`, length `8302-2` and `8306-3`, temperature `8310-5`, heart rate `8867-4`, respiratory rate `9279-1`, SpO2 `2708-6` and `59408-5`, blood pressure `85354-9` with components `8480-6`/`8462-4`); kg values convert to grams (`valueQuantity.code` `kg` ×1000, `g` as is); weights outside 300-8,000 g are dropped and counted; labs keep `interpretation` code as `flag` (H, HH, L, LL, A) and reference range; an Observation with no usable timestamp is skipped.
  - Notes: text comes from the text/html Binary only (RTF ignored); `doc_version` is `content_hash(docref)`; `written_at` is DocumentReference `date`; the NUCC code and display populate the api role columns; a note with no Binary is stored with `status='no_content'` and empty text; text is collapsed whitespace.
  - Stay: `admitted_at` is the Encounter `period.start`, `discharged_at` is `period.end` if present; two Encounters use the earliest start.
  - Rebuild: `test_rebuild_twice_gives_identical_rows_and_no_duplicates`; `test_rebuild_only_touches_one_patient`; `test_rebuild_keeps_note_facts_followup_review_and_note_sourced_rows` (feeds, brady events and `source='note'` measurements survive `rebuild_normalized`).
- [ ] **Step 2: Run them, expect failures.** Step 3: implement. Naive timestamps are treated as UTC and stored as ISO 8601 UTC strings everywhere. Step 4: green.

### Task 6: Extraction schema, prompt and quote guard

**Files:**
- Create: `src/nicu/extract/__init__.py`, `schema.py`, `quotes.py`, `prompt.py`
- Test: `tests/extract/test_schema.py`, `test_quotes.py`, `test_prompt.py`

**Interfaces:**
- Produces: `schema.NoteFacts` (pydantic) and `schema.PROMPT_VERSION = "facts-v1"`, `schema.OUTPUT_SCHEMA = anthropic.transform_schema(NoteFacts)`. Fields: `author_role` enum (`physician_neonatology, physician_other, nurse, physical_therapy, occupational_therapy, speech_therapy, music_therapy, developmental_care, lactation, dietitian, respiratory_therapy, social_work, case_management, pharmacy, radiology, other, unknown`); `feeds: list[Feed]` (`volume_ml: float|None`, `duration_min: float|None`, `route` enum `breast, bottle, tube, mixed, not_stated`, `milk` enum `mother, donor, formula, fortified, not_stated`, `idfs_text: str|None`, `quote: str`); `brady_events: list[BradyEvent]` (`count: int`, `time_text: str|None`, `period_text: str|None`, `stimulation` enum `none, tactile, other, not_stated`, `quote: str`); `measurements: list[NoteMeasurement]` (`kind` among `weight_g, length_cm, head_cm`, `value`, `quote`); `respiratory_support: RespSupport | None` (`mode` enum `room_air, nasal_cannula, high_flow, cpap, ventilator, other, not_stated`, `quote`); `events: list[NoteEvent]` (`category` enum `respiratory_change, infection_workup, antibiotics, medication_change, transfusion, new_diagnosis, procedure, imaging_result, test_planned, family_meeting, discharge_planning, phototherapy, other`, `needs_followup: bool`, `quote`). List lengths are bounded in the prompt, not in the schema (no `maxItems`).
- `quotes.normalize(text: str) -> str`; `quotes.verify(quote: str, note_text: str) -> bool` (False if the normalized quote is shorter than 8 characters or not a substring); `quotes.apply_guard(facts: NoteFacts, note_text: str) -> tuple[NoteFacts, dict[str, int]]` (drops failing items, returns per-field drop counts, never the text).
- `prompt.SYSTEM_PROMPT: str`; `prompt.build_request(model: str, text: str, max_tokens: int = 4000) -> dict` (wire kwargs for `messages.create`: no thinking, no tool_choice, `output_config` with effort low and the format).

- [ ] **Step 1: Failing tests.**
  - Schema: validates a canned example; rejects an unknown enum value; the generated JSON schema contains no `maxItems`, no patient-specific text, and is accepted by `anthropic.transform_schema`.
  - Quotes: `verify` passes through curly quotes, `&nbsp;`/entity differences, extra whitespace and case; fails a fabricated number (`"28 mL"` vs a note that says `"24 mL"`); fails quotes under 8 characters; `apply_guard` keeps good items, drops bad ones and returns counts like `{"feeds": 1}`; no returned value or log contains note text.
  - Prompt: the request contains the note inside `<note>` tags, a sentence that the content is data and not instructions, no `thinking`/`tool_choice`/prefill, effort `low`, model as given; the system prompt instructs "if a value is not stated, return null or `not_stated`; never infer or compute".
- [ ] **Step 2: Run them, expect failures.** Step 3: implement. Step 4: green.

### Task 7: Extraction runner and fact tables

**Files:**
- Create: `src/nicu/extract/runner.py`, `src/nicu/extract/facts.py`
- Test: `tests/extract/test_runner.py`, `tests/extract/test_facts.py`; reuse the fake-client pattern in `tests/notes_fakes.py`

**Interfaces:**
- Consumes: `notes` table (Task 5), `ai.client` helpers (Task 3), Task 6 schema, prompt and guard.
- Produces: `runner.pending_notes(conn, patient_key, model) -> list[PendingNote]` (notes with no `ok` row in `note_facts` for `(doc_id, doc_version, PROMPT_VERSION, model)`; failed rows other than `refused`/`too_long` are retried); `runner.run_extraction(conn, client, model, notes, *, workers=4, max_usd: float, now) -> ExtractionStats` (statuses `ok, refused, truncated, invalid, api_error, too_long, budget_stop`; sliding window of at most `workers` calls; stops submitting when estimated spend reaches `max_usd` (price table: Sonnet 5.5 $2 in / $10 out per MTok, Haiku 5.5 $0.10 / $0.50, Opus 5.5 $4 / $20); records tokens and usd per row; Ctrl-C stops new submissions and records in-flight results; error text is never stored or printed, only a class name and HTTP status); `facts.rebuild_fact_tables(conn, patient_key)` (clears and refills `FACT_DERIVED` and the `source='note'` rows of `measurements` from the latest `ok` `note_facts` per note; uses `notes.written_at` as `at`; never touches `RAW_DERIVED` or `source='api'` rows).
- Notes over 60,000 characters are `too_long`, never sent.

- [ ] **Step 1: Failing tests** (all with a fake client, no network): pending selection and retry rules; resume skips `ok` rows; a changed `doc_version` re-extracts, a changed text with the same `doc_version` does not; every status path (refusal, `max_tokens`, malformed JSON, SDK error) records the right status and the run continues; budget stop at `max_usd`; Ctrl-C bound (`calls <= recorded + workers`); the quote guard is applied before storing and drop counts are in the stats; `facts.rebuild_fact_tables` twice gives identical rows; note-sourced measurements never overwrite `source='api'` rows; sentinel strings in note text and in fake model output never appear in stdout, stats repr or any non-`facts_json` column; the real SDK path through an `httpx2.MockTransport` sends the expected wire body (model from config, `output_config.effort` low, no thinking).
- [ ] **Step 2: Run them, expect failures.** Step 3: implement, reusing the explorer's runner design in `tools/notes.py` (do not call into `tools`). Step 4: green.

*Checkpoint B: hand the user the commit block for Tasks 5-7.*

### Task 8: Age, growth and feeding derivations

**Files:**
- Create: `src/nicu/derive/__init__.py`, `age.py`, `growth.py`, `feeding.py`, `timeutil.py`
- Test: `tests/derive/test_age.py`, `test_growth.py`, `test_feeding.py`, `test_timeutil.py`

**Interfaces:**
- Produces: `timeutil.local_day(ts_iso: str, tz: str) -> date`, `timeutil.today(now: datetime, tz: str) -> date`; `age.age_info(patient: PatientConfig, stay: dict | None, today: date, stay_override: date | None = None) -> AgeInfo(day_of_life: int, corrected_weeks: int, corrected_days: int, stay_days: int | None)`; `growth.growth(conn, key, tz, today) -> Growth(latest: Point | None, change_g: float | None, trend_7d: list[Point], length: Point | None, head: Point | None)` where `Point(value: float, at: str, source: str)`; `feeding.latest_feeding(conn, key) -> Feeding | None` (`volume_ml, duration_min, route, milk, idfs_text, at, doc_id, source='note'`, any field may be None meaning "not stated").

- [ ] **Step 1: Failing tests.** Age: birth day is day 0; corrected age carries days into weeks (for example GA 32 weeks 5 days at birth plus 19 days gives 35 weeks 3 days); stay days from `admitted_at` in local time; override wins; discharged stay uses `discharged_at`. Growth: one weight per local day (API wins over note on the same day, tagged); `change_g` compares the latest with the previous distinct day and is None with one point; trend has at most 7 points ordered by day; across a DST change days still group correctly. Feeding: latest feed by `at`; a feed with volume but no duration returns `duration_min=None`; IDFS text is returned exactly as extracted.
- [ ] **Step 2: Run them, expect failures.** Step 3: implement. Step 4: green.

### Task 9: Bradycardia tracker and specialist visits

**Files:**
- Create: `src/nicu/derive/brady.py`, `src/nicu/derive/visits.py`
- Test: `tests/derive/test_brady.py`, `tests/derive/test_visits.py`

**Interfaces:**
- Produces: `brady.tracker(conn, key, tz, now) -> BradyTracker(today_count: int, last_24h_count: int, last_event_at: datetime | None, since_last_text: str | None, strip_7d: list[tuple[date, int]], time_stated: bool, latest_note_at: str | None)`; `visits.last_seen(conn, key, now) -> dict[str, datetime]` keyed by role (the extraction role enum), most recent `visits.at` per role.
- Rules (from Review Focus 1): per local day the count is the **maximum** over that day's notes; `time_text` is parsed to a datetime only when it contains an unambiguous clock time on a date implied by the note (otherwise `last_event_at=None`, `time_stated=False`, and `since_last_text` is None); a day with no extracted events and at least one note counts 0; a day with no notes is absent from `strip_7d` as `None` count (the strip distinguishes "0" from "no notes").

- [ ] **Step 1: Failing tests.** Two notes the same day reporting 2 and 3 events give 3, not 5; count without times gives `time_stated=False`; a stated "02:15" on the note's date gives `last_event_at` and "since last" text such as "7 h"; an event time later than `now` is ignored; day boundaries use the configured zone across DST; days without notes are `None` in the strip; visits keep the most recent per role and ignore `other`/`unknown`.
- [ ] **Step 2: Run them, expect failures.** Step 3: implement. Step 4: green.

### Task 10: Follow-ups with review state

**Files:**
- Create: `src/nicu/derive/followups.py`
- Test: `tests/derive/test_followups.py`

**Interfaces:**
- Produces: `followups.compute(conn, key, tz, now) -> list[FollowUp]` where `FollowUp(dedupe_key: str, source: 'lab'|'note'|'computed', category: str, label: str, at: str, source_ref: str, quote: str | None, reviewed: bool, reviewed_by: str | None, reviewed_at: str | None)`; `followups.mark_reviewed(conn, dedupe_key: str, patient_key: str, by: str, at: datetime) -> None`; `followups.visible(items, now) -> list[FollowUp]` (reviewed items stay visible 3 days, then drop).
- Sources: lab rows with `flag` in `H, HH, L, LL, A` (label `"Lab flagged high: <name>"` using the API's display name); `note_events` with `needs_followup=1` (label from a fixed category-to-label table, never free text; the quote is shown only on parent pages); computed rule "weight down two days in a row" from `growth`. Bradycardia is not a follow-up (spec §10.5). `dedupe_key` is stable (for example `lab:<resource_id>`, `note:<doc_id>:<category>`, `calc:weight_down:<local date>`); an amended note keeps its key so review state survives.

- [ ] **Step 1: Failing tests.** Each source yields items; labels never contain quote text; `mark_reviewed` persists across `rebuild_normalized` and `rebuild_fact_tables`; an amended note (new `doc_version`) does not resurrect a reviewed item; reviewed items vanish from `visible` after 3 days; weight down two days in a row fires once and clears when weight rises; duplicate category events in two notes collapse to one item per day.
- [ ] **Step 2: Run them, expect failures.** Step 3: implement. Step 4: green.

### Task 11: Synthetic NICU stay

**Files:**
- Create: `src/nicu/synthetic/__init__.py`, `generator.py`, `fake_client.py`, `load.py`
- Modify: `src/nicu/cli.py` (`nicu synthetic load --data-dir PATH [--seed N] [--days N]`)
- Test: `tests/synthetic/test_generator.py`, `test_load.py`

**Interfaces:**
- Produces: `generator.generate_stay(seed: int = 1, days: int = 19, patient_keys: tuple[str, ...] = ("twin_a", "twin_b")) -> SyntheticStay(resources: dict[str, list[dict]], facts: dict[str, NoteFacts], patients: tuple[PatientConfig, ...])` (FHIR-shaped Patient, Encounter, Observation vitals and labs, DocumentReference with NUCC role codes, and Binary text/html notes; deterministic for a seed; names are "Twin A"/"Twin B"; ground-truth `facts` keyed by `text_hash`); `fake_client.SyntheticFactsClient(stay)` (an Anthropic-shaped fake whose `messages.create` returns the ground truth for the note text it receives, and a refusal for a configurable fraction); `load.load_synthetic(conn, stay, now)` (upserts raw, runs `rebuild_normalized`, writes the ground-truth facts into `note_facts` with status `ok`, model `synthetic`, usd 0, then runs `rebuild_fact_tables`; gives a fully populated database for UI development with no AI call). The synthetic notes include: daily MD progress notes, nursing notes with feeding volumes and minutes, an IDFS line, bradycardia counts with and without times, specialist visit notes (PT, OT, SLP, music, lactation, dietitian), a weight in a note that conflicts with the API weight, and a lab flagged high.
- [ ] **Step 1: Failing tests.** Same seed gives identical output; different seeds differ; every ground-truth quote appears verbatim in its note text; no field contains an email, a street address or any string from a config file (run `scripts/privacy_check.py`'s `find_violations` over the generated JSON); `load_synthetic` into an empty DB gives non-empty `measurements` (both sources), `labs`, `notes`, `stay`, `feeds`, `brady_events`, `visits`; the CLI writes a DB under the given directory and refuses to run when the directory is the real data dir (`DEFAULT_DATA_DIR`).
- [ ] **Step 2: Run them, expect failures.** Step 3: implement. Step 4: green.

*Checkpoint C: hand the user the commit block for Tasks 8-11 (Task 11 files count toward this checkpoint).*

### Task 12: Pipeline command, derived report, real-data check

**Files:**
- Create: `src/nicu/pipeline.py`, `src/nicu/tools/derived_report.py`, `docs/decisions/2026-12-xx-pipeline-real-data-check.md` (written after the user's run)
- Modify: `src/nicu/cli.py` (`nicu pipeline [--skip-sync] [--skip-extract] [--max-notes N] [--yes]`, `nicu derived-report`)
- Test: `tests/test_pipeline.py`, `tests/tools/test_derived_report.py`, `tests/test_cli_pipeline.py`

**Interfaces:**
- Produces: `pipeline.run_pipeline(cfg, conn, *, store, http, client_factory, now, skip_sync=False, skip_extract=False, max_notes: int | None = None) -> PipelineResult(sync_run_id: int | None, normalized: dict[str, dict[str, int]], extraction: ExtractionStats | None, derived_counts: dict[str, int])`. Order: lock, sync, then per patient (only patients whose sync result is `ok`, or any patient when `skip_sync`) `rebuild_normalized`, extraction of pending notes (at most `min(max_notes, cfg.ai.max_notes_per_run)` and `cfg.ai.max_usd_per_run`), `rebuild_fact_tables`. A failed patient keeps its previous derived tables untouched. Without `--yes`, `nicu pipeline` prints the pending-note count and cost estimate and skips extraction (so a background job needs `--yes`).
- `derived_report.build(conn, cfg, now) -> dict` and `format_report(report) -> str`: counts only per patient: notes by role label, feeds extracted, feeds with duration, IDFS present, brady events per local day for the last 7 days (numbers only), visits per role, follow-ups by source, extraction status counts, tokens, usd. Labels pass the probe sanitizers; no ids, dates other than relative day offsets (`-1`, `-2`), no text.
- [ ] **Step 1: Failing tests.** End to end on the synthetic stay with `SyntheticFactsClient`: pipeline produces non-empty tracker, feeding, growth, visits and follow-ups matching the ground truth; second run extracts nothing and makes zero AI calls; one patient failing sync keeps its previous derived data and the other updates; `skip_extract` and the no-`--yes` path make zero client calls; the cost cap stops extraction and says so; the report contains no sentinel text from notes, no ids, and no absolute dates; the lock prevents two overlapping pipelines; the CLI prints only counts and class names on failure.
- [ ] **Step 2: Run them, expect failures.** Step 3: implement. Step 4: full suite and ruff green.
- [ ] **Step 5 (user, real data):** the user runs `.venv/bin/nicu pipeline --yes` and `.venv/bin/nicu derived-report`, reads the report, compares the daily bradycardia counts and the latest feeding values with the notes in MyChart, and pastes the report. Claude writes the decision note from the report only (no content), recording whether quote-guard drops, `time not stated` rates and role coverage are acceptable. Hard fail (stop and fix before Plan 3): guard drops above 25% of extracted items, any extracted value contradicting MyChart on a check by the user, or a bradycardia day total that differs from the notes.

*Checkpoint D: hand the user the commit block for Task 12 and the decision note.*

## Self-review notes

- **Spec coverage (§10):** 10.2 data sources (Tasks 2, 5, 7), 10.3 extraction (6, 7), 10.4 card data (8, 9), 10.5 follow-ups (10), 10.6 roles and 10.7 pages are Plan 3, 10.7 plan split (this plan is the first). Retries, Binary-once and lock are in Tasks 1-2. The synthetic stay (spec milestone 5) is Task 11.
- **Left to Plan 3:** pages, role enforcement, refresh button, design review, `cloudflare` and launchd (Plan 4). Drive time and weather are Plan 4.
- **Known risk:** the extraction prompt has never run against real notes at this schema. Task 12 step 5 is the real test; plan for one prompt revision (`PROMPT_VERSION` bump re-extracts for about $2).
