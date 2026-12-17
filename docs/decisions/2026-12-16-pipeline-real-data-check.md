# Plan 2 real-data check (extraction `facts-v3`)

Date: 2026-12-16. Counts only, from `nicu derived-report`. No note content.

## Run
- All notes extracted for both children: ok=126 and ok=125, no refusals, truncations or invalid outputs.
- The first attempt (`facts-v2`) failed every call with HTTP 400 ("compiled grammar is too large"). The schema had 18 nullable fields. Fix: the schema sent to the model has no nullable fields (`-1` and `""` mean "not stated"; the models convert them back to `None`). Prompt version is now `facts-v3`. A test keeps `anyOf` out of the wire schema. The fake client cannot catch this class of error, so schema changes need one real call.
- Cost of a full extraction: about $4.1 for 251 notes (about $0.016 per note; roughly 3.2k input tokens per note including the prompt and schema). The daily cost for new notes stays in cents.

## Hard-fail rules (final, after the Task 15 fixes and an offline re-guard)
| Rule | Result |
|---|---|
| Guard drops above 25% of extracted items | Pass: 5.1% (twin_a) and 3.8% (twin_b) |
| An extracted value contradicts MyChart | Pass: no contradiction in the user spot-checks |
| A bradycardia day total differs from the notes | Pass: four twin_b days (12/11, 12/12, 12/13, 12/15) were checked against the notes and the tracker matched |

Task 15 (found by the user's check of day totals against MyChart) fixed four guard faults, all offline with no extra API cost:
- a negation elsewhere in a line ("no apnea") dropped a counted event;
- a date in the line that the model did not copy moved the event to the note's own day (the guard now recovers a single date in the same sentence, accepts the typo `12/:07`, and drops a row whose date cannot be recovered);
- a count with words between the number and the event term was lost ("1 self resolving B/D");
- short or context-dependent "none reported" statements failed verification (a bare "no events" is now accepted when its line is about breathing or status).
It also added `nicu brady-trace` (prints note quotes locally for one day; not for pasting into an AI tool) and `none_partial` for a "none" that covers only one shift.

## Final yield (kept items, both children)
- Weights 63 notes (69 measurements); IDFS 84; feeding orders 125 (volume per feed 25, duration 104, calories 63); daily intake totals 28.
- Bradycardia: no event has a stated clock time. "None reported" kept 22 of 27. Day flags are counts, "some" (events noted, count not stated), "none" or "ns".
- Remaining drops: feeding order volume or number not in quote (about 17 orders, mostly a layout the guard does not read; the card still shows order, intake and IDFS) and intake row mismatches (12, strict by design).

## Decision
**Go for Plan 3 (web app).** Known gaps carried into the dashboard design:
- No "since last event" in hours (the notes carry no event times): show "last recorded N days ago".
- Per-feed volume is missing for most of twin_b's orders; the daily intake total carries actual volume.
- Actual feeds given are almost never extracted; the card uses order, intake and IDFS.
- A re-extraction (prompt change) costs about $4 for the current notes; guard changes cost nothing (`nicu reguard`).
