# Plan 4: running it for real (design)

Amends §6.6, §6.8, §6.10 and §11.4 of `2026-12-07-nicu-dashboard-design.md`. Plans 1-3 built the data pipeline and the web app. This plan makes it run by itself on the host Mac and reachable by the parents and close family.

## Intent and why
Today the parent starts each step by hand and views the app on a dev server. The goal is that the dashboard stays current without attention (including after the Mac sleeps or reboots), shows how long the drive to the hospital is and the weather, and is reachable from phones and laptops by exactly the people on the allow list, through Cloudflare. A parent at 3 a.m. should never have to wonder whether the numbers are stale or whether the sign-in lapsed.

## Goals
- Scheduled sync + pipeline every 2 hours; summaries at 7:30 AM PT; the web app always on.
- Catch-up after sleep, shutdown or crash with no manual steps; no duplicate or concurrent runs; cost caps unchanged.
- A visible "sign in to MyChart again" notice when the refresh token lapses (not just a failed-run line).
- Drive time (both directions, with the usual time) and weather on the overview and detail pages, refreshed in the background when older than 15 minutes.
- Public access only through a dedicated Cloudflare tunnel and an Access application gating the whole dedicated domain, with a script that proves it.
- Defense in depth: the app verifies the Cloudflare Access JWT, not only the email header.

## Non-goals
- No Docker, no hosted deployment, no second host. No push notifications or alerts (the follow-up list is "worth asking about", not an alarm system).
- No re-login from a phone (still on the host Mac through a local browser, per §6.2).
- No changes to the data pipeline, extraction prompts or summary prompts.

## Anti-goals (failure even if it works)
- Any route reachable without Cloudflare Access, or any scheduled job that calls the paid API without caps or without the shared lock.
- Real names, domain name, addresses, emails, key values or tokens in the repo, logs or output (placeholders `@example.com`, `example.test`-style hostnames only in docs and tests).
- Disrupting the existing pet-tracker tunnel or its config.

## Constraints
- Native macOS launchd (user LaunchAgents, GUI session so the Keychain is available). Agents run only while the user is logged in and the Mac is awake; the doc says so plainly.
- Private values (domain, home and hospital addresses, tunnel id, Google key, Access team name and audience tag) live only in the local config file and Keychain, never in the repo.
- Logs hold counts and fixed statuses only (same rule as the pipeline); weather and drive modules log no addresses or coordinates.
- Cloudflare account actions (buy domain, create tunnel, DNS, Access, policy emails) are done by the parent from a checklist. Claude never sees Cloudflare credentials and makes no Cloudflare API calls.
- No real patient data and no real API/Google/NWS calls in tests; fakes only. The only live calls are by the parent during review.

## Approaches considered
Tunnel: (A) a new dedicated tunnel and its own launchd agent; (B) add a hostname to the existing pet-tracker tunnel; (C) whole-domain Access on a shared domain. **Chosen: A on a new dedicated domain** (parent offered to buy one): it makes "whole domain gated" true, cannot affect the pet tracker, and the tracker can start again at any time. B ties the dashboard's uptime to another project's config. A subdomain on the existing shared domain was rejected because a mistaken policy could lock out the pet tracker.
Scheduling: (1) `StartInterval` timers; (2) `StartCalendarInterval` slots at even hours plus `RunAtLoad`, with an app-level "skip if fresh" guard. **Chosen: 2.** Interval timers do not fire for time spent asleep; calendar slots missed during sleep are coalesced into one run on wake, and the guard makes the extra run at login cheap and idempotent.
Drive/weather refresh: (i) on every page render; (ii) a background fetch that the page requests after load (HTMX fragment) and a short cache. **Chosen: ii**, so a slow upstream never blocks the page.

## Design

### 4a. Automation (built by Claude)
1. **`nicu pipeline --if-stale MINUTES`** (and the same for `summarize --if-due`): exit 0 with a one-line "fresh, skipped" when the last successful run is newer than the threshold (pipeline) or when today's summary exists / it is before 7:30 AM PT (summarize). Uses the existing sync lock and the existing caps.
2. **`nicu service install|uninstall|status|logs`**: renders launchd plists from templates into `~/Library/LaunchAgents/` (label prefix configurable, default `nicu-dashboard`), validates them with `plutil -lint`, loads them with `launchctl bootstrap gui/<uid>`. Agents:
   - `web`: `nicu serve --deployed`, `RunAtLoad`, `KeepAlive`, binds 127.0.0.1.
   - `pipeline`: `nicu pipeline --yes --if-stale 110`, `StartCalendarInterval` at every even hour, `RunAtLoad`.
   - `summarize`: `nicu summarize --yes --if-due`, `StartCalendarInterval` 07:30 and `RunAtLoad`, so a Mac that was off at 7:30 still produces the day's summary when it comes up.
   - `tunnel` (optional, installed after 4b): `cloudflared tunnel --config <local config> run`.
   Paths (python, data dir, config) are resolved at install time and written only to the plist; the install command prints counts and labels, never values. `status` prints per agent: loaded or not, last exit code, last run time from the runs table.
