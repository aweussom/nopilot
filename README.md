# nopilot

A small harness for letting a model work in a project: one `bash` tool with a full Python toolbox behind it, a history the model can edit, and a meter. Harnesses usually decide a great deal for the model: which tools, which workflow, when to compact. This one decides almost nothing and keeps everything it knows as plain files, so the model and you read and change the same state with `cat`, `rg` and `sed`.

Three Python files. `nopilot.py` is the loop, the steps, the overlay and undo. `api_openai.py` and `api_copilot.py` are all it knows about talking to a model. About 1,200 lines together.

Runs on Linux (WSL included). The atomic rename it relies on is a Linux promise, and the overlay needs unprivileged user namespaces.

## What it does

- **One tool.** The model gets `bash` and nothing else. A new ability is a command on its PATH.
- **A Python toolbox on that PATH.** `python`, `pytest`, `ruff`, `mypy`, `ipython`, profilers and common libraries are there from the first command, about 80 packages, so the model writes and runs a script where another harness would need a tool for the job. A project's own environment comes first.
- **Steps are never changed.** Every message and every command's output is a file, `steps/NNNN.json`. One file, `context.txt`, decides which steps the model is shown next, and the model may edit it.
- **A meter.** Every request is logged with context size, cached tokens, session totals and cost, and the model is shown the same line.
- **Undo per turn.** The model works on an overlay of the project. Its changes reach the real files when it hands the word back to you, and `/undo` takes the latest turn back.
- **The model's own thinking is sent back to it.** A model that thinks between commands is handed its earlier reasons, not only what it did.

## Set up

```bash
./setup-harness.sh    # the harness's own Python environment, in ~/.local/share/nopilot/harness
./setup-python.sh     # the toolbox the model gets on its PATH, in ~/.local/share/nopilot/python

mkdir -p ~/.config/nopilot
cp nopilot.ini.example ~/.config/nopilot/nopilot.ini && chmod 600 ~/.config/nopilot/nopilot.ini
# edit it: one section per endpoint, keys go here and nowhere else
```

`setup-harness.sh` installs three pinned packages: OpenAI's and GitHub's Copilot SDK for talking to a model, and prompt_toolkit for the line you type at. `nopilot.py` starts itself again with that environment's Python, so it can be started with any `python3`.

## Run

```bash
cd <project>
~/nopilot/nopilot.py                 # interactive
~/nopilot/nopilot.py -p < task.md    # one task, exits when the model stops
~/nopilot/nopilot-tmux.sh            # interactive, in tmux
~/nopilot/nopilot.py --undo          # take the latest turn back, from the shell
# add -c to the first three to continue the latest session instead of starting a new one
```

At the `nopilot>` prompt:

| Key | What |
|---|---|
| Enter | Sends the message. A paste of many lines is one message. |
| Alt-Enter | Starts a new line. |
| Arrow keys, Ctrl-R | Go through what you typed before, kept in `.nopilot/history`. |
| `/undo` | Takes the latest turn back; once more takes the one before. |
| Ctrl-C | At the prompt, drops what is typed; at an empty prompt, ends the session. While the model works, stops the turn, kills the running command and returns to the prompt; what the turn had changed is in the project, and `/undo` takes it back. |
| Ctrl-D | Ends the session. |

The model's thinking is shown dimmed while it comes, then its commands, then its answer as it is written. Command output is not shown; it is in `transcript.log` and `out/`. The line under the prompt shows the model and the newest meter line.

`nopilot-tmux.sh` gives the same chat with the thinking in its own pane of three lines above it and the newest meter line in tmux's status line, also while the model works. Further windows show `context.txt`, the meter and the log of commands and output. The mouse wheel scrolls back through the chat (hold Shift to select text with the mouse), and the tmux session ends when the harness does.

## Endpoints

