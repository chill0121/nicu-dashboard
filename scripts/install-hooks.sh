#!/bin/sh
# Install the pre-commit privacy guard. Run from the repo root.
if [ ! -d .git ]; then
  echo "install-hooks: no .git directory here; run from the repo root after git init" >&2
  exit 1
fi
mkdir -p .git/hooks
cat > .git/hooks/pre-commit <<'HOOK'
#!/bin/sh
exec .venv/bin/python scripts/privacy_check.py
HOOK
chmod +x .git/hooks/pre-commit
echo "Installed .git/hooks/pre-commit"
