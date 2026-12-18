# Plan 4: Running It Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The dashboard updates itself on a schedule (with catch-up), shows drive time and weather, tells parents when MyChart needs a new sign-in, and is reachable only through Cloudflare Access with the app verifying the Access token.

**Architecture:** Freshness guards on the existing `pipeline`/`summarize` commands make scheduled runs cheap, idempotent and quiet; `nicu service` renders and loads launchd agents. A small `context` package fetches Google Routes and NWS data into a cache table, served to the pages as a background HTMX fragment. A new `web/access.py` verifies the Cloudflare Access JWT before an identity is trusted. `nicu check-deploy` plus a checklist doc cover the Cloudflare side, which the parent performs.

**Tech Stack:** Python 3.13, FastAPI/Jinja2/HTMX (existing), httpx, PyJWT[crypto], SQLite, launchd (`launchctl bootstrap`, `plutil`), pytest with fakes.

**Spec:** `docs/superpowers/specs/2026-12-18-plan-4-running-it-design.md` (read its "Calls made after the builder check" section: it fixes the semantics used below). Parent spec: `docs/superpowers/specs/2026-12-07-nicu-dashboard-design.md`.

## Global Constraints

- Public repo: no real names, emails (use `@example.com`), domain, hostnames, addresses, coordinates, tunnel ids, keys or tokens in code, tests, docs or fixtures. Placeholders: `dashboard.example.com`, `team.example.cloudflareaccess.com`.
- Tests and subagents use synthetic data and fakes only. Never read the real database, real config, Keychain or Cloudflare credentials. No real network calls (fake httpx transport, fake clock, fake `launchctl`). Never stage, commit or push (the parent commits at checkpoints).
- Logs and CLI output hold counts and fixed statuses only; exceptions reduce to the class name. No addresses, coordinates, keys or hostnames in any output or HTML.
- All times in `cfg.timezone` (default America/Los_Angeles). Scheduled commands exit 0 for "fresh", "busy", "needs login", "not due"; non-zero only for real errors.
- No new dependencies (httpx, PyJWT[crypto], cryptography are present). CSP `default-src 'self'` unchanged; parent-only controls unchanged.
- Existing gates stay green: full suite, `ruff check .`, the privacy `find_violations` (run over src, tests, docs, scripts with no config values).

## Review Focus

- Dead refresh token: scheduled runs must not hammer the hospital or the paid API; banner appears and clears correctly.
- Mac asleep over 7:30 or an even-hour slot: exactly one catch-up run, no double summary, no cost-cap bypass.
- Lock collision when pipeline and summarize both fire at login: loser exits 0, the hourly summarize slot recovers.
- Forged or replayed Access tokens (wrong audience/issuer, expired, tampered, email-claim vs header mismatch, missing config): all 403, server refuses to start without Access config when `--deployed`.
- A failed Google/NWS fetch must not blank the page or block it; stale value shown with its time; addresses never rendered.

## File Structure

- `src/nicu/schedule.py`: freshness and due logic (pure functions over a connection, config and `now`).
- `src/nicu/service/` (`__init__`, `plist.py`, `launchctl.py`, `manage.py`): agent rendering, injected command runner, install/uninstall/status/logs.
- `src/nicu/context/` (`__init__`, `cache.py`, `weather.py`, `drive.py`): fetch and cache.
- `src/nicu/web/access.py`: JWT verification. Edits: `auth.py`, `app.py`, `views.py`, templates, `app.css`.
- `src/nicu/tools/check_deploy.py`: the external gate check.
- Edits: `cli.py`, `config.py`, `store/db.py`, `secrets.py` (Google key helper), `config.example.toml`.
- Docs: `docs/deploy/cloudflare.md`, `docs/deploy/config.example.yml`, `docs/review/parent-review-2.md`, `docs/design/palette.md`.

---

### Task 1: Configuration for access, context and service

**Files:** Modify `src/nicu/config.py`, `config.example.toml`; Test `tests/test_config_plan4.py`.

