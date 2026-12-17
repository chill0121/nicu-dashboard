# Web App (Plan 3) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A local FastAPI + HTMX app that shows both twins on an overview page and a detail page per twin, with one access role, a Refresh button, and a checked daily AI summary of each twin's whole stay.

**Architecture:** `nicu.web` is a thin layer (identity carries a role; routes check it). `nicu.web.views` turns the existing derive modules into plain dataclasses (view models) that templates render; routes only call views and render. The summary lives in `nicu.summary` (input builder, prompt, schema, guard, store, runner), is run by `nicu summarize`, and the page only reads the stored row. Everything is developed and tested on synthetic data.

**Tech Stack:** Python 3.13, FastAPI, Jinja2, HTMX (vendored), uvicorn, SQLite (existing), anthropic SDK (existing), pytest + FastAPI TestClient.

**Spec:** `docs/superpowers/specs/2026-12-07-nicu-dashboard-design.md` (§6.7 pages, §10.4 overview card, **§11 wins**: one role, daily summary). Real-data findings: `docs/decisions/2026-12-16-pipeline-real-data-check.md`. Design principles: `docs/design/principles.md`.

## Global Constraints

- Public repo: no real names, emails, addresses, birth dates, domain, or any real note text in code, tests, fixtures, docs or commit messages. Examples use "Twin A", "Twin B", "Parent 1".
- Subagents and tests never read the real database, real config, or Keychain, and never call the real API. Tests use the fake client and the synthetic loader. Do not stage or commit.
- The app binds `127.0.0.1` only. Identity: header `Cf-Access-Authenticated-User-Email` when deployed; a dev setting picks a fake user locally. An email not in the config is "not allowed" (403) on every route, including `/healthz`-excluded routes (only `/healthz` is open).
- Two roles, one view (spec §11.1): `parent` and `family` both see every page. Only `parent` may POST to `/refresh`, `/patient/{key}/summary` (Regenerate) and `/patient/{key}/followup/{dedupe_key}/review`; `family` gets 403 on those routes (server-side) and the buttons are absent from the page. A review records the display name.
- A value the notes do not state is shown as "not stated" and never computed or guessed. Values from notes carry the tag "from note"; the tracker is tagged "from notes, may be incomplete". "Since last event" is shown as hours only when a clock time exists, otherwise "last recorded N days ago" (the derive layer already returns this text; the view must not rebuild it).
- Time zone from `cfg.timezone` (America/Los_Angeles). All displayed times are local; stored times are UTC.
- Wire schemas sent to the model have **no nullable fields** (`anyOf`): the API rejects them as "compiled grammar too large". Use `-1` / `""` sentinels and convert on parse, as `nicu.extract.schema` does. A test must assert no `anyOf` in every schema sent to the API, and one real call on a synthetic prompt is part of verification for any schema change.
- Printed or logged output outside the web pages is counts-only. Note text appears only inside page responses, never in logs or exception messages.
- Mobile first: usable at 360 px wide; both twins stack on a phone. No JavaScript build step. HTMX is vendored under `src/nicu/web/static/` (no CDN).
- Dependencies are added to `pyproject.toml` and installed into the project `.venv` only.

## Review Focus

1. Twin A's data must never appear on Twin B's page: every query is keyed by `patient_key`, including follow-up review (a review of one twin's item must not hide the other's item with the same dedupe key). Test with two twins that share a quote.
2. A brand-new day with no notes yet, a twin with no weight, no feeding order, no brady rows, or no labs: every card and section renders "not stated" or an empty state, never a 500 and never a blank gap.
3. Refresh pressed twice, from two phones, or while a scheduled run holds the sync lock: one run only, the second click shows "already running", and the page never shows "updated" for a failed run.
4. A stale page: the "Updated" time and "through <newest note>" label are always visible, and a failed last run is shown as a failure with the time of the last success.
5. The summary must not show an unsupported claim: a reference that does not exist, a number not in its source, or an unreviewed `refused`/`truncated` response all result in "no summary yet" with the last good one kept, never partial or invented text.

