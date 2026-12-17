# Plan 2 real-data check (extraction `facts-v3`)

Date: 2026-12-16. Counts only, from `nicu derived-report`. No note content.

## Run
- All notes extracted for both children: ok=126 and ok=125, no refusals, truncations or invalid outputs.
- The first attempt (`facts-v2`) failed every call with HTTP 400 ("compiled grammar is too large"). The schema had 18 nullable fields. Fix: the schema sent to the model has no nullable fields (`-1` and `""` mean "not stated"; the models convert them back to `None`). Prompt version is now `facts-v3`. A test keeps `anyOf` out of the wire schema. The fake client cannot catch this class of error, so schema changes need one real call.
- Cost of a full extraction: about $4.1 for 251 notes (about $0.016 per note; roughly 3.2k input tokens per note including the prompt and schema). The daily cost for new notes stays in cents.

## Hard-fail rules
| Rule | Result |
|---|---|
| Guard drops above 25% of extracted items | Pass: 6.1% (twin_a) and 9.6% (twin_b) |
| An extracted value contradicts MyChart | No contradiction found in the two earlier spot-checks. A new check is pending (see below) |
| A bradycardia day total differs from the notes | Pending the same check |

## Yield (kept items)
- Weights: 32 and 31 notes with a weight, 36 and 33 measurements. All kept.
- IDFS scores: 42 per child, all kept.
- Feeding orders: 50 and 47 kept, from 63 and 79. Volume per feed present in 23 and 2, duration in 49 and 31, calories in 20 and 15.
- Daily intake totals: 15 and 13 kept, from 21 and 19.
- Actual feeds ("feeds given"): 0 and 1. The model returns almost none. The card is covered by the order, intake and IDFS instead.
- Bradycardia: no event has a stated clock time (time_text empty on 100% of rows). Day flags are mostly "events, count not stated". Only one day total has a count (twin_b). "None reported" is kept for 5 and 4 of 15 and 12 statements.
- Date shapes: `undatable_rows=0`, `date_not_captured=0`. No new date format problems.
- Timing: the notes appear within 1 to 6 hours of the first sync; most are backfill.

## Guard drop reasons (what to fix)
1. Feeding order, `unit_missing` (4 and 29) and `number_not_in_quote` (9 and 3). The order line has the per-feed volume as a bare number before "Infuse Over (min)", which the unit check rejects. This is why volume is missing on the card for twin_b. Fix offline with `nicu reguard` (no API cost).
2. Bradycardia, `status_unverified` (10 and 8). About two thirds of "none reported" statements fail verification. The reason is unknown; need a counts-only shape diagnostic before loosening anything.
3. Intakes, `pair_mismatch` (4 and 4). Acceptable; the layout rule is deliberately strict.
4. Bradycardia counts removed as ungrounded (3 and 8). Acceptable (days show "count not stated").

## Decision
Go for Plan 3 (web app) once the user's spot-check below passes. The two guard fixes do not block the UI; they improve the feeding card and "no events" days.

Spot-check requested (one item per child, in MyChart):
- twin_b: day -3 shows a bradycardia total of 1, and day -1 shows 0. Compare with the notes for those two days.
- Any extracted value that disagrees with MyChart counts as a hard fail.
