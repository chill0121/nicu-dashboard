# NICU Dashboard (twins): Design

Date: 2026-12-07
Status: approved 2026-12-08

> This repo is public. General context is fine (twins in a NICU at Sutter Health). No names, emails, addresses, birth dates or the domain of any family member: those live in a local, git-ignored config file (§6.13).

## 1. Intent

Twins are in a NICU at Sutter Health. The parents follow along through Sutter's Epic MyChart portal. Checking it is slow:
- log in to one parent's account
- switch to each twin through a proxy dropdown
- visit several sections (test results, notes from the care team and more)

It is easy to miss things, especially when tired or anxious.

This dashboard pulls everything into a local database on a schedule and on demand. It shows both twins on one page that works on a phone, and highlights what is new and what the parents should follow up on with the care team.

What the parents look for first: **weight, measurements, feeding volume and duration, notable events logged in notes, new test results.** Feeding details and events appear only in the care team's notes, which is why the design includes an AI step.

The patients are configured in local config: two (Twin A and Twin B), with display labels set there. The code doesn't assume exactly two, but the pages are designed for two.

## 2. Users and access

- **Parents** and **close family,** on laptops and phones, from anywhere, including the NICU.
- Everyone sees the same data and anyone may press Refresh. Only parents can mark a follow-up item as reviewed.
- Data comes through **one parent's MyChart account,** which has proxy access to the babies. Any parent may perform the login with that account. The second step of login may go to that account holder's phone.
- Development and testing are local. Deployment, behind Cloudflare, comes once the dashboard works.

## 3. Goals, non-goals, anti-goals

**Goals**
- Overview page:
  - each patient's key numbers
  - drive time to and from the hospital
  - weather
  - when the data was last updated
  - a refresh button
- A detail page per patient: full measurements and trends, feeds, test results, care team notes with AI summaries, and follow-up items.
- A shared "to follow up on" list built from lab flags, AI-read notes and computed patterns, with review state.
- Scheduled updates, plus a refresh button. Each update catches up on everything, so missed runs lose nothing.

**Non-goals (first version)**
- Phone push alerts. The dashboard is something you check; it does not notify.
- Messaging the care team, or writing anything back to MyChart.
- The account holder's own records.
- Medical interpretation beyond summarizing and flagging what the record says.

**Anti-goals: it fails even if it works technically when it...**
- Gets the MyChart account locked. No scraping, no automated logins through the website.
- Shows a value pulled from a note without a link back to the note it came from.
- Lets an empty follow-up list read as "all clear." The care team stays the authority.
- Leaks record content: into git, into logs, into Claude Code sessions during development, or to anyone not on the access list.
- Goes stale quietly. A failed update or expired login must be visible.

## 4. Constraints

- **Official API only.** Data comes from Sutter Health's Epic patient-access FHIR R4 API. It is listed in Epic's public endpoint directory (open.epic.com) as `https://apiservices.sutterhealth.org/ifs/api/FHIR/R4/`. The base URL lives in config, with this value as the example. If the API lacks something, the dashboard lives without it. No web scraping.
- **The host Mac is not always on.** It may be asleep or off for a day. Updates must catch up, and a login that expires while it is off must be handled with a visible prompt.
- **Privacy during development:**
  - Everything Claude Code reads is sent to Anthropic.
  - Claude Code builds and tests against Epic's sandbox (fake patients) and synthetic data only. It never reads the real database, real API responses, real logs, or screenshots of the real portal.
  - The parent runs anything that touches real data.
  - What may come back from real data is limited to counts and the redacted shape dump (§6.2).
- **Secrets** (MyChart OAuth tokens, Claude API key, maps API key, Cloudflare credentials) live in the macOS Keychain, or in Cloudflare's own files outside the repo. They are never printed or committed.
- **Public repo.** No identifying data is ever committed (§6.13).

## 5. Approaches considered

### 5.1 Getting the data