One section of `nopilot.ini` per endpoint. `profile` under `[default]` chooses one, `NOPILOT_PROFILE=<name>` chooses another for one run, and any key can be overridden with `NOPILOT_<KEY>`, for example `NOPILOT_MODEL` or `NOPILOT_EFFORT`.

| Key | What |
|---|---|
| `base_url`, `model`, `api_key` | The endpoint. Local Ollama needs no key. |
| `api` | `chat` (default) for `/chat/completions`, `responses` for OpenAI's `/responses`, `copilot` for GitHub's Copilot SDK. |
| `effort` | Reasoning effort, passed on as the endpoint names it. |
| `extra` | A JSON object merged into every request, for what one provider wants and others do not know. Provider quirks live here and not in the code. `"seed": "fresh"` is sent as a new random number with every request. |
| `price` | `input,cached,output` in USD per million tokens, for the meter. Left out where the provider reports the cost itself. |
| `silence` | Seconds without anything arriving before a request is given up and sent again. 180 unless given. |
| `stall` | With `api = chat`: seconds in which pieces arrive but none holds thinking, text or a call, before the request is given up and sent again. 600 unless given. For a server that keeps the connection open with empty pieces, also when it has hung. |
| `max_steps` | Model steps before the session is stopped. 200 unless given. |
| `overlay` | `apply` (default) or `off`, which runs straight in the project with no undo. |
| `python_env` | Where the model's Python toolbox is; `off` leaves it out. |
| `prompt` | A system prompt to use instead of `prompt.md`, for comparing wordings. |

`nopilot.ini.example` has working sections for local Ollama, ollama.com, OpenAI, Claude through OpenRouter, and Copilot.

### GitHub Copilot models

`NOPILOT_PROFILE=copilot` runs on a Copilot model, paid from the Copilot plan's AI credits. Once: install the Copilot CLI and run `copilot login`.

Copilot gives a session that keeps the history itself, so with this api `context.txt` does not decide what is sent, and the prompt leaves out its lines about it. Steps, `out/`, the meter, the overlay with undo, and `-c` (which resumes the same Copilot session) work as with the other apis. The meter's price is Copilot's own figure per call. The answer's text comes whole, not as it is written.

## The overlay and undo

The model runs commands as you. They see the project through an overlayfs whose changes are held in the ramdisk, so the real files are untouched while the model works. Each time it stops and hands the word back, the changes are written into the project, deletions included, and what they replaced is kept in `undo/`.

- `/undo` or `nopilot.py --undo` takes the latest turn back. A file you have changed yourself since the turn is left as it is and named.
- What you change between two messages is what the model sees next.
- Inside a command, `before/` in the session directory shows the project as it was when you sent your latest message, read-only, so the model can `diff` against it.

What this does not protect:

- **Everything outside the project.** The model can write anywhere you can. In one session a model that was asked a question downloaded a compiler toolchain into the home directory and `/tmp` [OBSERVED 2026-12-08].
- **Processes that detach themselves.** The harness kills what its commands started when it exits; a process that left with `setsid` survives.
- **A session ended with SIGKILL** in the middle of a turn leaves that turn's changes in `/dev/shm/nopilot-<uid>/`, unapplied.

Run it on a machine, or as a user, where that is acceptable.

## State

Each start makes a new session directory, `.nopilot/sessions/<date>-<time>-<milliseconds>/`, and points the symlink `.nopilot/latest` at it. `-c` continues the session `latest` points to. The paths below are inside a session directory.

| Path | What |
|---|---|
| `steps/NNNN.json` | One step: a user message, or the model's message with its command output. Never changed. |
| `context.txt` | What the model is shown next. A number or range is steps, a `#` line is a note. The model edits it. |
| `meter.log` | One line per request: context size, cached tokens, session totals, cost. |
| `transcript.log` | Thinking, commands, output and answers, for `tail -F`. |
| `thinking.log` | The model's thinking alone, as it came. |
| `out/` | Whole output of every command, one file per call. A process left running keeps writing there. |
| `snap/NNNN-N/` | The files the model had changed in the turn by the end of that command. |
| `undo/NNNN/` | For the turn that began at step NNNN: `manifest.json` (what was written), `files/` (what it replaced), `undone.txt` once taken back. |
| `before/` | Empty on disk. Inside a command it shows the project as it was before the turn. |

