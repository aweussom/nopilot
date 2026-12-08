#!/bin/bash
# setup-python.sh: make or update the Python toolbox that nopilot.py puts on the model's PATH.
# Why: models call "python" and "pytest" as if they were there. On a bare Ubuntu neither is, and every session loses steps finding that out. The toolbox is one virtual environment outside any project, so it is shared by all sessions and survives them.
# Usage: setup-python.sh            (safe to run again; it installs what python-tools.txt lists)
set -e
HERE=$(dirname "$(readlink -f "$0")")
ENV=${NOPILOT_PYTHON_ENV:-$HOME/.local/share/nopilot/python}
if [ ! -x "$ENV/bin/python" ]; then
  python3 -m venv "$ENV"
fi
"$ENV/bin/python" -m pip install --quiet --upgrade pip
"$ENV/bin/python" -m pip install --quiet --upgrade -r "$HERE/python-tools.txt"
echo "toolbox: $ENV"
"$ENV/bin/python" --version
"$ENV/bin/python" -m pip list --format=freeze | wc -l | sed 's/$/ packages/'
