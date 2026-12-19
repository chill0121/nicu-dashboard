# Putting the dashboard behind Cloudflare Access

Placeholders only here: `dashboard.example.com` is your dedicated domain, `team.example.cloudflareaccess.com`
is your Access team domain, emails are `@example.com`. Keep the real values in the local config file only.
This uses its own domain and its own tunnel, separate from any other tunnel you run.

## 1. Domain
1. Buy a dedicated domain at Cloudflare Registrar. Its DNS then lives in your Cloudflare account.
2. Nothing under this domain may be left ungated. Do not host anything else on it.
3. Before anything else, open the domain's DNS page in the Cloudflare dashboard: the domain must be **Active** and must have **no records at all**. If it already has records (another project's tunnel, for example), it is not dedicated: choose a different domain. Do not add Access or DNS changes to a domain that other things use.

## 2. Install cloudflared and create the tunnel
Install the client first; `nicu service install --with-tunnel` refuses to run without `cloudflared` on PATH:
```fish
brew install cloudflared
```

**Do not disturb an existing cloudflared setup.** If another project already uses cloudflared, leave its tunnel, its `~/.cloudflared/` folder (including `cert.pem` and the credentials JSON files) and its config exactly as they are. Nothing in this checklist writes into `~/.cloudflared/`, and the existing tunnel setup must stay untouched. This setup uses its own login certificate, its own named tunnel, its own credentials file and its own `<data_dir>/cloudflared/config.yml`, all under `<data_dir>/cloudflared/`.

`<data_dir>` is an absolute path and the default one contains a space, so in fish put every such path in double quotes, for example `"$HOME/Library/Application Support/nicu-dashboard/cloudflared"`. Use your real data directory.

First, record the other tunnels so you can prove they were not touched (it prints names and ids on your screen only; do not paste it). Skip this if you have no other cloudflared setup:
```fish
cloudflared tunnel list
```

**Log in under a throwaway home folder.** `cloudflared tunnel login` has no option for where it writes: it always saves its certificate as `.cloudflared/cert.pem` under the current user's home folder, and it refuses to run when one is already there. The dedicated domain is a new zone and needs its own certificate, so give the command a home folder of its own inside this project's data folder. Your real `~/.cloudflared/` is then neither read nor changed:
```fish
mkdir -p "<data_dir>/cloudflared/home"
env HOME="<data_dir>/cloudflared/home" cloudflared tunnel login
```
Pick the new domain's zone in the browser window that opens (the certificate is tied to the zone you pick, and `route dns` writes records into that zone; picking the wrong one puts records in the wrong place, so check which domain you clicked). The certificate should now be at `<data_dir>/cloudflared/home/.cloudflared/cert.pem` (verify against Cloudflare docs: check that the file exists there, and that nothing new appeared in your real `~/.cloudflared/`). Keep it out of the repo. From here on pass it explicitly with `--origincert`; the flag (or the `TUNNEL_ORIGIN_CERT` variable) belongs to the `tunnel` command, not to `login`.

Create a named tunnel with its own credentials file, with explicit paths:
```fish
cloudflared tunnel --origincert "<data_dir>/cloudflared/home/.cloudflared/cert.pem" create --credentials-file "<data_dir>/cloudflared/nicu-dashboard.json" nicu-dashboard
```
**Always pass our own `--config`, and give tunnels by id.** `cloudflared tunnel ...` silently reads `~/.cloudflared/config.yml` when no `--config` is given. If another project's config is there, a command can end up using that project's tunnel (this happened: a DNS record was created pointing at the other tunnel). So from the DNS step on, every `cloudflared tunnel` command in this guide carries `--config "<data_dir>/cloudflared/config.yml"` and names the tunnel by its UUID, not its name. Write that config file (below) right after creating the tunnel, before the DNS step.

The command prints the tunnel UUID; you need it below. Keep the credentials file out of the repo: anyone holding it can run your tunnel. It must be in place before the tunnel agent starts.

DNS. The apex record, with the same dedicated certificate so it is created in the new domain's zone (not the zone of any other certificate):
```fish
cloudflared tunnel --config "<data_dir>/cloudflared/config.yml" --origincert "<data_dir>/cloudflared/home/.cloudflared/cert.pem" route dns <TUNNEL-UUID> dashboard.example.com
```
The record's content must read `nicu-dashboard` (the tunnel's name) on the DNS page. If it shows any other tunnel's name, delete that record and stop. Then check on the Cloudflare dashboard DNS page of the new domain that the record exists in the right zone (a success message from `route dns` alone proves nothing: look for the record) (a proxied CNAME to `<TUNNEL-UUID>.cfargotunnel.com`). The wildcard is a separate step, done in that dashboard: add a proxied CNAME record named `*` pointing to the same `<TUNNEL-UUID>.cfargotunnel.com` target. It is deliberate: `nicu check-deploy` requests a random subdomain, and it must resolve and be gated too. (Do not pass a wildcard to `route dns`.)

Finally confirm the other setup is unchanged. Run `cloudflared tunnel list` again (plain, as before): its tunnels must have the same names and ids. Your real `~/.cloudflared/` must have no new files. The new tunnel shows up with `cloudflared tunnel --origincert "<data_dir>/cloudflared/home/.cloudflared/cert.pem" list`.

