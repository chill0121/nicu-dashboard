# nicu-dashboard

A personal dashboard for twins in the NICU. It pulls each patient's records from the Sutter Health Epic FHIR API (SMART standalone launch, PKCE, confidential client via private_key_jwt) into a local SQLite database and presents them for review.

## Setup

Run everything from the repo root.

```sh
~/dev/.venv/bin/python -m venv .venv
.venv/bin/pip install -e '.[dev]'
mkdir -p ~/Library/Application\ Support/nicu-dashboard
cp config.example.toml ~/Library/Application\ Support/nicu-dashboard/config.toml
scripts/install-hooks.sh
```

Edit the copied config: set `client_id` and the patients' details. Config path resolution: `--config` argument, then env `NICU_CONFIG`, then `~/Library/Application Support/nicu-dashboard/config.toml`.

## Safety rules

- Public repo: no family names, emails, addresses, birth dates or domain in any committed file. Use placeholders such as "Twin A".
- Secrets (OAuth tokens) live only in the macOS Keychain. They are never printed, logged or written to disk.
- Logs and stored error fields hold counts, ids, resource types, HTTP status codes and exception class names only, never content or values.
- Patient `key`s appear in probe output, which gets shared. Keys must not be names; use `twin_a` / `twin_b`.
- All `config*.toml` files except `config.example.toml` are git-ignored.
- The database lives at `<data_dir>/nicu.db`, outside the repo.
- Every sync pulls everything for each patient (no date filters), which for newborns is everything since birth.

## Confidential client setup

Epic only issues refresh tokens to confidential clients. The app proves its identity by signing a JWT (`private_key_jwt`, RS384) with a private key kept in the macOS Keychain; Epic checks it against a public JWKS hosted on GitHub Pages.

1. `.venv/bin/nicu keygen` creates the key in the Keychain and writes the public JWKS to `docs/jwks.json` (use `--export` to rewrite it from the stored key, `--force` to replace the key).
2. Commit `docs/jwks.json` (public members only; the private key never leaves the Keychain).
3. Enable GitHub Pages for the repo from the `/docs` folder.
4. Paste `https://<user>.github.io/nicu-dashboard/jwks.json` into both JWK Set URL fields (non-production and production) of the Epic app and save.
5. Set `client_auth = "private_key_jwt"` under `[fhir]` in your config, then run `nicu auth <patient_key>` again.

`nicu wipe` keeps the signing key, since it is not patient data.

## Production login over https

Epic production requires an https redirect URI (`https://localhost:8765/callback`). The local callback server then serves TLS with a certificate from [mkcert](https://github.com/FiloSottile/mkcert), a local CA your Mac's browsers trust.

```sh
mkcert -install   # once
mkcert -cert-file "<data_dir>/tls/localhost.pem" -key-file "<data_dir>/tls/localhost-key.pem" localhost 127.0.0.1 ::1
```

Then set `redirect_uri = "https://localhost:8765/callback"`, `tls_cert` and `tls_key` (paths to the two files, `~` allowed) under `[fhir]` in the real config. The key file stays outside the repo; never commit it.

## Running it as a service
`.venv/bin/nicu service install|status|logs|uninstall` manages the launchd agents (web, scheduled pipeline, daily summary and optionally the tunnel). Setup steps are in `docs/deploy/cloudflare.md` and `docs/review/parent-review-2.md`. The agents run only while you are logged in and the Mac is awake.

## Photos
Put photos in `photos/` in this folder (git ignores it). They show up the next time a page is opened.
JPEG, PNG, WebP and iPhone HEIC files work; videos are skipped. A photo without a date is left out:
start its file name with one, like `2026-12-14 bath.jpg`.

## Sandbox vs real configs

Use the Epic sandbox (`https://fhir.epic.com/interconnect-fhir-oauth/api/FHIR/R4/`) with a separate config so test data never mixes with real data:

```sh
cp config.example.toml config.sandbox.toml   # git-ignored
NICU_CONFIG=config.sandbox.toml .venv/bin/nicu ...
```

In `config.sandbox.toml` set the sandbox `base_url`, its own `data_dir`, and `keychain_service = "nicu-dashboard-sandbox"`.