---

## File Structure

- `pyproject.toml` (modify): add `fastapi`, `uvicorn`, `jinja2`, `python-multipart`.
- `src/nicu/config.py` (modify): `[web]` section (`users`, `dev_user`, `refresh_cooldown_s`), `SummaryConfig` in `[ai]`.
- `src/nicu/web/__init__.py`, `app.py` (create): `create_app(cfg, conn_factory, clock)`, middleware for identity, routes.
- `src/nicu/web/auth.py` (create): `Identity`, `resolve_identity(request, cfg)`.
- `src/nicu/web/views.py` (create): `OverviewVM`, `DetailVM`, `build_overview(...)`, `build_detail(...)`.
- `src/nicu/web/charts.py` (create): server-side inline SVG sparkline and bar chart.
- `src/nicu/web/refresh.py` (create): background refresh runner with lock and cooldown.
- `src/nicu/web/templates/`, `static/` (create): base, overview, detail, partials, CSS tokens, vendored htmx.
- `src/nicu/summary/` (create): `timeline.py`, `inputs.py`, `schema.py`, `prompt.py`, `guard.py`, `store.py`, `runner.py`.
- `src/nicu/store/db.py` (modify): `summaries` table.
- `src/nicu/cli.py` (modify): `nicu serve`, `nicu summarize`.
- `src/nicu/synthetic/load.py` (modify): also writes a synthetic `config.toml`.
- `tests/web/`, `tests/summary/` (create).

---

### Task 1: Web config, identity and app skeleton

**Files:**
- Modify: `pyproject.toml`, `src/nicu/config.py`, `src/nicu/cli.py`
- Create: `src/nicu/web/__init__.py`, `src/nicu/web/auth.py`, `src/nicu/web/app.py`
- Test: `tests/web/test_auth.py`, `tests/web/test_app_skeleton.py`, `tests/test_config_web.py`

**Interfaces:**
- Produces: `WebConfig(users: dict[str, UserConfig], dev_user: str | None, refresh_cooldown_s: int = 300)` and `Config.web: WebConfig` (default empty), `UserConfig(name: str, role: Literal["parent", "family"])`; `users` maps lowercase email to `UserConfig`. `Identity(email: str, name: str, role: str)`. `require_parent(identity) -> None` raises 403 for family. `resolve_identity(headers: Mapping[str, str], web: WebConfig, deployed: bool) -> Identity | None`: deployed uses the Access header; not deployed uses `dev_user` (an email key of `users`); `None` when missing or not in `users`. `create_app(cfg: Config, *, conn_factory: Callable[[], sqlite3.Connection], clock: Callable[[], datetime] = utcnow, deployed: bool = False) -> FastAPI`. `nicu serve [--config PATH] [--port 8000] [--deployed]` binds `127.0.0.1`.

- [ ] **Step 1: Write failing tests**
  - config: a `[web]` table parses `users` (`{ "a@example.com" = { name = "Parent 1", role = "parent" } }`), lowercases emails, rejects a non-string name or an unknown role with `ConfigError`, and a config without `[web]` has an empty `WebConfig`.
  - auth: `resolve_identity` returns the user for the header (case-insensitive), `None` for an unknown email, `None` for a missing header when deployed, and the dev user when not deployed; the dev user must exist in `users` or `resolve_identity` returns `None`.
  - app: `GET /healthz` returns 200 without identity; `GET /` and `GET /patient/twin_a` return 403 without a known identity and 200 with one (`/` may return a stub page in this task); an unknown email returns 403 and the response body contains neither the email nor any config value.
- [ ] **Step 2: Run to confirm failures** (`pytest tests/web tests/test_config_web.py -q`).
- [ ] **Step 3: Implement** the config dataclasses and parsing in the existing `config.py` style; `auth.py`; `create_app` with a middleware that resolves identity once and stores it on `request.state.identity`; routes `/healthz` and stub `/`. `nicu serve` runs `uvicorn` on host `127.0.0.1` (never `0.0.0.0`; a test asserts the host argument).
- [ ] **Step 4: Run tests, ruff, privacy check** (`python3 scripts/privacy_check.py`). Expected: all pass.

