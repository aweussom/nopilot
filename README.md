# nopilot

A small harness: one `bash` tool, a history the model can edit, and a meter. Three Python files: `nopilot.py` is the loop, the steps, the overlay and undo; `api_openai.py` and `api_copilot.py` are all it knows about talking to a model. Everything the harness knows is plain files under `.nopilot/` in the directory it is started in, one directory per session, so the model and you read and change the same state with `cat`, `rg` and `sed`.

Runs on Linux (WSL included). The atomic rename it relies on is a Linux promise.

## Run

Once: `./setup-harness.sh`. It makes a virtual environment in `~/.local/share/nopilot/harness` with the two packages the harness talks to models through, OpenAI's and GitHub's Copilot SDK, both pinned. `nopilot.py` starts itself again with that environment's Python, so it can be started with any `python3`. `./setup-python.sh` makes the separate toolbox the model gets on its PATH.

```bash
mkdir -p ~/.config/nopilot
cp ~/nopilot/nopilot.ini.example ~/.config/nopilot/nopilot.ini && chmod 600 ~/.config/nopilot/nopilot.ini
# edit it: one section per endpoint, keys go here and nowhere else

cd <project>
~/nopilot/nopilot.py                 # interactive
~/nopilot/nopilot.py -p < task.md    # one task, exits when the model stops
~/nopilot/nopilot-tmux.sh            # interactive, in tmux/byobu with one window per view
# add -c to any of them to continue the latest session instead of starting a new one
```

`NOPILOT_PROFILE=openai` picks another section for one run. Any key in the file can be overridden with `NOPILOT_<KEY>`, for example `NOPILOT_MODEL` or `NOPILOT_EFFORT`. Local Ollama needs no key, also for `:cloud` models. `api = responses` in a section makes the harness use OpenAI's `/responses` instead of `/chat/completions`; GPT-6 Luna needs it. `extra` holds a JSON object merged into every request, for what one provider wants and others do not know; `nopilot.ini.example` has a section for Claude through OpenRouter that uses it.

### GitHub Copilot models

`NOPILOT_PROFILE=copilot` runs on a Copilot model through GitHub's Copilot SDK, on the Copilot plan's AI credits. Once: install the Copilot CLI and run `copilot login`.

What is different with this api: Copilot gives a session that keeps the history itself, so `context.txt` does not decide what is sent, and the prompt leaves out its lines about it. Steps, `out/`, the meter, the overlay with `snap/` and undo, and `-c` (which resumes the same Copilot session) work as with the other apis. The meter's price is Copilot's own figure per call. The SDK prints tracebacks of its own on stderr when a session is ended with SIGTERM; the harness still exits 143 with the changes applied.

The model runs commands as you. By default they see the project through an overlayfs with its changes in the ramdisk: the real files are untouched while the model works and get the changes each time it stops and hands the word back to you, deletions included. What a turn replaced or deleted is kept in `undo/` in the session directory: `/undo` at the `nopilot>` prompt, or `nopilot.py --undo` from the shell, takes the latest turn back, and once more takes the one before. A file you have changed yourself since the turn is left as it is and named. What you change between two messages is what the model sees next. `overlay = keep` (or `NOPILOT_OVERLAY=keep`) leaves them untouched and prints where the changes are; `overlay = off` runs straight in the project. Every command's changed files (within its turn) are also copied to `snap/` in the session directory. This protects the project directory only: the model can still write anywhere else you can. A session ended with SIGKILL in the middle of a turn leaves that turn's changes in `/dev/shm/nopilot-<uid>/`, unapplied.

## State

Each start makes a new session directory, `.nopilot/sessions/<date>-<time>-<milliseconds>/` (local time, sorts in order), and points the symlink `.nopilot/latest` at it. `-c` continues the session `latest` points to. The paths below are inside a session directory, so the current one is `.nopilot/latest/steps/` and so on.

| Path | What |
|---|---|
| `steps/NNNN.json` | One step: a user message, or the model's message with its command output. Never changed. |
| `context.txt` | What the model is shown next. A number or range is steps, a `#` line is a note. The model edits it. |
| `snap/NNNN-N/` | The files the model had changed in the turn by the end of that command. |
| `undo/NNNN/` | For the turn that began at step NNNN: `manifest.json` (what was written), `files/` (what it replaced), `undone.txt` once taken back. |
| `before/` | Empty on disk. Inside a command it shows the project as it is on disk, which is as it was before the turn, read-only. |
| `out/` | Whole output of every command, one file per call. A process left running keeps writing there. |
| `meter.log` | One line per request: context size, cached tokens, session totals. |
| `transcript.log` | Commands and answers, for `tail -F`. |

## Python toolbox

`./setup-python.sh` makes a virtual environment in `~/.local/share/nopilot/python` with what `python-tools.txt` lists (pytest, ruff, mypy, ipython, profilers, a few common libraries) and the harness puts it on the model's PATH, so `python` and `pytest` exist. Run the script again after editing the list. A project's own `.venv` or `venv`, or the environment active when the harness starts, comes before the toolbox. The prompt names the list, and asks the model to note what it missed in `~/.local/share/nopilot/wishlist.txt`. `python_env = off` leaves the toolbox out.

## Commands for the model

`bin/` is put first on the model's PATH. The prompt does not mention these two at present: in more than 120 bench attempts GPT-6 Luna and Claude Haiku 5.5 never called them. They stay for trials with weaker models. `show FILE [FIRST-LAST]` prints each line as `NUMBER:HASH|text`, where the hash is the first three hex characters of the line's MD5. `put FILE NUMBER:HASH <<'EOF'` replaces that line or range with the heredoc (`-a` inserts after, `-d` deletes) and refuses when the hash no longer matches. Both work for a person too.

## Test without a model

`tests/fake_endpoint.py <port> <dir>` answers with a fixed script (a context edit, a timeout with a bad `context.txt` line, a process left running, a `show`/`put` edit, an answer cut at the output limit, a final answer) and saves each request body.

`TODO.md` has the plan, `TODONT.md` what was dropped and why, `CLAUDE.md` the rules for working on the code.