## Python toolbox

`./setup-python.sh` makes a virtual environment with what `python-tools.txt` lists (pytest, ruff, mypy, ipython, profilers, a few common libraries), and the harness puts it on the model's PATH. A project's own `.venv` or `venv`, or the environment active when the harness starts, comes before it. The prompt names the list and asks the model to note what it missed in `~/.local/share/nopilot/wishlist.txt`. Run the script again after editing the list.

## What has been measured

Changes to what the model is told count only with numbers. The bench is [nobench](https://github.com/aweussom/nobench): bug-fixing tasks with hidden tests, run by a separate session. "The seven tasks" below are its first seven, made from four bugs in NoLlama. Every recorded row is there.

- Five cloud models passed 7 of 7, one attempt per task: GPT-6 Luna, Claude Haiku 5.5, Claude Opus 5.5, GLM 5.3 Flash and DeepSeek V4.1 Flash; GPT-6.2 Sol passed 6 of 7 [OBSERVED 2026-12-08 by the bench session, on commits `4a71b5d` to `38f2a06`].
- DeepSeek V4.1 Flash (Ollama tag `1214-cloud`) in two harnesses, five attempts per task: 35 of 35 here and 35 of 35 in Claude Code, where one attempt was first failed by a faulty test. Same time; 573 steps and 22.1M input tokens here, 667 and 38.1M there [OBSERVED 2026-12-15 by the bench session].
- The same two on five newer tasks from another project: 20 of 20 in both on the four with one bug each. On the fifth, which says that there are four bugs but not where, 0 of 5 in both; 5 of 20 bugs fixed here, 4 of 20 in Claude Code [OBSERVED 2026-12-15 by the bench session, graded per bug 2026-12-16]. So neither set tells the two harnesses apart.
- Two local models on an Intel Arc Pro B60 through [NoLlama](https://github.com/aweussom/NoLlama): Qwen3-Coder 30B passed 1 of 7, and Muse Glimmer 30B, which thinks, 3 of 7 with five of its seven attempts stopped by a time limit set for cloud speeds [OBSERVED 2026-12-08 and 2026-12-09 by the bench session]. With an hour per attempt instead of 15 minutes Muse Glimmer still passed 3 of 7, and with sampling 3 to 5 from round to round; on an RTX 5090 through Ollama it passed 6 of 7, one round [OBSERVED 2026-12-10 to 2026-12-13 by the bench session].
- In more than 200 attempts no model edited `context.txt` to trim its own history. The seven tasks are short; whether a model prunes on a long task is not known.
- Sending the model's thinking back mattered more than anything else tried. GLM 5.3 Flash on the seven tasks: 5 of 7 passed in 539 steps and 30.0M input tokens without it, 7 of 7 in 185 steps and 4.6M with it [OBSERVED 2026-12-08 by the bench session, one attempt per task].
- The same change against a sentence in the prompt: DeepSeek V4.1 Flash answered 0 of 6 questions without it and 4 of 6 with it, and a sentence added to the prompt changed nothing in either case [OBSERVED 2026-12-08 by the bench session, one attempt per cell].

`TODO.md` has the dated history with figures, `TODONT.md` what was tried or considered and dropped, and why.

## Test without a model

`tests/test_undo.py` runs the harness against a scripted endpoint of its own: turns, undo, your edits between turns, empty answers, the stream and its silence and stall limits, the thinking sent back. A few seconds, no model.

## Licence

MIT, see `LICENSE`.

## Working on the code

`CLAUDE.md` has the rules: files are the state, one tool, one way per thing, and no behavioural rule in `prompt.md` without a measurement.