**Interfaces:**
- Produces: `WebConfig` gains `public_host: str | None`, `access: AccessConfig | None`; `AccessConfig(team_domain: str, audience: str)` (`team_domain` bare host ending `.cloudflareaccess.com`); new `ContextConfig(home_address: str, hospital_address: str, hospital_lat: float, hospital_lon: float, cache_minutes: int = 15)` as `Config.context: ContextConfig | None`; `ServiceConfig(label_prefix: str = "nicu-dashboard", hourly_summary_until: str = "22:30")` as `Config.service`.

- [ ] **Step 1: Write failing tests** for: absent sections give None/defaults; `team_domain` with a scheme or path is a ConfigError; empty audience is a ConfigError; lat in [-90,90], lon in [-180,180]; `cache_minutes` between 1 and 240; unknown keys ignored like the existing sections; `repr(cfg.context)` does not contain the addresses (use `field(repr=False)`).
- [ ] **Step 2:** run, expect FAIL. **Step 3:** implement parsers following `_parse_ai` style. **Step 4:** run, expect PASS.
- [ ] **Step 5:** document every new key (commented, placeholder values, plus the existing `summary_*` keys that are missing) in `config.example.toml`; add a test that the example parses with the keys uncommented.

### Task 2: Freshness guards and quiet scheduled runs

**Files:** Create `src/nicu/schedule.py`; Modify `src/nicu/cli.py`; Test `tests/test_schedule.py`, `tests/test_cli_scheduled.py`.

**Interfaces:**
- Produces: `last_good_sync(conn) -> datetime | None` (latest `sync_runs.finished_at` with status `ok` or `partial`); `needs_login(conn, patient_key) -> bool` (latest `sync_patient_results` row for the patient has status `auth_expired`); `pipeline_is_fresh(conn, now, minutes) -> bool`; `summary_due(conn, cfg, key, now) -> tuple[bool, str]` (the local date has no ok summary row, local time is at or after 07:30, and `skip_reason` allows it; the reason string comes from a fixed set; `hourly_summary_until` only limits which hourly launchd slots exist, not this function).
- Consumes: `summary.runner.skip_reason`, `summary.store`.
- CLI: `nicu pipeline --if-stale MINUTES`, `nicu summarize --if-due`.

- [ ] **Step 1: Failing tests** (fake clock, in-memory DB):
  - fresh: last ok run 100 min ago and `--if-stale 110` prints one line containing "fresh", exits 0, makes no sync call (fake sync raises if called).
  - stale: 120 min ago runs the pipeline.
  - `partial` counts as good; `failed` does not.
  - needs_login for every patient: pipeline prints "needs login", exits 0, no hospital call and no extraction; with one patient needing login the other patient still syncs.
  - lock held: both flags exit 0 printing "busy".
  - summarize `--if-due` at 07:29 PT: not due; 07:30 with notes: due; today's summary exists: not due; no new notes: not due; works across a DST date and with a UTC `now`.
  - Output lines are fixed strings with no key values.
- [ ] **Step 2:** run, FAIL. **Step 3:** implement; the busy handling applies only when either flag is set (interactive runs keep exit 3). **Step 4:** run, PASS; run the full existing CLI tests.

### Task 3: "Sign in to MyChart again" notice

**Files:** Modify `src/nicu/web/views.py`, `src/nicu/web/templates/base.html` (or `_status.html`), `src/nicu/web/static/app.css`, `src/nicu/cli.py` (`_cmd_auth`); Test `tests/web/test_login_notice.py`, `tests/test_cli_auth.py`.

**Interfaces:**
- Consumes: `schedule.needs_login`.
- Produces: `StatusVM.login_needed: tuple[str, ...]` (patient labels); banner partial `_login_notice.html` included on every page.

- [ ] **Step 1: Failing tests:** the notice appears on overview, detail and note pages when any patient's latest result is `auth_expired`, for parent and family; parent text contains `nicu auth`, family text does not; absent when the latest result for each patient is ok; after a newer ok result it disappears; labels come from config; style uses the existing attention token (no new color); HTML escaped.
- [ ] **Step 2:** FAIL. **Step 3:** implement view-model field and template; copy neutral ("MyChart needs a new sign-in on the host computer. Data shown is from the last update.").
- [ ] **Step 4:** In `_cmd_auth`, after a successful login run one sync for that patient with the same code path as `nicu sync --patient` (existing function), so the notice clears; test with fakes that a successful auth triggers exactly one sync call and a failed auth triggers none.
- [ ] **Step 5:** PASS, full suite.

