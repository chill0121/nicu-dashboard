# nicu-dashboard

A personal dashboard for twins in the NICU. It pulls each patient's records from the Sutter Health Epic FHIR API (SMART standalone launch, public client, PKCE) into a local SQLite database and presents them for review.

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

## Sandbox vs real configs

Use the Epic sandbox (`https://fhir.epic.com/interconnect-fhir-oauth/api/FHIR/R4/`) with a separate config so test data never mixes with real data:

```sh
cp config.example.toml config.sandbox.toml   # git-ignored
NICU_CONFIG=config.sandbox.toml .venv/bin/nicu ...
```

In `config.sandbox.toml` set the sandbox `base_url`, its own `data_dir`, and `keychain_service = "nicu-dashboard-sandbox"`.
