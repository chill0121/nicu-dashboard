# Parent review #1: the web app on invented data

Everything here uses invented data ("Twin A", "Twin B"). Nothing real is read, and nothing real needs to be pasted anywhere.

## Start it (fish)

```fish
cd ~/dev/nicu-dashboard
set D /tmp/nicu-synthetic
.venv/bin/nicu synthetic load --data-dir $D
.venv/bin/nicu serve --config $D/config.toml
```

Open http://127.0.0.1:8000 . You are signed in as an invented parent. To see what family sees, stop the server and edit `dev_user` in
`/tmp/nicu-synthetic/config.toml` to the family address, then start it again.

Optional, to see the daily summary (about 3 cents; it sends only the invented notes):

```fish
.venv/bin/nicu summarize --config $D/config.toml --yes --force
```

Do not press Refresh or Regenerate on this copy. They would try to use the real sync and API, which this invented copy has no login for.

## What to look at

0. **Navigation:** a left sidebar (Overview, Twin A, Twin B) on a wide window; on a phone-width window a bar along the bottom with the same three. The current page is filled with a bar and a check or underline.
1. **Overview** (open it on your phone too, same address needs the computer's network name, or just shrink the browser window to phone width):
   card order, whether the first thing you see is what you would look for first, the wording of "not stated", the bradycardia strip, "who visited" (open the row: it lists everyone).
2. **A detail page** (tap a twin): section order, the jump list, the summary at the top, follow-ups ("From the note", "Ask the care team"), growth
   charts, feeding block (the latest feeding-skills score and the last five before it as numbered dots), test results, notes list and the full-note page.
3. **The summary:** are progress, concerns, goals and questions what you would want each morning? Anything alarming, confusing, or missing? Is
   "through <time>" clear? Would you want it shorter or longer?
4. **Family view:** no Refresh, no Mark reviewed, no Regenerate.
5. **A twin with little data:** the tool shows what is not known rather than a blank or a reassurance.

## How to give feedback

Describe changes in words (for example "move bradycardia above feeding", "the summary is too long"). Real-data review comes later, run locally by you.