### Task 4: launchd service management

**Files:** Create `src/nicu/service/{__init__,plist,launchctl,manage}.py`; Modify `src/nicu/cli.py`; Test `tests/service/test_plist.py`, `tests/service/test_manage.py`, `tests/test_cli_service.py`.

**Interfaces:**
- `render_agent(name: str, label_prefix: str, program_args: list[str], *, run_at_load: bool, keep_alive: bool, calendar: list[dict[str, int]] | None, log_path: Path) -> bytes` (plist XML via `plistlib`, deterministic).
- `agents(cfg, python: Path, config_path: Path, with_tunnel: bool, cloudflared: Path | None) -> list[AgentSpec]` returning web (`serve --deployed`, KeepAlive), pipeline (`pipeline --yes --if-stale 110`, calendar hours 0,2,...,22 minute 0, RunAtLoad), summarize (`summarize --yes --if-due`, 07:30 then each hour 08:30...`hourly_summary_until`, RunAtLoad), optional tunnel.
- `Launchctl` protocol: `bootstrap(plist: Path)`, `bootout(label)`, `print(label) -> AgentState | None` (loaded, last_exit_code); a real implementation shelling out with a fixed argv (no shell) and a `FakeLaunchctl` in tests.
- CLI: `nicu service install [--with-tunnel]`, `uninstall`, `status`, `logs [--lines N]`.

- [ ] **Step 1: Failing tests:** plist golden for each agent with placeholder paths (calendar entries, `RunAtLoad`, `KeepAlive` only on web and tunnel, `StandardOutPath` under `<data_dir>/logs/`, `ProcessType` Background for scheduled ones, environment limited to what is needed, no `NICU` secrets); idempotent install (temp file, lint step injected, bootout of an existing agent then bootstrap, overwrite message printed); refuses when `cfg.timezone` differs from the host zone (injectable host-zone provider); uninstall boots out and removes only this prefix's plists; `status` prints per agent loaded, last exit code and, for pipeline/summarize, last successful run time from the DB and a line checking the server port listens on 127.0.0.1 only (injectable `lsof` runner; fail the check when the bind is 0.0.0.0 or `*`); `logs` tails with a line cap and prints nothing from outside `<data_dir>/logs`.
- [ ] **Step 2:** FAIL. **Step 3:** implement. Rotation: when a log file exceeds 1 MB at install or at the start of any scheduled command (small helper in `schedule.py`), rename to `.1` (keep one). **Step 4:** PASS, full suite.
- [ ] **Step 5:** print only labels and counts; add a privacy test that install/status/logs output contains no path values from the config (labels only).

### Task 5: Context cache, weather and drive time

**Files:** Create `src/nicu/context/{__init__,cache,weather,drive}.py`; Modify `src/nicu/store/db.py` (`context_cache` table, `CREATE TABLE IF NOT EXISTS`), `src/nicu/secrets.py` (Google key helper in the same style as the Anthropic key helper, env var override), `src/nicu/cli.py` (`nicu context-key set` reading the key from stdin without echo, same pattern as existing key helpers if present); Test `tests/context/*`.

**Interfaces:**
- Table `context_cache(kind TEXT PRIMARY KEY, fetched_at TEXT NOT NULL, status TEXT NOT NULL, payload_json TEXT NOT NULL)`; kinds `drive_out`, `drive_back`, `weather`, `nws_point`.
- `cache.get(conn, kind) -> CacheRow | None`; `cache.claim(conn, kind, now, max_age_s) -> bool` (atomic `UPDATE ... WHERE fetched_at < ?` or insert; returns True for exactly one concurrent caller); `cache.put(conn, kind, now, status, payload)`.
- `drive.fetch(http, key, origin, destination, now) -> DriveResult(minutes_now: int, minutes_free: int)` using Routes `computeRoutes` with `routingPreference TRAFFIC_AWARE`, field mask `routes.duration,routes.staticDuration`; durations parsed from `"1234s"` strings.
- `weather.fetch(http, lat, lon, now, point=None) -> WeatherResult(now: Hour, next: list[Hour])` via `api.weather.gov` `/points` then `forecastHourly`; `Hour(start_local: str, temp_f: int, short: str, precip_pct: int | None)`; User-Agent is the constant `nicu-dashboard` with no contact data.
- `refresh_context(conn, cfg, http, key, now) -> None` runs due fetches only (age >= `cache_minutes`), never raises; a failure stores `status="error"` while keeping the last good payload.

