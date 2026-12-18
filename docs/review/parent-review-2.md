# Parent review #2: first real run, behind the tunnel

This is the first time the dashboard runs on real data from a background service. Do the steps in order. Nothing here needs real values pasted back to anyone.

## Before you start
Work through `docs/deploy/cloudflare.md` first (domain, tunnel, Access, `public_host` in your `[web]` table and `[web.access]` in the local config).

Run every command from `~/dev/nicu-dashboard` as `.venv/bin/nicu ...`. Where a path says `<data_dir>`, use your real data directory in double quotes (fish; the default one contains a space).

**The agents run only while you are logged in and the Mac is awake.** Nothing updates while it sleeps or is shut down, and the public address is down too. In System Settings, General, Login Items, "Allow in the Background" must be on for the python and cloudflared items, or nothing runs. For overnight updates keep the Mac awake when the display is off (System Settings, Energy).

## 1. Google Cloud and the Routes key (drive times)
1. In the Google Cloud console create a project and enable the **Routes API**.
2. Enable billing on the project. New accounts get a free credit, and a few requests every 15 minutes stays small; set a budget alert anyway.
3. Create an API key, restrict it to the Routes API.
4. Store it (read from stdin, nothing is echoed):
   ```fish
   cd ~/dev/nicu-dashboard
   .venv/bin/nicu context-key set
   ```
   The web agent reads the key once, when it starts. If you set or change the key after the service is installed, re-run `.venv/bin/nicu service install --with-tunnel` afterwards (it restarts the agents, and starts a paid run if the data is stale; add `--no-start` to avoid that).
5. Add the addresses to the local config file only (never the repo). See `config.example.toml` for the `[context]` keys: home and hospital address, hospital latitude and longitude.

## 2. Install the service
Installing starts a **paid pipeline run immediately**: the pipeline agent syncs and sends new notes to the Anthropic API (within `ai.max_notes_per_run` and `ai.max_usd_per_run`), and a summary is generated at once if it is after 07:30. To avoid that, add `--no-start`; the agents then first run at their next scheduled slot. Before the first install, check that port 8000 is free (another local project may use it).
Choose one. To install **without** starting a paid run now:
```fish
.venv/bin/nicu service install --with-tunnel --no-start
```
After the first scheduled slot has run, re-run the plain command below once: `--no-start` also drops the catch-up run at login and wake, and the plain install brings it back (it costs nothing when the data is fresh). To install and start the first run now:
```fish
.venv/bin/nicu service install --with-tunnel
```
Do not run both back to back: the second one starts the run the first one avoided.

## 3. First install verification
Tick each line and note PASS or FAIL.
- `.venv/bin/nicu service status` shows the agents loaded and the bind line reads exactly "listens on 127.0.0.1 only". "not listening" or "bind check unavailable" is not a pass: the web agent should be running, so find out why.
- The `launchctl` parsing shows a real last exit code. After their first run, the pipeline and summarize agents should show a number (such as 0) on the `last exit` line of `.venv/bin/nicu service status`. The web and tunnel agents are KeepAlive and may legitimately show `n/a` if they never exited. Also compare with `launchctl print gui/(id -u)/<label>` and note whether the real text contains "last exit code = N". If a scheduled agent still shows `n/a` after it has run, report FAIL.
- Keychain from the background agents. The scheduled pipeline reads the Anthropic key, the MyChart tokens and the signing key and writes the rotated refresh tokens; the web agent reads the Google key. Items stored by another tool, or after a Python upgrade, can make macOS show an "allow access" dialog that a background agent waits on forever. After the first pipeline run: `.venv/bin/nicu service logs` shows no "Could not read the API key" and no "No API key" line, and `service status` shows the pipeline `last exit 0`. A non-zero pipeline exit together with a "No usable API key" line in the log means the key cannot be read: the dashboard then also shows a note that new notes were not read. If a Keychain dialog appears, choose "Always Allow". A pipeline that stays "running" in `service status` for a long time usually means a hidden Keychain dialog is waiting for you. Re-check this after every Homebrew Python upgrade.
- Log rotation works with launchd (the log file is not left with a hole after a truncate). The web access log is off, so use the pipeline agent: note the size of the pipeline log (`ls -l "<data_dir>/logs/pipeline.log"`). Run `.venv/bin/nicu service status` (it rotates a log if it is over 1 MB; to force the case, temporarily truncate with `: > "<data_dir>/logs/pipeline.log"`). Then run the agent once with `launchctl kickstart gui/(id -u)/<prefix>.pipeline` (the label prefix is `[service] label_prefix`; when the data is fresh it prints "fresh" and costs nothing, but when it is stale this starts a real paid run). Check that the file grows again, and that `xxd "<data_dir>/logs/pipeline.log" | head -2` shows no run of `00` bytes at the start. If the file stops growing or starts with zero bytes, report FAIL for this line (and only that line, no log contents).
- `.venv/bin/nicu service logs` shows no tunnel text: it only reports a line count and age for the tunnel log (that log can hold tunnel ids; never paste it).
- `.venv/bin/nicu check-deploy` prints only PASS lines.
- Catch-up after sleep. Put the Mac to sleep for at least two hours (or overnight), wake it, wait about 10 minutes, and run `.venv/bin/nicu service status`: the pipeline "last success" should be within about 10 minutes of waking. If it is not, report FAIL.

## 4. First real Refresh and Regenerate
On the real data, open the dashboard and press Refresh, then Regenerate (the summary). Look for: Refresh finishes and "Updated ..." moves forward; the summary text matches the notes; if a MyChart login is needed the banner tells you to run `.venv/bin/nicu auth <patient_key>` (from `~/dev/nicu-dashboard`). Regenerate costs a few cents.

## 5. Phone check through the tunnel
On your phone (mobile data, not home Wi-Fi) open `https://dashboard.example.com`. Expect the Access one-time-PIN screen, then the dashboard. Check: the drive and weather strip, bottom navigation, Refresh button as a parent, and that family sees no Refresh or command text.

## What to send back
Pass/fail lines only, for example:
```
PASS service status loaded + bind
PASS launchctl last exit code (real for pipeline/summarize, n/a allowed for web/tunnel)
PASS log keeps growing after truncate, no leading zero bytes
PASS check-deploy 15 of 15
PASS refresh / regenerate
PASS phone through tunnel
```
No hostnames, addresses, keys, emails or screenshots of real data.