| Approach | Trade-off | Decision |
|---|---|---|
| **Epic patient-access FHIR API** (SMART on FHIR, OAuth) | Sanctioned by law and by Epic, structured, stable. It needs an app registered at fhir.epic.com and covers only the standard data set. | **Chosen** |
| Browser automation against the portal (Playwright, capturing the portal's own JSON) | Sees everything the portal shows, but likely breaks the portal's terms, needs logins plus 2-factor codes, and risks an account lock. | Rejected: account safety comes first |
| Manual export ("download my record") | Safe, but manual and not on a schedule. | Rejected |

Known gap: feeding volume, method and duration are not part of the standard API data set. They appear in the care team's notes, so the notes AI step extracts them.

### 5.2 Building the dashboard

| Approach | Trade-off | Decision |
|---|---|---|
| **A. FastAPI + server-rendered pages + HTMX, a JS chart library, own small CSS design system** | One language and one process. Full control over the look. Fewer ready-made components. | **Chosen** |
| B. Plotly Dash | Quick for charts, but fights a polished phone-first card layout and shared per-user review state. | Rejected |
| C. FastAPI JSON API + React/Tailwind/shadcn front end | Most polish, but two codebases, a Node toolchain and a build step to keep running on a home Mac. | Rejected |

## 6. Design

### 6.1 Shape

```
launchd (schedule + on wake/boot) ─┐
Refresh button ────────────────────┤
                                   ▼
                     sync job (one runs at a time)
          ┌──────────────┬─────────┴───────┬──────────────────┐
   Epic FHIR (patient 1) Epic FHIR (patient 2…) Routes API    NWS weather
          └──────┬───────┘                 (drive times)     (forecast)
                 ▼
     SQLite: raw → normalized → AI outputs → follow-ups
                 │                    ▲
                 │          Claude API (new/changed notes only)
                 ▼
     FastAPI + HTMX pages  ◀── Cloudflare Access (email one-time code) ◀── tunnel ◀── phones/laptops
```

Everything runs as native macOS processes on the host Mac, not in Docker. That keeps Keychain access simple.

### 6.2 Data gathering (Epic FHIR)

**Registration**
- A patient-facing app at fhir.epic.com, using the USCDI / patient-access read APIs.
- A sandbox client ID for development and a production client ID for the real account.
- The builder confirms the current registration steps and production activation time.

**Login**
- A SMART standalone launch with PKCE, authorized once per patient.
- The proxy account picks the patient on Epic's login page.
- Request offline access so a refresh token lets scheduled runs work unattended. Tokens go in the Keychain, one per patient.
- At login Epic may let the account holder choose how long access lasts. Choose the longest available.

**Resources pulled per patient**
- Patient, Encounter, Observation (vital signs, including weight, length and head circumference, plus laboratory), DiagnosticReport, DocumentReference plus its attached note content (Binary), MedicationRequest, Condition, Procedure.
- What the hospital actually returns is confirmed in the real-account check (§7, milestone 3).

**Every sync pulls everything since the patient's birth,** not "since last run," and compares it with what is stored. This catches:
- missed runs
- results released late but dated earlier
- notes amended after first release

**Change detection**
- Each resource is stored by FHIR id with a hash of its content. A new hash is a new version.
- For notes, every version is kept. The page shows "updated" with a way to see what changed.

**Discharge**
- When a patient's NICU encounter ends, that patient moves to a **Discharged** state: syncing stops, history stays viewable, and the overview card shows "Discharged (date)."
- Patients can be discharged on different days.

**Errors**
- If one patient fails, the others still update.
- Every run is recorded: started, finished, per-patient status, counts of new and changed items.
- If a refresh token expires, the pages show a "sign in to MyChart again" notice. First version: re-login happens on the host Mac through a local browser.
- If the real-account check shows access lasts only days, re-login from a phone through the deployed site gets added (a public redirect URI behind Cloudflare Access). Until then that is out of scope.

**Real-data inspection tools, which the parent runs (Claude Code never runs them on real data)**
- `probe`: prints counts only. Resources returned per type, note types and counts, age of the newest note, how far notes lag behind the events they describe (as a median), and whether a refresh token was issued and when it expires.
- `shape-dump`: prints the JSON structure of each resource type with **every value and all free text removed.** It keeps only field names, code systems and codes (for example LOINC codes for measurements, note type codes and attachment content types). The parent reads the output before sharing it with Claude Code.

### 6.3 Storage (SQLite)

The database lives outside the repo, at `~/Library/Application Support/nicu-dashboard/`.

Layers:
1. **raw_resources:** FHIR JSON exactly as fetched, with patient, type, id, version hash and the time first and last seen. Never changed in place.
2. **Normalized tables** built from raw:
   - measurements (weight, length, head; value, unit, time)
   - lab_results (test, value, unit, reference range, lab flag, collected and released times)
   - notes and note_versions (author role, type, time, plain text)
   - medications, conditions, procedures
3. **AI outputs:** note_extractions (per note version: model id, prompt version, structured JSON, created time); feeds and events derived from those.
4. **App state:**
   - patients (label, status active/discharged)
   - follow_ups (source, link to source, status, reviewed_by, reviewed_at)
   - sync_runs
   - drive-time and weather caches

Normalized and AI layers can be rebuilt from raw at any time, for example after a prompt changes.

### 6.4 Notes AI step

- **When it runs:** only for note versions that are new or changed.
- **Model and output:** the Claude API with `claude-opus-5-5`, using structured (JSON schema) output. The model id lives in config, so a cheaper or local model can replace it later.
- **What it extracts:**
  - a short summary (3–5 bullets)
  - feeds: volume per feed in mL, interval, milk type and fortifier, share by bottle or breast, minutes per feed
  - measurements the note mentions
  - notable events (type, description)
  - follow-up candidates (category, one-line reason)
- **Every extracted item carries a verbatim quote from the note.** The code checks that the quote appears in the note text. Items that fail the check are dropped and logged by count only.
- **Precedence:** values from notes are tagged "from note" everywhere they appear. A structured API value, such as a weight from Observation, always wins over the same value read from a note.
- **Cost estimate** (current list price: Opus 5.5 at $4 per million input tokens and $20 per million output tokens):
  - each note is about 5k tokens in (with the instructions cached) and about 1k tokens out, so roughly $0.04 per note
  - at around 8 notes a day, that's about **$10 a month**, plus a one-time backfill (a few dollars)
  - the API has no free tier; the minimum credit purchase is $5
- **Development:** Claude Code only ever sends synthetic notes. Real notes are sent only by the running app, under the API's commercial terms, which by default do not train on the data.

### 6.5 Follow-ups ("to follow up on")

Sources:
1. **Lab flags.** A new result the lab flagged high, low or critical (Observation `interpretation`). This involves no AI judgment.
2. **AI-flagged note items:**
   - a new diagnosis or concern
   - a test or scan planned, or with new results
   - a change in breathing support
   - a transfusion
   - an infection workup or antibiotics started
   - a medication started or stopped
   - anything needing the parents: consent, a care meeting, discharge teaching
3. **Computed patterns.** Weight down two days in a row. More rules can be added later.

Each item:
- links to its source (the result or note) and shows the quote
- appears on the overview (red bar, with a count) and on that patient's detail page
- has a "Mark reviewed" button, for parents only. Pressing it records who reviewed the item and when, and everyone sees that. Reviewed items fade but stay visible for a while.

The list is "worth asking about," not an alert system. The page says so in one quiet line.

### 6.6 Updates

- **Schedule:** every 2 hours by default (configurable), using launchd. launchd runs a missed slot when the Mac wakes. A run at boot or login catches up after the Mac was off.
- **Refresh button:** runs the same full sync. If a sync is already running, the button shows its progress instead of starting another. After a sync finishes, a new one can't start for 5 minutes.
- **"Last updated":** shown per patient and based on the last *successful* pull. Failures show on the page while the last good data stays visible.
- **Drive time and weather:** refreshed on page load if older than about 15 minutes.

### 6.7 Pages

Layout mockups were reviewed during brainstorming (kept locally, not in the repo). Layout "A" was chosen.

**Overview**
- Top strip:
  - per-patient last updated, plus the refresh button
  - drive time home → hospital and back, with the usual time for comparison
  - current weather and the next few hours
  - the red follow-up bar with a count
- One card per patient, side by side on a laptop and stacked on a phone:
  - under the name: age (day of life and corrected gestational age) and length of NICU stay so far (days since NICU admission, from the Encounter start date)
  - weight with the change since yesterday and a 7-day trend line
  - length and head
  - latest feeds (tagged "from note")
  - count of new results
  - latest notable event
- Tapping a card opens that patient's detail page.

```
[Updated 7:42 AM · Refresh] [Home→Hospital 24 min (usual 18) · back 21] [54°F, rain after 3 PM]
[ ! 1 to follow up on: Twin B — bilirubin 11.2, above prior trend · view ]
┌ Twin A ──────────────────┐ ┌ Twin B ──────────────────┐
│ Day 19 · 33w 4d corrected│ │ Day 19 · 33w 4d corrected│
│ NICU stay: 19 days       │ │ NICU stay: 19 days       │
│ 1,842 g  +28 g  ▁▂▃▄▅    │ │ 1,705 g  +15 g  ▁▂▂▃▃    │
│ Length/head 42.5/30.1 cm │ │ Length/head 41.8/29.6 cm │
│ Feeds 28 mL q3h (note)   │ │ Feeds 26 mL q3h (note)   │
│ 2 new results            │ │ 1 new result ⚑           │
│ Notable: open crib       │ │ Notable: phototherapy    │
└──────────────────────────┘ └──────────────────────────┘
```

**Patient detail**
1. Header:
   - age: day of life and corrected gestational age (from birth date and gestational age at birth, in local config)
   - length of NICU stay: days since NICU admission (from the Encounter start; config can override it if the API's date is wrong)
   - after discharge: the total stay and the discharge date
2. To follow up on.
3. Growth: weight, length and head over the whole stay.
4. Feeds: charts of mL per feed and bottle or breast share by day, plus the latest feed details with a link to the source note.
5. Test results: new ones marked, lab flag, small trend line. Tap a test for its full history and normal range.
6. Care team notes: newest first, AI summary bullets, the full note one tap away, and "updated" plus "see what changed" for amended notes.

**"New" means** newer than the previous successful sync. The builder may refine this to "since this person last looked" if that turns out to be simple.

The parents review both pages twice (§7, milestones 8 and 10).

### 6.8 Drive time and weather

- **Drive time:** Google Maps Routes API with traffic, for both directions between home and the hospital. Both addresses come from local config. The API key goes in the Keychain.
- **Weather:** the US National Weather Service API (`api.weather.gov`, free, no key) for the hospital's location.

### 6.9 Who is viewing

- **Deployed:** Cloudflare Access adds the signed-in email to every request (`Cf-Access-Authenticated-User-Email`). The local config maps emails to display names and roles (parent or family).
- **Locally (development):** a dev setting picks a fake user.
- **Protection:** the app binds to `127.0.0.1` only, so the tunnel is the only way in from outside.

### 6.10 Deployment

- **Domain:** a dedicated domain on Cloudflare, not shared with other projects. Its name lives in local config only.
- **Tunnel:** a `cloudflared` ingress rule or a dedicated tunnel. If the host already runs `cloudflared` for other services, they must not be disrupted.
- **Access:** a Cloudflare Access application covering the **whole** domain (apex and every subdomain and path), with an email one-time-code login and a policy listing the parents and family. No part of the domain may be left ungated.
- **Background services:** the app server and the sync job run as launchd agents.

### 6.11 Design system and design reviewer

- **The design principles** live in `docs/design/principles.md`, built by blending:
  - Nielsen's 10 usability heuristics
  - Apple Human Interface Guidelines (iPhone-first)
  - WCAG 2.2 AA (contrast, text size, touch targets)
  - Tufte-style data display (high data-to-ink ratio, honest axes, sparklines)
  - a **calm clinical** lens: easy to scan when tired or anxious at 3 AM, red reserved for follow-ups, no alarm styling for normal values, light and dark themes
- **Tokens:** the principles become a small CSS token set (color, type scale, spacing, radii) that every page uses.
- **The design reviewer** is a project agent (`.claude/agents/design-reviewer.md`). It reviews rendered pages (screenshots at phone and laptop widths, using sandbox or synthetic data only) against the principles and returns ranked findings.
- **When the reviewer runs:** after the first page skeleton, after the pages are built on synthetic data, after each parent review's changes, and before deployment.

### 6.12 Testing and synthetic data

- **FHIR client and sync:** tested against Epic's sandbox patients and recorded sandbox responses. Change detection gets fixtures for amended notes and late-dated results.
- **Synthetic NICU stay generator:** builds a believable full stay for two patients as FHIR resources shaped like the real shape dump:
  - daily weights, weekly length and head
  - labs with some flagged values
  - two to three weeks of progress notes with feeds and events, including amended notes
  - one patient discharged before the other

  It seeds the database for page development, the design reviewer and the first parent review.
- **Notes AI:** hand-written synthetic notes with expected extractions. Tests cover the quote-check guard and schema validation. Live model calls in tests use only synthetic notes.
- **Follow-up rules:** unit tests per rule.
- **Pages:** rendered with seeded synthetic data and checked at phone and laptop widths.
- **No test fixture may contain real record content.**

### 6.13 Privacy and repo hygiene (public repo)

Committed:
- code, tests, synthetic fixtures and generator, docs
- `config.example.toml` with placeholders

Never committed (all git-ignored or stored outside the repo):
- the real `config.toml`: client IDs, patient display labels (if they're names), birth dates, gestational ages, home address, family names, emails and roles, domain
- the database, raw FHIR files, probe and shape-dump output, logs
- anything under `.superpowers/` or `.env*`

Docs and code may say twins, NICU and Sutter Health. They never name a family member, or give an email, address, birth date or the domain. Examples use placeholders such as "Twin A" and "Parent 1".

Logging and the commit-time check:
- Logs record counts, ids and timings only, never note text or values, unless a local debug flag is set.
- A **pre-commit check** blocks a commit when staged files contain any string from the local `config.toml` (names, addresses, emails, domain, client IDs). It also flags obvious patterns (email addresses, street addresses, dates of birth).

Other safeguards:
- One command wipes the database, the Keychain entries and the cached files.
- Commit author email: the parent may want to use their GitHub "noreply" address for this public repo.

## 7. Milestones and checkpoints

Each milestone ends with a commit checkpoint: the parent runs the git commands.

1. **Skeleton and hygiene:** repo layout, `.gitignore`, example config, pre-commit privacy check, design principles and the design reviewer agent.
2. **FHIR against the sandbox:** registration (the parent does the account steps), OAuth flow, full pull since birth, raw storage, change detection, and the `probe` and `shape-dump` tools.
3. **Real-account check (go / no-go).** The parent:
   - activates the production client
   - authorizes each patient using the account holder's login
   - runs `probe` and `shape-dump`, reviews the output, and shares it

   **Go** if progress notes come back for each patient and typically appear within about a day. **If notes are missing or consistently late: stop and rethink the project with the parents.** There is no automatic fallback to a growth-and-labs-only dashboard. The probe also reports how long access lasts, which decides whether phone re-login (§6.2) gets added.
4. **Normalization:** measurements, labs, notes with versions, meds and conditions. Uses the codes from the shape dump.
5. **Synthetic NICU stay generator** (§6.12).
6. **Notes AI:** extraction with the quote check, feeds and events, cost logging.
7. **Follow-ups:** the three sources and review state.
8. **Pages on synthetic data,** followed by a design review and **parent review #1.**
9. **Scheduling:** launchd jobs, catch-up, the re-login notice, the discharged state.
10. **Parent review #2 on real data,** run locally by the parent; Claude Code does not see it. Requested changes are described in words. Then a design review on synthetic data.
11. **Deployment:** domain, tunnel, Access policy. Final design review.

## 8. Left to the builder

- Exact FHIR search parameters and paging.
- The chart library (lightweight, works offline, handles dark mode).
- Table schemas and migrations.
- The AI prompt wording and JSON schema field names, within §6.4.
- How long reviewed follow-ups stay visible.
- The local re-login flow details (localhost redirect URI).
- Whether to add an ingress rule or a dedicated tunnel (§6.10).

## 9. Decisions log

| Decision | By |
|---|---|
| Official FHIR API only; no scraping, to protect the account | Parents |
| Claude API (`claude-opus-5-5`) for notes, swappable later | Parents (willing to open an API account) |
| Access for parents and close family, on phone and laptop, via Cloudflare on a dedicated domain | Parents |
| Overview layout A (one card per patient, stacking on phones) | Parents |
| Detail page sections and follow-up rules as in §6.5 and §6.7, revisited after data is visible | Parents |
| FastAPI + HTMX stack | Parents |
| A design reviewer with blended design principles | Parents |
| Real-account check early (milestone 3); stop and rethink if notes are missing or late | Parents |
| Redacted shape dump may be shared with Claude Code, after the parent reviews it | Parents |
| Data comes through one parent's MyChart proxy login; either parent may perform the login | Parents |
| Discharged patients stop syncing and keep their history; one-command wipe | Builder's suggestion, accepted |
| Parent review on synthetic data first, then on real data run locally | Builder's suggestion, accepted |
| Public repo. General context (twins, NICU, Sutter) is fine; no family names, emails, addresses, birth dates or domain. Parent and family roles stay. | Parents |
| Family may press Refresh; only parents mark reviewed | Builder's call |
| Every 2 hours by default, 5-minute refresh cooldown | Builder's call |
| Native launchd, not Docker; database in `~/Library/Application Support` | Builder's call |
| Google Routes API for drive time; NWS for weather | Builder's call |
| Notes in plain text with version history; verbatim-quote guard on every AI-extracted item | Builder's call |

## 10. Revisions after real data (2026-12-15)

The real-account check (milestone 3) and the notes explorer (about 240 notes, run by the parents) changed several choices. Where this section differs from §6, **this section wins**. Findings: `docs/decisions/2026-12-09-sandbox-findings.md`. Pending: the release-lag measurement (go criterion), due after a day of hourly syncs.

### 10.1 Go criterion, as met
The go criterion changes from "progress notes arrive within about a day" to: notes from physicians, nurses and dietitians exist and arrive daily, and the median release lag is about 24 hours or less. Met so far: daily physician notes (about one per child per day), nursing notes, 8 dietitian notes (typed "CarePlan Notes" with no API role), therapy, respiratory, lactation and social work notes. Open: the lag number.

### 10.2 Data sources (what comes from where)
- **Structured API (wins over notes):** vitals (heart rate, respiratory rate, SpO2, temperature, blood pressure) and about 21 weights per child from Observation; labs from Observation and DiagnosticReport; admission time from Encounter.
- **Notes (the core):** weights not in Observation, feeds (volume, duration, route), feeding scores, bradycardia and apnea events, respiratory support, medications, specialist visits, plans, discharge planning. Author profession comes from the note text (AI-read) and the NUCC code when the API gives one.
- **Not available from the API:** medications, conditions, care plans, immunizations (empty). Dietitians are not identifiable by API role.
- **Binary note content changes on every read** (volatile). Plan 2 fetches a note's text once, and again only when its DocumentReference changes, and does not hash Binary data for change detection. Plan 2 also adds retries with backoff on connection errors.

### 10.3 Notes AI step (replaces §6.4's model and cost lines)
- **Model:** `claude-sonnet-5-5` at low effort by default (config can change it). Measured cost: about $0.009 per note, so new notes cost cents per day and the backfill about $2. Same quote-guard and "from note" tagging as §6.4.
- **New or changed extractions:**
  - **Feeds:** volume per feed in mL **and minutes per feed** ("28 mL in 25 min"), route (breast, bottle, tube), milk type.
  - **IDFS scores:** the Infant-Driven Feeding scales as written in the note (readiness and quality scores and any technique notes). The code stores the text of the score exactly as written and never infers one.
  - **Bradycardia and apnea events:** count in the period the note covers, the time of each event if stated, whether stimulation was needed. Used for the daily tracker (10.4).
  - **Specialists seen:** which profession visited or wrote (physical, occupational, speech, music and developmental therapy, lactation, dietitian, respiratory therapy, social work, case management), with the note time. Used for "who visited" (10.4).
  - Weights, measurements and notable events as in §6.4.
- If a value is not stated in the notes, the dashboard shows "not stated", never a computed or guessed value.

### 10.4 Overview card additions (replaces the card in §6.7)
Per child, in this order:
1. Age (day of life, corrected age) and NICU stay (days).
2. Weight with the change since the last weight and a 7-day trend; length and head when available.
3. **Feeding:** latest "xx mL over xx min", route, and the latest IDFS scores (tagged "from note").
4. **Bradycardia tracker (daily):** events today, **time since the last event**, and a small 7-day count strip. Tagged "from notes, may be incomplete". When a note gives a count but no times, the card shows the count and the note time and says "time not stated".
5. Respiratory support.
6. **Who visited:** last seen per specialty (for example "Dietitian 2 days ago", "Lactation today", "Music therapy yesterday"), from the notes' authors and times.
7. Count of new results and the latest notable event.
8. Open follow-ups.
Every item links to its source note on the detail page (parents only).

### 10.5 Follow-ups (amends §6.5)
- Bradycardia and apnea are a **daily tracker** (10.4), not follow-up items.
- The infrequent items stay follow-ups: head ultrasound, eye exam or screening, anemia monitoring, jaundice or phototherapy, medication changes, transfusions, infections or antibiotics, planned tests, discharge planning and teaching.
- Lab flags and computed patterns are as in §6.5.

### 10.6 Who sees what (amends §6.9)
- **Family:** the overview page only, including its content in 10.4. Detail pages, notes, labs, follow-up review and every URL under them return "not allowed" for family. A family member sees no link to them.
- **Parents:** everything. Only parents mark follow-ups reviewed. Family may use Refresh.
- Enforced in the app from the Cloudflare Access email and the config mapping, not only in the page layout (every detail route checks the role).

### 10.7 Plan split
The remaining work is three plans, in this order:
- **Plan 2, data pipeline:** sync hardening (retries, fetch Binary once, the sync lock), normalization (measurements, events, feeds, specialist visits, notes with versions), the extraction step above with the quote guard and cost log, follow-up and tracker computation, and a synthetic NICU stay generator. Tested end to end on synthetic data.
- **Plan 3, web app:** FastAPI + HTMX pages (overview, detail), roles, refresh button, design review and parent review #1.
- **Plan 4, running it:** launchd scheduling and catch-up, drive time and weather, the Cloudflare domain, tunnel and Access policy, parent review #2 on real data.

### 10.8 Decisions
| Decision | By |
|---|---|
| Feeding shows volume and duration; IDFS scores shown as written in the notes | Parents |
| Overview shows everything on the card plus which specialists visited | Parents |
| Bradycardia events are tracked daily (count, time since last); other follow-ups are infrequent items | Parents |
| Family sees the overview only; parents see everything | Parents |
| Notes AI default model Sonnet 5.5 at low effort; about $0.009 per note | Parents |
| Dietitian check: dietitian notes exist (typed "CarePlan Notes") | Measured |
| Plan split into data pipeline, web app, running it | Builder's call |

## 11. Revisions before the web app (2026-12-16)

Where this section differs from §2, §6 or §10, **this section wins**. Evidence: `docs/decisions/2026-12-16-pipeline-real-data-check.md`.

### 11.1 Two roles, one view
Only close family and the parents will have access. **Everyone** who passes Cloudflare Access sees every page (overview, detail, notes, labs, follow-ups, summaries). **Only parents** may press Refresh, press "Regenerate now" on a summary (both cost money and load the hospital account), and mark a follow-up reviewed (the review records the display name). Family sees those buttons absent, not disabled. The config maps each email to a display name and a role (`parent` or `family`). An email that is not in the config gets "not allowed" even if Access let it through. The role is enforced on the server for every POST, not only in the page. Supersedes §6.9 and §10.6 (family no longer limited to the overview) and keeps §2's rule that only parents mark reviewed.

### 11.2 Daily AI summary (detail page)
**Purpose:** one long-view summary per child: the whole stay so far, with progress, concerns and goals. It sits at the top of the detail page, above "To follow up on".

**Input (decision: not "all notes"):**
- Sending every note daily was weighed and rejected. The notes are heavily copied forward, so most tokens repeat. The cost grows without bound (about 6 to 7 notes per child per day) and will exceed a practical context in about a month or two. Long inputs also make details in the middle easier to miss.
- Instead the model gets, per child:
  1. **The verified timeline from the database, for the whole stay:** weights and measurements by day, feeding orders and intake and IDFS by day, bradycardia day flags, respiratory support changes, notable events (with quotes), labs. It is compact, already quote-checked, and grows slowly.
  2. **Full text of the last 3 days of notes** from every discipline, with the newest physician note first.
  3. **The first physician note** (background: gestational age, diagnoses at admission) and the **latest dietitian note**.
- Estimated size is 25,000 to 60,000 input tokens per child, roughly 10 to 25 cents per child per day at the measured Sonnet 5.5 rate. Summaries do not read earlier summaries (that compounds errors).

**Timing:** physician progress notes are written late morning to mid-afternoon Pacific, and the release lag is 1 to 6 hours. A 7:30 AM PT run therefore always has yesterday's physician note, plus the overnight and evening nursing notes. The page says "through <time of the newest note>" so nobody mistakes it for today's note. A "Regenerate now" button (cooldown, cost-capped) is for the afternoon. The schedule itself belongs to Plan 4.

**Output (structured, no free-form essay):** sections `progress`, `concerns`, `goals` (what the team is working toward), `questions_for_team` (suggestions only). Each item is a short sentence plus **source references** (a note id or a timeline key). A guard drops an item if a reference does not exist, or a number in the sentence does not appear in the cited source. The page tags it "AI summary, checked against the notes" and always shows "Not medical advice. Ask the care team." Items link to their source on the same page.

**Storage:** a local table keyed by patient and local date; regenerating replaces the day's row and keeps the previous one for one day.
**Cost control:** one call per child per day, a hard cap per run, and the call is skipped when no new note arrived since the last summary.

### 11.3 Plan split (amends §10.7)
- **Plan 3 (web app):** the app skeleton and one-role access, the view layer over the derived data, the overview and detail pages, Refresh, the daily summary (input builder, guard, storage, `nicu summarize`, display), design review and parent review #1.
- **Plan 4:** launchd (sync, pipeline at the usual cadence, summarize at 7:30 AM PT), catch-up, drive time, weather, Cloudflare domain, tunnel and Access, parent review #2 on real data.

### 11.4 Decisions
| Decision | By |
|---|---|
| Family sees everything; only parents Refresh, Regenerate and mark reviewed | Parents |
| Daily AI summary of the whole stay on the detail page | Parents |
| Summary input is the verified timeline plus recent notes, not all notes | Builder's recommendation (open to change) |
| Summary runs 7:30 AM PT, with a regenerate button | Builder's recommendation (open to change) |

## 12. Revisions after the data review (2026-12-22)

Where this section differs from the sections above, **this section wins**.

- **Phone first:** the dashboard is mostly read on a phone. Judge every change at 390 px first.
- **Repeated weights:** a note weight equal to the last charted one from an earlier day is not a new measurement. The weight always shows when it was charted.
- **24 h intake** names the hours it covers (§19), and is called an older note after 36 hours.
- **"New" results** are those first seen in the last 24 hours (replaces "since the previous sync", §6.7).
- **Partial syncs** show the update time and name only the twin that was missed.
- **Dated follow-ups** stay listed through their date, even when reviewed (amends §6.5). Open items come first.
- **Overview order:** follow-up banner, both twins' tiles, weight chart, details. A tile is two by two: weight, feeding, breathing, bradycardia. The follow-up count is only in the banner, which names the twin.

## 13. Extraction test set (2026-12-22)

`nicu eval-extract` scores note extraction on 32 invented notes with answer keys (`src/nicu/evals/`). It uses the real prompt, runner and quote guard with a throwaway database, and never opens the real one or its config.

- Without `--yes` it only prints the estimate. `--max-usd` (default 1.00) caps a run.
- Answers are saved in `out/extract-eval/` (not in git). `--rescore FILE` scores them again for free.
- Run it before and after every prompt or model change. Change the prompt only against the tuning cases; the held-out cases show whether an improvement is general, and their failures are printed only with `--show-holdout`.
- New cases are invented from scratch, never edited from a real note.

## 14. Path home and facts-v4 (2026-12-22)

Needs Sonnet 5.6: the answer format is over Sonnet 5.5's size limit.

- **New facts:** total taken by mouth, bed type, caffeine status, whether a bradycardia item is current, past or a standing remark, and each follow-up's topic and date.
- **Standing remarks** ("occasional events", no count or time) are not counted as events and do not move the last event, but they are never hidden: the day reads "occasional events mentioned", a "none reported" becomes partial, and the last event says when later notes mention occasional events. A count, time, date or period always beats the standing label, and in a nurse's shift note the words count as events that day, count not stated.
- **Follow-ups about one specific test** (eye exam, head ultrasound, hearing, newborn, car seat, heart screen) are one item per due date however they are worded. A new date is a new item. Earlier reviews carry over. "Week of" beats a single day.
- **Path home** sits after the key facts on a twin page: by mouth, bed, caffeine, last brady, coming up. Each row gives the newest statement and its note time, or "not stated". It never judges readiness.

## 15. Daily summary v3 (2026-12-22, amends §11.2)

- **Model:** Sonnet 5.6 at low effort. On the test set, medium effort and Opus 5.6 were no better.
- **Page order:** follow-ups, key facts, stay summary, Path home (amends §14): the summary is what is new each day.
- **What changed** leads the summary; the rest is folded under "Show full summary". It counts from the newest note covered by the last summary of an earlier day (one day back without one). When nothing changed, it says so.
- **Every source is marked** new, current or earlier. The heading names the previous summary. The guard drops a "what changed" item without a new source, and a concern, goal or question that rests only on earlier sources, so an old discharge estimate is never shown as the plan.
- **Reasons** for a change are given only when a source states them.
- **The timeline** also holds the daily amount by mouth and bed and caffeine changes.
- **Drop counts** and the start of "what changed" are stored with each summary.
- `nicu eval-summary` scores the prompt on invented stays (`src/nicu/evals/summary_cases.py`); without `--yes` it only prints the estimate. Run it before and after a prompt or model change.

## 16. Growth standard and blood sugar (2026-12-22)

- **Growth charts** on a twin page place points by date. With `sex` set for a patient in the config, they show the 10th to 90th percentile band and the 50th percentile by corrected age (27 to 64 weeks) from the INTERGROWTH-21st preterm postnatal standards. Without it, no band. The caption names the standard.
- **Why not Fenton:** its data is given out by its author on request and may not be put in a public repository. `derive/growthstd.py` is the one place to change if that data is obtained; keep it outside the repository.
- **Two standards side by side:** a table gives the care team's Fenton percentiles (highlighted, from the newest dietitian note, read by pattern and not by a model) beside INTERGROWTH-21st ones calculated for the same measurement day. The weekly Fenton weight percentiles follow. The two can differ by 20 points or more, and a fold explains what each one compares.
- **Average gain** over the last week in g/kg/day, from weights 5 to 7 days apart.
- **Blood sugar** has its own section: latest reading, the last 14 days as a chart, every reading as a table. The lab's flag decides low and high; the shaded range is the lab's own.
- **Feeding changes** (calories, tube feed length) are numbered on that chart. The last value stated on a day counts; a single day that goes straight back is treated as copied text, and therapy and lactation notes are not used. No cause is claimed.
- The paired overview chart keeps no band.

## 17. Wording (2026-12-22)

- **No implied disclaimers.** The page does not repeat "ask the care team", "as written in the notes" or similar, and charts carry no "scale starts at" footnote. The AI summary keeps its disclaimer. An empty follow-up list reads "Nothing flagged in the notes."
- **IDFS** is explained in one line: lower is better, 1 is the best score.
- **The feeding tile** shows the average per feed beside the 24 h total: the total divided by the feeds in a day at the ordered interval, or 8 when no order states one.

## 18. Design review fixes (2026-12-23)

- **Bradycardia:** an event needed help when a note says touch, oxygen or another intervention. The tile, the strip and "Last needing help" on Path home show it. A day with events but no number is never left out: totals read "at least", and the strip shows 1+. Counts from separate nursing shifts add up; notes near shift change, timed events and repeated words do not.
- **Both brady strips use one fixed scale**, so the twins compare. A dash means not in the notes; ? means unclear.
- **Bottles:** the amounts by mouth in the newest note that states them are shown as bottles, never as a whole feed. Amounts from different notes are not added.
- **Latest notable event** shows the note's own words, never a category alone.
- **Test results** lists what is new or was flagged in the last 7 days; the rest is folded. Specimen details are left out, and blood sugar has its own section.
- **Follow-ups dated more than 14 days away** are listed under "Later", without the alert color, and are not counted.
- **Daily intake:** when the notes AI skips a note's intake table, code reads the finished day's total from it. Totals no baby could take are refused.
- **Daily summary (v3.1):** the prompt explains that AC means before a feed and PC after.
- **Scheduled runs** go ahead on fresh data when notes are still unread, for example right after a sign-in.

## 19. Audit against the notes (2026-12-23)

- **Authors:** a nursing "End of Shift Note" that names no author counts as a nurse's note.
- **Bed:** when a doctor's interval history names one bed and the AI read another from that note's physical exam, the history wins: exam lines are repeated for days.
- **Tube feed length:** a length a doctor's plan gives with a date replaces the order in the same note while that order still shows the earlier length. The page names the plan's date and what the order says. The blood sugar chart dates the change from the plan.
- **Daily intake** is shown on the day it covers, 7 AM to 7 AM, not the day of the note.
- **Bottles:** "26, 33, & 12 mls" gives three amounts. When the newest note is from a later shift, the bottles of the shift before are shown beside it.
- **Bradycardia:** a count that comes only from the night shift says so, because it can include the evening before.
- **Latest notable event** skips lines an earlier note already had, and a diagnosis its author's next note no longer mentions.
- **Bottles written as percentages** ("PO attempts x 3; intake of 50%, 25%, & 80%") are worked out from the feed size ordered when the nurse wrote the note, and shown as "about" with the percentages. Only a note that counts the attempts and gives one percentage for each qualifies; shift and daily averages never do.

## 20. Overview context (2026-12-23)

- **Every overview number names its hours, day or note.** The weight change says "since Tue", the latest bottle gives its note's time, and the brady tile says today, part of today or overnight.
- **Bradys:** a day without a count reads "No count in today's notes", with the last event. It never reads as none.
- **Feeding tile:** the share by mouth stands beside the 24 h total only when both cover the same day. mL/kg/day is on the twin page only.
- **The banner** names each twin's first follow-up and how many more there are.
- **The lower rows add to the tiles:** the week's bradys, the feeding order and scores with their dates, length and head with the day measured, and the last visit. The breathing row gives its note's time.
- **The update line** shows its time on phones too.

## 21. Share by mouth, by day (2026-12-23)

- **Where:** a bar chart under Path home on a twin page, and inside the overview's Feeding row. The row's preview compares the newest share with a week earlier, or with the first day until there is a week.
- **Days** are the ones the 24 h totals cover, 7 AM to 7 AM. The chart starts at the first day with any by mouth and rolls over 7 days. It appears once two days have a share. A nurse's "in the past 24 hours" runs up to the note, so it counts for the day it overlaps most: written at 1 AM on Tuesday, it is Monday's.
- **A day without a share is a dash, never 0%.** Totals for one shift are left out. The axis always runs from 0 to 100%, so days and twins compare.

## 22. Photos (2026-12-23)

- **Source:** one local folder, `photos/` in the project (`photos_dir` in the config moves it). Git ignores it, and the privacy check refuses a commit with anything from it or any JPEG or HEIC file. Photos never go to Claude. There is no upload and no sorting by twin.
- **Dates:** a date typed in front of the file name, else the photo's own date, else the stamp phones put in the name. Nothing is guessed: a photo without a date, dated before the birth or in the future, or that cannot be opened is left out, and the page names it.
- **Copies:** the pages show JPEG copies of at most 1600 px with no metadata (no location), kept in the private data folder and removed with their original. Originals are only read.
- **Photos page:** opens on the newest photo. A slider stop is a day with photos, so a busy day takes no more room than a quiet one; arrows and swipes move by photo. Date, days old and corrected age lie on the photo.
- **Overview:** one photo a day, the same for everyone, after the medical cards. "Show another" picks at random. A photo problem never takes the overview down.
- **Caching:** a browser may keep a photo for an hour; `private` keeps it out of Cloudflare's cache.
- **Approaches considered:** a slider stop per photo (busy days would take over), an upload page (not needed: one person adds them), and the Mac's own converter instead of Pillow (it does not reliably drop the location).

## 23. Shift shares and exact daily shares (2026-12-31)

- **Source order for a day's share by mouth:** the doctors' intake table (mL by mouth of mL given, read by code), then a stated 24 h percentage, then a line without a period ("~50% PO"). That line is rounded and repeated for days, so it is used only when a day has nothing else, and it says "about".
- **The table** counts only when its rows line up with its header. A day counts once it is over and its night shift is filled in. More than 250 mL/kg is a charting slip and is refused.
- **Latest shift:** the newest of a nurse's "40% in 12 hrs" and the table's newest shift, for 36 hours. It has its own row under Path home and is in the Feeds text. The overview tile shows it or the latest bottle, whichever note is newer. While a shift is running, the one before it is named too.
- **No amounts, no guess:** a shift whose notes give no amount or percentage is not filled in.
- **AI summary (summary-v3.2):** its timeline uses the same source order and dates each share by the morning the day ended. Notes still carry the rounded line, so the prompt says to use the timeline's figure. The answer limit is 8,000 tokens, because full answers had grown to about 4,000 and were being cut off and paid for again.
- **Overview:** the newest day's share by mouth leads each twin's tile, as large as the weight, with its hours, a comparison with a week earlier, the week as bars on 100% tracks, and the latest bottle or shift. The chart that was inside the Feeding row moved there. Without a share from the last few days the tile looks as before.
- **80% line:** both charts of the share by mouth have a dashed line at 80%. Several days at or above it is this NICU's milestone for removing the feeding tube (told by the parent, not read from the notes). The page marks the line and never says a twin has met the milestone.