- [ ] **Step 1: Failing tests** with `httpx.MockTransport`: Routes request body and headers (key in header, field mask present, no key in URL), duration parsing, both directions; NWS two-step with `nws_point` cached forever after the first success; precipitation absent handled; HTTP 500, timeout, malformed JSON each leave the previous payload in place and mark error; `claim` returns True once for two concurrent calls (threads) and False while fresh; missing Google key means drive is skipped (status `no_key`), weather still works; no log or exception text contains the address, coordinates or key.
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** PASS.

### Task 6: "Getting there" strip

**Files:** Create `src/nicu/web/templates/_context.html`; Modify `app.py` (route `GET /context`, HTMX-loaded fragment; identity required like every route; role-agnostic), `views.py` (`ContextVM`), `base.html` or `overview.html`/`detail.html` (placeholder with `hx-get="/context" hx-trigger="load"`), `app.css`, `docs/design/palette.md`, `scripts/palette_check.py`; Test `tests/web/test_context_strip.py`.

**Interfaces:** Consumes `context.cache`, `context.refresh_context` (called in a thread so the event loop is not blocked, with a short per-request budget); `ContextVM(drive_out_text, drive_back_text, weather_now_text, hours: list[HourVM], as_of_text, stale: bool, available: bool)`.

- [ ] **Step 1: Failing tests:** fragment shows "N min now, M min with no traffic" in both directions and now plus 6 hours; the page itself renders without waiting (placeholder only); no config context means the strip is absent and `/context` returns 204; failed fetch shows last good values with "as of 7:15 AM"; first fetch failing shows one calm line "Drive time and weather are not available right now."; HTML never contains the addresses or coordinates (use sentinel values in the fake config and assert absence); 403 without identity; family and parent both see it; `/context` does not take the sync lock (test while the lock is held).
- [ ] **Step 2:** FAIL. **Step 3:** implement; add a subject token for the strip (distinct from existing subject colors and twin colors, AA contrast, one meaning) to the palette table and the check script; keep the open-section style used by the other sections. **Step 4:** PASS; run `scripts/palette_check.py --verify`.
- [ ] **Step 5:** render with the synthetic server and a fake context fetcher at 360 and 1280 px, dark and light, and view the screenshots.

### Task 7: Access token verification

**Files:** Create `src/nicu/web/access.py`; Modify `src/nicu/web/auth.py`, `src/nicu/web/app.py`, `src/nicu/cli.py` (`serve` refuses to start when `--deployed` and `cfg.web.access` is None); Test `tests/web/test_access.py`, `tests/web/test_access_matrix.py` (extend), `tests/web/test_same_origin_tunnel.py`.

**Interfaces:**
- `verify_access_jwt(token: str | None, access: AccessConfig, certs: CertSource, now: datetime) -> str` returns the lowercase email claim or raises `AccessDenied` (no detail text); `CertSource.get(now) -> list[jwk]` with a 1 h refresh, 24 h stale-grace, fail closed after; real implementation fetches `https://<team_domain>/cdn-cgi/access/certs` with httpx, fake in tests.
- `resolve_identity(headers, web, deployed, verified_email: str | None)`: deployed requires a verified email and equal header email; local mode unchanged.
- App adds `X-NICU-App: 1` to every response the app serves except its own 403/404/500 error bodies for denied identities.

