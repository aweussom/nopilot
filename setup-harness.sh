#!/bin/bash
# setup-harness.sh: make or update the virtual environment the harness itself runs in.
# Why: nopilot.py uses three packages: prompt_toolkit for the line the owner types at, and two to talk to the model, OpenAI's (for every OpenAI-compatible endpoint: OpenAI, OpenRouter, Ollama) and GitHub's Copilot SDK (for api = copilot). They live in one environment outside any project, apart from the model's Python toolbox, so the model's packages and the harness's never meet. nopilot.py starts itself again with this environment's Python. Both versions are pinned: both packages change fast, and these are the ones the harness was tried on [OBSERVED 2026-12-08].
# Usage: setup-harness.sh           (safe to run again). Signing in to Copilot is separate: install the Copilot CLI and run "copilot login", or put a token in api_key.
set -e
ENV=${NOPILOT_HARNESS_ENV:-$HOME/.local/share/nopilot/harness}
if [ ! -x "$ENV/bin/python" ]; then
  python3 -m venv "$ENV"
fi
"$ENV/bin/python" -m pip install --quiet --upgrade pip
"$ENV/bin/python" -m pip install --quiet "openai==3.66.0" "github-copilot-sdk==1.0.35" "prompt_toolkit==3.0.53"
echo "harness environment: $ENV"
"$ENV/bin/python" -m pip list --format=freeze | grep -i '^openai==\|^github-copilot-sdk==\|^prompt_toolkit=='