Copy `docs/deploy/config.example.yml` to `<data_dir>/cloudflared/config.yml` and fill it in. Use the tunnel UUID, and an absolute `credentials-file` path (no `~`, no variables). Write hostnames exactly as you will type them in the browser: no trailing dot (`dashboard.example.com`, not `dashboard.example.com.`), in the ingress rule, in `httpHostHeader` and in `public_host`. A trailing dot is a different name, so the rule never matches and every request gets the 404 rule. The only ingress rule that serves the app is the apex hostname, mapped to `http://127.0.0.1:8000` with `originRequest.httpHostHeader` set to the public host, so the app sees the same `Host` it is configured with. The web agent is started on port 8000, so nothing else on this Mac may use it (another local project may). The final ingress rule is `service: http_status:404`, which answers every other hostname. The standard keys are `tunnel`, `credentials-file` and `ingress`, with `originRequest.httpHostHeader` and `http_status:404` as the forms to use (verify against Cloudflare docs). The wildcard DNS record and the wildcard Access hostname exist so that Access gates every name first and cloudflared answers 404 only behind it. If the Access policy were ever missing, `nicu check-deploy` fails, because a 404 is neither a login redirect nor a Cloudflare 403.

## 3. Access application
In the Zero Trust dashboard, add a self-hosted application. Menu names change, so search the Cloudflare docs for "self-hosted application" for the exact path (verify against Cloudflare docs).
1. Hostnames (the field may be called public hostnames or domains): list **both** `dashboard.example.com` (the apex) **and** `*.dashboard.example.com`. A wildcard does not cover the apex, so leaving the apex out leaves the real site ungated at Cloudflare's edge (the app's own check would still refuse it, but `nicu check-deploy` fails it, as it should). Check that the wildcard entry does gate subdomains.
2. Login method: One-time PIN (emailed code). Turn off other methods you do not use.
3. Session duration: 24 hours, set on the application. The app accepts an Access token for at most 31 days; a short Access session limits how long a copied token could be replayed.
4. Policy: action Allow, include the emails of the parents and family, for example `parent1@example.com`, `parent2@example.com`, `family1@example.com`. No Bypass or Everyone policies.

## 4. Team domain and audience tag
- Team domain: the `<team>.cloudflareaccess.com` name shown in the Zero Trust settings (verify against Cloudflare docs), here `team.example.cloudflareaccess.com`.
- Audience tag: on the application, in the Additional settings tab, labelled "AUD tag" (confirmed against Cloudflare's docs).

Put both in the local config file (not the repo), together with the public host. Add `public_host` to your **existing** `[web]` table (a second `[web]` header is a TOML error); add the `[web.access]` table beside it:
```toml
# inside your existing [web] table:
public_host = "dashboard.example.com"

[web.access]
team_domain = "team.example.cloudflareaccess.com"
audience = "paste-the-aud-tag-here"
```
Users and roles stay under `[web.users]` (lowercase emails). A user allowed by Access but missing there is refused by the app.

## 5. Start it (cloudflared installed, config.yml and credentials in place)
```fish
cd ~/dev/nicu-dashboard
.venv/bin/nicu service install --with-tunnel
.venv/bin/nicu service status
```
The tunnel agent needs `cloudflared` on PATH and `<data_dir>/cloudflared/config.yml`. Install is safe to repeat.

**Installing starts a paid run right away.** The pipeline and summary agents start once when they are loaded: the pipeline syncs the hospital data and sends new notes to the Anthropic API (within `ai.max_notes_per_run` and `ai.max_usd_per_run`), and after 07:30 a summary is generated too. To install without that, run `.venv/bin/nicu service install --with-tunnel --no-start`; the agents then first run at their next scheduled slot. A `--no-start` install also drops the catch-up run at login or wake, so after the first scheduled slot has run, re-run a plain `.venv/bin/nicu service install --with-tunnel` to switch it back on (that run costs nothing when the data is already fresh).

**The agents run only while you are logged in and the Mac is awake.** Nothing updates while it is asleep, shut down or at the login window, and the public address is down then too. Missed runs happen soon after wake or login. If you want overnight updates, keep the Mac awake when the display is off (System Settings, Energy: prevent automatic sleeping when the display is off, while on power). macOS must also allow the items to run: System Settings, General, Login Items, "Allow in the Background" must be on for the python and cloudflared items.

## 6. Check the gate
```fish
.venv/bin/nicu check-deploy
```
It requests `/`, `/healthz`, `/patient/x`, `/static/app.css` and `/nope` on the apex, `www` and a random subdomain, without following redirects. Each line is PASS or FAIL with a target kind and path; the host is never printed. A pass is a redirect to the Access team domain, or a Cloudflare 403 that does not carry the app's marker header. The app marks every response it serves, its own 403s included, so any response that reached the app fails (for example when the Access application leaves the apex out). Fix every FAIL before sharing the address.

## What to send back
Only the PASS/FAIL lines and the final "N of 15 passed" line. Do not paste the host, team domain, tunnel id or audience tag.