- [ ] **Step 1: Failing tests** with a throwaway RSA key and tokens signed in the test: valid; expired; not-yet-valid; wrong `aud`; wrong `iss`; wrong algorithm (`none`, HS256 with the public key as secret); tampered payload; missing `Cf-Access-Jwt-Assertion`; header email differs from claim; email not in config; certs unreachable with fresh cache (ok), with 25 h old cache (403), with none (403); `kid` unknown triggers one refetch; server refuses to start deployed without access config (test the `_cmd_serve` path with a fake uvicorn); denied responses carry no `X-NICU-App` and no detail; `/healthz` open locally without token; all existing role tests still pass in local mode.
- [ ] **Step 2:** FAIL. **Step 3:** implement with PyJWT (`algorithms=["RS256"]` only, `require=["exp","iat","aud","iss","email"]`). **Step 4:** PASS.
- [ ] **Step 5 (tunnel same-origin):** test that a POST with forwarded `Host` equal to the public host and matching `Origin` passes `same_origin_ok`, a foreign `Origin` fails, and `Sec-Fetch-Site: cross-site` fails; document `httpHostHeader` in the cloudflared template (Task 8).
- [ ] **Step 6:** independent security review of this task (separate subagent, read-only) before moving on.

### Task 8: check-deploy, Cloudflare checklist and parent review doc

**Files:** Create `src/nicu/tools/check_deploy.py`, `docs/deploy/cloudflare.md`, `docs/deploy/config.example.yml`, `docs/review/parent-review-2.md`; Modify `src/nicu/cli.py` (`nicu check-deploy`); Test `tests/tools/test_check_deploy.py`.

**Interfaces:** `check(host: str, team_domain: str, http) -> list[Finding]` (no redirect following; paths `/`, `/healthz`, `/patient/x`, `/static/app.css`, `/nope` on the apex, `www.<host>` and a random label under the host); pass = 302 with `Location` host equal to `team_domain`, or a 403 with `cf-ray` and no `X-NICU-App`; fail on any response carrying `X-NICU-App` or a 2xx. CLI reads the host from `[web] public_host` and prints only per-check PASS/FAIL lines and the count, never the host.

- [ ] **Step 1: Failing tests** with a fake transport: all-gated passes; an ungated path fails and is reported as a path (not host); a redirect to a different host fails; app header on a 403 fails; network error is a fail, not a crash; output never contains the host or team domain.
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** PASS.
- [ ] **Step 5 (docs, placeholders only):** `cloudflare.md` step list: buy the dedicated domain at Cloudflare Registrar; `cloudflared tunnel login` and `create`; `route dns` for the apex and a wildcard record; the config template (ingress hostname to `http://127.0.0.1:8000` with `originRequest.httpHostHeader` set to the public host and a final `http_status:404`; credentials file path under `<data_dir>/cloudflared/`); Access application for apex and `*`, one-time-PIN, Allow policy with the parents' and family's emails; where to find the team domain and audience tag and how to put them in the local config; `nicu service install --with-tunnel`; run `nicu check-deploy`; what to send back (pass/fail lines only). `parent-review-2.md`: Google Cloud project and Routes API, key storage command, adding addresses to local config, first real Refresh and Regenerate, phone check through the tunnel, what to look at.
- [ ] **Step 6:** add a test that every doc under `docs/deploy` and `docs/review/parent-review-2.md` passes `find_violations`; run the whole suite, ruff and the privacy gate.

---

## Checkpoints (the parent commits; Claude hands over a copy-paste block)
A: Tasks 1-4 (config, guards, notice, service). B: Tasks 5-6 (context strip, with a design review of the strip using the existing reviewer rubric). C: Tasks 7-8 (access, check-deploy, docs) after the independent security review. Then the parent follows `docs/deploy/cloudflare.md` and `docs/review/parent-review-2.md`.

## Self-review notes
Spec coverage: schedule/catch-up/guards (T2, T4), notice (T3), drive/weather/strip (T5-6), JWT and fail-closed (T7), same-origin through the tunnel (T7.5), check-deploy and checklist (T8), parent steps (T8.5). Names used across tasks: `needs_login`, `pipeline_is_fresh`, `summary_due`, `AccessConfig`, `ContextConfig`, `refresh_context`, `X-NICU-App`.