### Task 2: Synthetic config and a runnable dev app

**Files:**
- Modify: `src/nicu/synthetic/load.py`, `src/nicu/cli.py`
- Test: `tests/synthetic/test_load_config.py`

**Interfaces:**
- Consumes: Task 1 `WebConfig`.
- Produces: `nicu synthetic load --data-dir D` also writes `D/config.toml` (patients "Twin A"/"Twin B" with invented birth dates, `[web]` with one parent and one family user (`example.com` emails, roles `parent` and `family`), `dev_user = "parent1@example.com"`, `data_dir = D`, the synthetic `keychain_service`), loadable by `load_config`. `nicu serve --config D/config.toml` starts the app on the synthetic data. The loader refuses a real data dir exactly as it does now.

- [ ] **Step 1: Write failing tests:** the written config loads with `load_config` and has two patients matching the synthetic data's `patient_key`s; the emails use the reserved `example.com` domain; running it twice is idempotent.
- [ ] **Step 2: Run to confirm failure.**
- [ ] **Step 3: Implement** the writer (a template string; no secrets; file mode 0600).
- [ ] **Step 4: Run tests and ruff.**

### Task 3: View models: overview

**Files:**
- Create: `src/nicu/web/views.py`
- Test: `tests/web/test_views_overview.py`

**Interfaces:**
- Consumes: `age.age_info`, `growth.growth`, `feeding.feeding_card`, `brady.tracker`, `visits.last_seen`, `followups.compute/visible`, `labs` and `resp_support`/`note_events` tables, `cfg.timezone`.
- Produces: `build_overview(conn, cfg, now) -> OverviewVM` with `updated_at_text: str`, `last_run_ok: bool`, `last_success_text: str | None`, `followup_count: int`, `cards: list[TwinCardVM]`. `TwinCardVM`: `key, label, age_text, stay_text, weight_text, weight_change_text, trend: list[float]`, `length_head_text, feeding_text (order: "ordered ..."; intake; IDFS), brady_text, brady_strip: list[tuple[str, int | None, str]]` (day label, count, flag), `resp_text, visits: list[tuple[str, str]]` (specialty, "today"/"yesterday"/"N days ago"), `new_results_text, notable_text, followups: list[FollowUpVM]`, and `tags: dict[str, str]` mapping each field to `"from note"`, `"measured"` or `""`. Every text field is a non-empty string ("not stated" when absent).

- [ ] **Step 1: Write failing tests on the synthetic stay (via `synthetic.load`):** day-of-life and corrected age text; weight with signed change; a twin with no weight shows "not stated"; the brady text equals the tracker's own text; since-last-event text comes straight from `BradyTracker.since_last_text` (a test with count-only data must contain "last recorded", never "hours"); `visits` ordered most recent first and rendered relative to `now`; the follow-up count equals `len(visible(...))` and does not count reviewed items.
- [ ] **Step 2: Run to confirm failures.**
- [ ] **Step 3: Implement** the builders as pure functions over a connection; formatting helpers (`fmt_weight`, `fmt_rel_day`) in the same module.
- [ ] **Step 4: Run tests and ruff.**

### Task 4: View models: detail

**Files:**
- Modify: `src/nicu/web/views.py`
- Test: `tests/web/test_views_detail.py`

