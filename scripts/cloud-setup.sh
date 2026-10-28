#!/usr/bin/env bash
# Setup script for a Claude Code cloud environment (Linux) working on this repository.
#
# Paste it into the environment's "Setup script" field, or run `bash scripts/cloud-setup.sh`
# from the repository root. It needs network access to: astral.sh, github.com,
# objects.githubusercontent.com, raw.githubusercontent.com, pypi.org and
# files.pythonhosted.org (set the environment's network access to "Trusted" or allow-list
# these). Without PyPI nothing can be tested in the container and hosted CI becomes the only
# gate (see docs/slices/CLOUD-SESSION-ENV.md).
#
# It installs nothing personal: no tokens, no accounts, no .env. There is no GPU or Ollama in
# the cloud, so `-m local_model` tests stay deselected and run on Rodrigo's laptop.
set -euo pipefail

cd "${CLAUDE_PROJECT_DIR:-$(git rev-parse --show-toplevel)}"

if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi
export PATH="$HOME/.local/bin:$PATH"

uv --version
uv python install 3.12
uv sync --locked
uv run pre-commit install --install-hooks
uv run pre-commit install --hook-type commit-msg

# Every branch the cloud orchestrator needs (the handoff names them).
git fetch origin --prune
git fetch origin \
  "refs/heads/integration/runnable-assistant:refs/remotes/origin/integration/runnable-assistant" \
  || true

# Sanity: the interpreter, the SQLite engine the tests need, and the package import.
uv run python - <<'PY'
import sqlite3
import sys

con = sqlite3.connect(":memory:")
con.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
print("python", sys.version.split()[0], "sqlite", sqlite3.sqlite_version, "fts5 ok")
import pa  # noqa: F401  - the project installs as a package

print("pa import ok")
PY

echo "cloud setup complete"