3. **Re-login notice.** The sync result already distinguishes failures; add a `needs_login` condition (refresh token rejected) stored on the run, and show a calm banner on every page for parents ("MyChart needs you to sign in again on the host computer: run `nicu auth`"), and a one-line neutral version for family. No new alarms or colors beyond the existing attention style.
4. **Drive time (Google Routes).** `nicu/context/drive.py`: `compute_routes` for home→hospital and hospital→home with traffic-aware duration and `staticDuration` as "usual"; field mask limited to duration fields; key from Keychain; addresses from config; results cached in a `context_cache` table (`kind`, `fetched_at`, small JSON of minutes and a status); a failed fetch keeps the last good value and shows "as of HH:MM". Uses `httpx` with a fake in tests.
5. **Weather (NWS).** `nicu/context/weather.py`: resolve the hospital point once (`/points/{lat},{lon}`, cached), then hourly forecast; show now + next 6 hours (temperature, short forecast, precipitation chance). User-Agent is a generic client name with no contact data. Same cache table.
6. **Display.** A "Getting there" strip (own subject color, per the palette rules; add the token to `palette.md` and the check script): drive time each way with "usually N min", weather now and a compact 6-hour list. Loaded after page paint through an HTMX fragment `/context` (all roles can view), which refreshes the cache if older than 15 minutes under a short lock so concurrent viewers trigger one fetch. No addresses or coordinates ever appear in HTML.
7. **Access JWT verification.** When `--deployed`, verify `Cf-Access-Jwt-Assertion` (RS256, signature against the team's public certs fetched from the Access certs URL and cached for 1 hour, `aud` equals the configured Access application audience tag, `iss` equals the team domain, not expired) before trusting the email header; mismatch gives 403 with no body detail. Config keys: `[web.access] team_domain`, `audience`. If those keys are absent while `--deployed`, the server refuses to start (fail closed). Dependency: `PyJWT[crypto]`. Tests sign tokens with a throwaway local key and a fake cert fetcher.
8. **Same-origin check behind the tunnel.** Test that HTMX POSTs from the deployed origin pass (Host and Origin as forwarded by Cloudflare) and a foreign Origin fails; document the forwarded-host setting.

### 4b. Cloudflare (parent runs a checklist; Claude writes it and the tools)
`docs/deploy/cloudflare.md` with exact steps and placeholders: buy the dedicated domain at Cloudflare Registrar; `cloudflared tunnel create`; `cloudflared tunnel route dns`; a config template (`config.example.yml`) mapping the hostname to `http://127.0.0.1:<port>` with a final `http_status:404`; create the Access application for the whole domain (apex and `*`), one-time-PIN login, an Allow policy listing the parents and family emails; copy the team domain and audience tag into local config; start the tunnel agent.
`nicu check-deploy --url https://HOST` (reads the host from local config, never printed in repo files): from outside, with no credentials, requests `/`, `/healthz`, `/patient/x`, `/static/app.css` and a random path on the apex and one other subdomain; passes only if every response is the Cloudflare Access login redirect/403 and none carries the app's own headers; also asserts the local server is bound only to 127.0.0.1. The parent runs it and sends only the pass/fail lines.

### Parent steps (not built, listed in `docs/review/parent-review-2.md`)
Google Cloud project with Routes API enabled and billing (small monthly free credit; expected use is a few hundred calls a month), key stored with `nicu` Keychain helper; home and hospital addresses added to local config; first real Refresh and Regenerate test; review of the app on real data, on the phone, through the tunnel.

## Left to the builder
File and module names beyond those given; plist key details; the exact JSON of the cache table; wording of the banner and strip (neutral, follows the existing ASK style); how `service logs` rotates files (cap size).

## Testing
Fakes for Google, NWS, Cloudflare certs and `launchctl` (command runner injected); plist rendering golden tests with placeholder paths; staleness guards with a fake clock including the sleep/wake and 7:30 cases; access tests (valid, expired, wrong audience, wrong issuer, missing token, tampered signature, fail-closed config); privacy tests that no output contains addresses, keys or hostnames; the full suite and the privacy gate stay green.

## Milestones
A. staleness guards + service install/uninstall/status (fake launchctl). B. re-login notice. C. weather + drive time + strip + `/context`. D. Access JWT verification + same-origin test. E. `check-deploy` + Cloudflare checklist + parent-review-2 doc. Then the parent runs the checklist (domain, tunnel, Access), installs the services, and reviews on real data.

## Calls made after the builder check (all Claude's calls, for the parent to veto)
Scheduling and guards
- "Last successful run" = a pipeline run whose status is `ok` or `partial` (at least one patient synced). `failed` and `needs_login` do not count.
- `needs_login` (refresh token rejected): scheduled runs exit 0 quietly with "needs login" and make no hospital call and no extraction; the summarize step still runs on stored data. The banner shows while the latest sync run for that patient has `needs_login`, and clears after the next successful sync (a `nicu auth` is followed by an immediate `nicu sync` by the same command, so it clears right away). Skipped, locked or not-attempted runs are not recorded as runs, so they never change the banner.
- A scheduled run that finds the lock held polls it every 5 s for up to 10 minutes (the holder may be a summarize, not a pipeline), re-checks freshness, then runs or prints "busy" and exits 0. `summarize --if-due` prints "not due: waiting for update" (exit 0) while the pipeline is not fresh, someone can still be updated and a later summary slot exists, until 10:30 local; after that it summarizes anyway. A scheduled run without a usable Anthropic key still syncs and rebuilds, skips only extraction with a fixed line, records a run notice for the web status, and exits 1 so `service status` shows it. Because both `RunAtLoad` jobs can collide, the summarize agent also has an hourly slot (07:30 then every hour to 22:30) guarded by `--if-due`, so a missed summary is caught within the hour, not a day.
- `summarize --if-due` = today's date in PT has no summary yet for a patient AND local PT time is at or after 07:30 AND the existing "no new note since the last summary" rule allows it. It does not require a fresh sync (it summarizes stored data; the summary states its through-time).
- Time zone: all slots and "today" use `cfg.timezone` (default America/Los_Angeles); the host Mac was checked to be PT, so calendar slots are written in local time, and `service install` refuses (with a clear message) if the host zone differs from `cfg.timezone`. Pipeline slots are 00,02,...,22 (12 entries). A slot missed during sleep is coalesced into one run on wake.
- launchd treats exit 0 as success. Only real errors exit non-zero. `KeepAlive` only on the web agent.

Access and deployment
- `cloudflared` template sets `originRequest.httpHostHeader` to the public hostname so `Host` reaches the app unchanged; `same_origin_ok` stays as is (Origin host == Host). A test simulates forwarded Host/Origin. No new allowed-host key.
- JWT: `iss` must equal `https://<team_domain>` where `team_domain` is stored as the bare `NAME.cloudflareaccess.com` host; `aud` equals the configured audience tag. The identity comes from the verified JWT `email` claim; the `Cf-Access-Authenticated-User-Email` header must also match it or the request gets 403. Certs fetch failure: use the cached certs if less than 24 hours old, else fail closed with 403. Local (non-deployed) mode is unchanged. The `/healthz` route stays open at the app level but is behind Access publicly; a local health check reaches it at 127.0.0.1.
- `check-deploy`: does not follow redirects. A request passes when it is a 302 whose Location host equals `<team_domain>`, or a 403 that carries Cloudflare's own `cf-ray` header. It fails if the response carries the app's marker header `X-NICU-App: 1` (the app adds it on every response it serves, including its 403s: Cloudflare adds `cf-ray` to those too, so only the marker tells the app's denial from Access's). Paths: `/`, `/healthz`, `/patient/x`, `/static/app.css`, `/nope`, on the apex, `www`, and one random subdomain (the checklist asks for a wildcard DNS record so a random name resolves and is gated). The bind check is local only: `lsof -nP -iTCP -sTCP:LISTEN` for the server port must show 127.0.0.1, run by `nicu service status`.

Storage and caches
- `context_cache` is created with `CREATE TABLE IF NOT EXISTS` in `store/db.py` (no version bump; additive), one row per `kind` (`drive_out`, `drive_back`, `weather`, `nws_point`). The web process opens its own connection (WAL, short writes) and uses an in-process lock plus an atomic "claim by updating fetched_at" step so two workers cannot both fetch; it never takes the sync lock.
- "Usual" is Routes `staticDuration` (no traffic); the strip wording is "N min now, M min with no traffic", not "usual".

Banner and stale data
- The `needs_login` banner shows `nicu auth` to parents only; family sees a neutral line without the command. Stale data for other reasons keeps the existing per-patient "Updated ..." status text; no new treatment.

Service commands
- `service install` is idempotent: it renders to a temp file, `plutil -lint`, boots out the old agent if loaded and bootstraps the new one; hand-edited plists are overwritten (the command says so in its output). The tunnel agent installs with `service install --with-tunnel` after 4b. The cloudflared YAML lives in `<data_dir>/cloudflared/config.yml` (never in the repo); `check-deploy` reads the hostname from the nicu TOML (`[web] public_host`), not from the YAML. Agent stdout/stderr go to `<data_dir>/logs/<agent>.log` with size-capped rotation; tracebacks are reduced to the exception class name in the entry points (existing rule), so values do not reach logs.

Dependencies
- `httpx`, `PyJWT[crypto]` and `cryptography` are already project dependencies (private_key_jwt); no new ones. The project's own `.venv` is used and `service install` writes that interpreter path into the plists. `/context` goes through the same identity middleware as every other route. `scripts/palette_check.py` exists.

## Decisions log
| Decision | By |
|---|---|
| New dedicated domain, dedicated tunnel and agent; pet-tracker tunnel untouched | Claude's call; parent offered to buy a domain and delegated launchd details |
| launchd calendar slots + `RunAtLoad` + app-level freshness guard | Claude's call |
| Background-fetched drive/weather strip, 15 minute cache | Spec §6.6/§6.8 + Claude's call |
| App verifies the Access JWT, fails closed | Claude's call (defense in depth) |