**Interfaces:**
- Produces: `build_detail(conn, cfg, key, now) -> DetailVM` with `header` (same age and stay fields as the card), `summary: SummaryVM | None` (Task 9), `followups: list[FollowUpVM]` (`dedupe_key, label, category, source_text, reviewed, reviewed_by_text, quote_available`), `growth: GrowthVM` (series for weight, length, head as `list[tuple[date, float]]`), `feeding: FeedingVM` (order, latest feed, IDFS, intake, and a per-day intake series), `brady: BradyVM` (7 to 14 day flags with counts and flags), `labs: list[LabVM]` (new first, flag, trend), `notes: list[NoteVM]` (`doc_id, written_local, type_label, role_label, preview` of at most 200 characters, `version_count`). `build_note(conn, key, doc_id) -> NoteVM | None` returns the full text. An unknown `key` raises `KeyError`.

- [ ] **Step 1: Write failing tests:** a twin's detail contains only that twin's rows (two twins sharing one quote); follow-up `reviewed_by_text` shows the display name; notes are newest first and the preview never exceeds 200 characters; `build_note` for a note of the other twin returns `None`.
- [ ] **Step 2: Run to confirm failures.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run tests and ruff.**

### Task 5: Charts (server-side SVG)

**Files:**
- Create: `src/nicu/web/charts.py`
- Test: `tests/web/test_charts.py`

**Interfaces:**
- Produces: `sparkline(values: list[float], *, width: int = 120, height: int = 28) -> str` and `line_chart(points: list[tuple[date, float]], *, unit: str, width: int = 320, height: int = 140) -> str` and `bar_strip(days: list[tuple[str, int | None, str]]) -> str`; each returns an `<svg>` string with `role="img"` and an `aria-label` that states the first and last value and the count, and never raises on empty, one-point or constant input (returns an "no data" `<svg>` or `""` for sparkline). All numbers in labels come from the data.

- [ ] **Step 1: Write failing tests:** empty, one point, two points, constant series, a gap day (`None`) in `bar_strip`, the `aria-label` content, and no `NaN` in the output.
- [ ] **Step 2: Run to confirm failures.**
- [ ] **Step 3: Implement** with plain string building; escape every label with `html.escape`.
- [ ] **Step 4: Run tests and ruff.**

### Task 6: Base template, design tokens and the overview page

**Files:**
- Create: `src/nicu/web/templates/base.html`, `overview.html`, `_card.html`, `src/nicu/web/static/app.css`, `src/nicu/web/static/htmx.min.js` (pinned version; record its version and SHA-256 in `static/VENDOR.md`)
- Modify: `src/nicu/web/app.py`
- Test: `tests/web/test_overview_page.py`

**Interfaces:**
- Consumes: Task 3 `build_overview`, Task 5 `sparkline`/`bar_strip`.
- Produces: `GET /` renders the status line (Updated time, Refresh button placeholder wired in Task 8, "Drive time and weather: not set up yet" until Plan 4), the follow-up banner and one card per twin (stacked on phones, two columns from 720 px). Jinja autoescape stays on; no `|safe` except the SVG strings returned by `charts`. CSS uses custom properties for color, spacing and type (light and dark via `prefers-color-scheme`), and meets WCAG AA contrast.

- [ ] **Step 1: Write failing tests:** page contains both twin labels, "from note" tags next to feeding, the brady text and "from notes, may be incomplete"; a twin with nothing stated renders "not stated" in each field; a note whose text contains `<script>alert(1)</script>` and `</note>` placed in a follow-up label does not appear unescaped; the page contains no `http://` or `https://` URL to another host (no CDN); the response sets `Cache-Control: no-store`.
- [ ] **Step 2: Run to confirm failures.**
- [ ] **Step 3: Implement** templates and CSS following `docs/design/principles.md` (read it first); card order exactly as spec §10.4.
- [ ] **Step 4: Run tests and ruff.**
- [ ] **Step 5: Design review checkpoint.** Dispatch the design reviewer on the overview at 360, 768 and 1200 px against the principles; fix its findings before Task 7.

### Task 7: Detail page, follow-up review and note view

**Files:**
- Create: `src/nicu/web/templates/detail.html`, `_followups.html`, `_note.html`
- Modify: `src/nicu/web/app.py`
- Test: `tests/web/test_detail_page.py`, `tests/web/test_review_and_notes.py`

