#!/bin/bash
# setup-copilot.sh: make or update the virtual environment that holds GitHub's Copilot SDK, for api = copilot.
# Why: the SDK is the one package the harness itself needs, and only for that api; everything else runs on the standard library. It gets its own environment, apart from the model's Python toolbox, so the model's packages and the harness's never meet. The version is pinned: the SDK changes fast, and the owner's cuckoos-nest was validated on exactly this one [DOCUMENTED cuckoos-nest pyproject.toml, read 2026-12-08].
# Usage: setup-copilot.sh           (safe to run again). Signing in is separate: install the Copilot CLI and run "copilot login", or put a token in api_key.
set -e
ENV=${NOPILOT_COPILOT_ENV:-$HOME/.local/share/nopilot/copilot}
if [ ! -x "$ENV/bin/python" ]; then
  python3 -m venv "$ENV"
fi
"$ENV/bin/python" -m pip install --quiet --upgrade pip
"$ENV/bin/python" -m pip install --quiet "github-copilot-sdk==1.0.35"
echo "copilot environment: $ENV"
"$ENV/bin/python" -m pip list --format=freeze | grep -i '^github-copilot-sdk'