**Interfaces:**
- Consumes: Task 4 `build_detail`, `build_note`; `followups.mark_reviewed`.
- Produces: `GET /patient/{key}` (404 for an unknown key), `GET /patient/{key}/note/{doc_id}` (full text in a `<pre>` with `white-space: pre-wrap`, 404 when the note belongs to another twin), `POST /patient/{key}/followup/{dedupe_key}/review` (HTMX, returns the updated follow-up partial; records the identity's display name; 404 when the key is not that twin's item). Section order: header, summary slot, To follow up on, Growth, Feeds, Test results, Care team notes (spec §6.7).

- [ ] **Step 1: Write failing tests:** each section renders on synthetic data and on an empty twin; a parent sees the "Mark reviewed" button, a family user sees none and gets 403 on the POST (nothing changes); marking reviewed shows the display name and fades the item; marking Twin A's item through Twin B's URL returns 404 and changes nothing; the full-note route escapes HTML in the note text; every route returns 403 for an unknown email.
- [ ] **Step 2: Run to confirm failures.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run tests and ruff.**
- [ ] **Step 5: Design review checkpoint** on the detail page at 360 and 1200 px.

### Task 8: Refresh button

**Files:**
- Create: `src/nicu/web/refresh.py`
- Modify: `src/nicu/web/app.py`, `src/nicu/web/templates/base.html`
- Test: `tests/web/test_refresh.py`

**Interfaces:**
- Consumes: `nicu.pipeline` (run with extraction capped by `cfg.ai.max_usd_per_run`) and `nicu.locking.file_lock`.
- Produces: `RefreshRunner(run: Callable[[], int], clock, cooldown_s)` with `start(identity) -> Literal["started", "running", "cooldown"]` and `status() -> RefreshStatus(state: "idle"|"running"|"failed", started_at, finished_at, last_success_at, exit_code)`. `POST /refresh` (parents only; family gets 403 and sees no button, only the status text) returns the status partial; `GET /refresh/status` is polled by HTMX every 3 s only while running. The runner runs `run` in one background thread; a second `start` while running returns "running"; within `refresh_cooldown_s` of the last start it returns "cooldown"; exit code 3 (another run holds the sync lock) is shown as "a scheduled update is running". A failed run shows "Update failed" with the last success time and never "updated".

- [ ] **Step 1: Write failing tests with a fake `run`:** one thread for two quick `start` calls; cooldown; a failed run (exit 1) shows failure and keeps `last_success_at`; exit 3 text; a family identity gets 403 from `POST /refresh` and the page for family has no Refresh button but shows the status and last update; the running state is cleared when `run` raises, and the exception text is never shown.
- [ ] **Step 2: Run to confirm failures.**
- [ ] **Step 3: Implement** with `threading.Lock`; `create_app` takes `refresh_run: Callable[[], int]` (default: the real pipeline) so tests inject a fake.
- [ ] **Step 4: Run tests and ruff.**

### Task 9: Summary storage, schema and input builder

**Files:**
- Modify: `src/nicu/store/db.py`, `src/nicu/config.py`
- Create: `src/nicu/summary/__init__.py`, `timeline.py`, `inputs.py`, `schema.py`, `store.py`
- Test: `tests/summary/test_timeline.py`, `test_inputs.py`, `test_schema.py`, `test_store.py`

**Interfaces:**
- Produces:
  - `summaries` table: `patient_key, local_date, model, prompt_version, status, summary_json, through_note_at, input_tokens, output_tokens, usd, created_at, attempts`, unique on `(patient_key, local_date)`; persistent (never cleared by rebuilds).
  - `SummaryConfig(model: str = "claude-sonnet-5-5", max_usd_per_run: float = 1.0, recent_days: int = 3)` under `[ai]`.
  - `build_timeline(conn, key, tz, now) -> list[TimelineItem]` where `TimelineItem(ref: str, day: date, kind: str, text: str)`; `ref` is a stable short key such as `wt:2026-12-14`, `brady:2026-12-14`, `order:2026-12-14`, `intake:...`, `event:<id>`, `lab:<id>`, `resp:...`. One compact line per item, whole stay, no free note text except the already guarded event quotes.
  - `build_inputs(conn, key, tz, now, recent_days) -> SummaryInputs(timeline, recent_notes: list[NoteInput], first_physician_note, latest_dietitian_note, through_note_at, est_tokens)` where `NoteInput(ref: "note:<doc_id>", written_local, type_label, role_label, text)`; notes in the recent window are all disciplines, newest physician note first, each note truncated at 12,000 characters with a marker.
  - `SummaryFacts` (pydantic, wire schema with **no nullable fields**): `progress`, `concerns`, `goals`, `questions_for_team`, each a list (at most 6) of `SummaryItem(text: str, refs: list[str])`; `OUTPUT_SCHEMA`, `parse_summary(body) -> SummaryFacts` (raises a fixed-message error with no input text, same pattern as `parse_facts`).
  - `store.save(conn, row)`, `store.latest(conn, key) -> StoredSummary | None` (the newest `ok` row), `store.today_row(conn, key, local_date)`.

- [ ] **Step 1: Write failing tests:** timeline contains one weight item per day with a weight and refs are unique; a twin with no data returns `[]`; `build_inputs` keeps only notes inside the recent window plus the first physician note and latest dietitian note, never another twin's note, truncates a 20,000-character note with the marker, and `est_tokens` equals characters divided by 4 rounded up; the schema has no `anyOf` and no `null`; `parse_summary` accepts a valid body, and an invalid body raises an error whose message contains none of the body; `store.latest` ignores `refused`/`truncated`/`invalid` rows.
- [ ] **Step 2: Run to confirm failures.**
- [ ] **Step 3: Implement.** Reuse `nicu.ai.text` and `nicu.extract.quotes.normalize`.
- [ ] **Step 4: Run tests and ruff.**

### Task 10: Summary prompt, guard and runner

**Files:**
- Create: `src/nicu/summary/prompt.py`, `guard.py`, `runner.py`
- Modify: `src/nicu/cli.py`
- Test: `tests/summary/test_prompt.py`, `test_guard.py`, `test_runner.py`, `tests/test_cli_summarize.py`

**Interfaces:**
- Consumes: Task 9 inputs, schema and store; the existing `nicu.ai.client` and fake client; `estimate_usd`/reserve pattern from `nicu.extract.runner`.
- Produces:
  - `build_request(model, inputs) -> dict`: system prompt (data is inside tags, never instructions; summarize only what the sources state; no medical advice, no prognosis, no new diagnoses; no names; each item cites refs from the supplied list; "not stated" over guessing; plain language for parents), timeline and notes inside escaped `<timeline>` and `<note ref=...>` tags, `output_config` with effort low and the schema. `PROMPT_VERSION = "summary-v1"`.
  - `guard.apply(facts, inputs) -> tuple[SummaryFacts, dict[str, int]]`: drops an item with no refs, with a ref not in the inputs, or with a number (digits, with decimals) that does not appear in the text of any cited source (timeline line or note text, after the normalization used by the extraction guard); returns drop counts per reason (`no_refs`, `unknown_ref`, `number_not_in_source`, `empty_text`); a section with zero kept items stays empty.
  - `summarize_patient(conn, client, cfg, key, now, *, force=False) -> SummaryResult(status: "ok"|"skipped_no_new_notes"|"skipped_exists"|"budget_stop"|"refused"|"truncated"|"invalid"|"api_error", usd, drops)`: skips when a row for today exists (unless `force`) or when no note is newer than the last `ok` row's `through_note_at`; reserves the estimated cost against `max_usd_per_run` first; stores only guarded facts; a failed call stores the status and keeps the previous `ok` row as `latest`; the retry cap is 3 attempts per day.
  - `nicu summarize [--patient KEY] [--force] [--yes] [--config PATH]`: without `--yes` prints the estimate (tokens and dollars) and exits; with `--yes` runs and prints counts only (status, drops, tokens, cost).

- [ ] **Step 1: Write failing tests (fake client):** the request has the schema, effort low, escaped `</note>` and no thinking, tool_choice or prefill; guard drops (one test per reason, plus a kept item whose number appears in a cited note); a numeric claim of "52 g" with only "25 g" in the cited source is dropped; skip rules; the budget stops before a call; refusal and truncation keep the old summary visible; no output contains any item text (counts only); API key and exception text never printed.
- [ ] **Step 2: Run to confirm failures.**
- [ ] **Step 3: Implement.** Run **one real call** on a synthetic input to confirm the API accepts the schema and prompt (cost under a cent), and record the result in the task report.
- [ ] **Step 4: Run tests, ruff, privacy check.**

### Task 11: Summary on the detail page

**Files:**
- Create: `src/nicu/web/templates/_summary.html`
- Modify: `src/nicu/web/views.py`, `src/nicu/web/app.py`, `src/nicu/web/refresh.py`
- Test: `tests/web/test_summary_view.py`

**Interfaces:**
- Consumes: Task 9 `store.latest`, Task 10 `summarize_patient`.
- Produces: `SummaryVM(through_text, generated_text, sections: list[tuple[str, list[SummaryItemVM]]], stale: bool, none_yet: bool)`; `SummaryItemVM(text, sources: list[SourceLinkVM])` where each source links to the `#note-<doc_id>` anchor on the same page or to the timeline key's section (`#growth`, `#feeds`, `#tests`). The panel shows "AI summary, checked against the notes", the "through <time>" label, a fixed "Not medical advice. Ask the care team." line, and a "Regenerate now" button (`POST /patient/{key}/summary`, parents only, same cooldown and one-at-a-time rule as Refresh, cost-capped) that is hidden while a run is active and absent for family. `stale` is true when the stored summary is older than 36 hours.

- [ ] **Step 1: Write failing tests:** no summary shows "No summary yet" and no error; a stored summary renders all four sections and every source link points to an anchor that exists on the page; a stale summary is labelled; text containing HTML is escaped; regenerate during cooldown shows the cooldown text; regenerate for Twin A does not touch Twin B; a family user gets 403 on regenerate and sees no button.
- [ ] **Step 2: Run to confirm failures.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run tests and ruff.**

### Task 12: Access and privacy sweep

**Files:**
- Create: `tests/web/test_access_matrix.py`, `tests/web/test_privacy_web.py`
- Modify: `scripts/privacy_check.py` only if it needs the new directories scanned.

- [ ] **Step 1: Write the tests:** a table of every route (method and path from `app.routes`) asserting 403 without a known identity, and for each role the expected status (family: 403 on every POST, 200/404 on every GET; parent: allowed); no route listed is missing from the table (the test fails when a new route is added without an entry); response headers on every page include `Cache-Control: no-store`, `X-Content-Type-Options: nosniff` and a `Content-Security-Policy` with `default-src 'self'` (no inline script; HTMX loads from `/static`); logs captured during a full page tour contain no note text, no email and no quote.
- [ ] **Step 2: Run, fix the app until green** (`pytest -q`, `ruff check`, `python3 scripts/privacy_check.py`).

### Task 13: Design review and parent review #1 package

- [ ] **Step 1:** Run `nicu synthetic load` into a scratch directory and `nicu serve --config <dir>/config.toml`; capture screenshots at 360, 768 and 1200 px for the overview and one detail page (including a twin with sparse data).
- [ ] **Step 2:** Dispatch the design reviewer with the screenshots and `docs/design/principles.md`; fix every finding or record why not.
- [ ] **Step 3:** Hand the parent review request: how to start the synthetic app, what to look at (overview card order, detail sections, summary panel wording, wording of "not stated"), and where to describe changes in words. The parents run it; Claude Code does not see real data.
