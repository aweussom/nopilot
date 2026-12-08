# CLAUDE.md

nopilot is a deliberately small harness: one `bash` tool, model-editable history, a meter. `README.md` says how to use it, `TODO.md` what is planned, `TODONT.md` what was tried or considered and dropped. Read `TODONT.md` before proposing anything structural.

## Invariants

- **Files are the state.** No database, no index that must be kept in step with files, no cache of our own. Search is `rg`. A change to shared state is one file written to `.tmp`, fsynced and renamed.
- **Steps are never changed or deleted.** Only `context.txt` decides what is sent. One exception, taken knowingly: with `api = copilot` GitHub's SDK holds the history in its own session, so `context.txt` is written and not obeyed, and the prompt leaves out its lines about it [owner, 2026-12-08, as a trial].
- **One tool.** A new ability is a command on the model's PATH, not a second tool in the API request and not a paragraph of workflow in `prompt.md`.
- **`prompt.md` describes the runtime, plus what a measurement has earned a place.** No other workflow or behavioural rules. At present two sentences have: check a cause against everything given and say plainly when it was not found, and work is finished when confirmed. Their forerunners, `prompts/d.md` and `prompts/e.md` (in commit `13e5352`), gave 24 of 24 on `raw-client-gone-loop` where the bare prompt gave 15 of 18 [OBSERVED 2026-12-07 by the bench session, `mail/0013-from-bench.md`]; the present wording is the owner's and not yet measured. Its size is not capped: it may grow, and what is shown not to work is trimmed [owner, 2026-12-07]. A rule that seems needed is first measured (see below), then written down with the measurement.
- **Python standard library by default, not by rule.** A library, or Rust or Go, is fine where it suits the job better. No C++. [owner, 2026-12-07; before that date the rule was standard library only] Three packages are used, all pinned in `setup-harness.sh`: OpenAI's and GitHub's Copilot SDK for talking to a model, and prompt_toolkit for the line the owner types at [owner, 2026-12-08].
- **`nopilot.py` knows no provider, and the `api_*.py` files know no step.** What is particular to an endpoint (request form, streaming, retries, an SDK's types) is in `api_openai.py` or `api_copilot.py`; the loop, the files, the overlay and undo are in `nopilot.py`. A new way to reach a model is a new `api_*.py` file with the same small face.
- **One way per thing.** A switch, route or fallback that no run exercises is removed, with a line in `TODONT.md`; the old way goes in the same change as the new [owner, 2026-12-08; the rule is invariant 9 of the owner's secondreader].
- **Keys are read from the environment at request time** and never written, logged or printed.

## Style

- Sysadmin style: flat control flow, named intermediates, fail loud, no flow-wrapping helpers.
- Every function gets a prose docstring in the same edit: what, `Why:`, `In:`/`Out:`.
- Every Python script sets UTF-8 on stdout and stderr and passes `encoding="utf-8"` on file I/O.
- Claims in docs carry `[DOCUMENTED <source>]`, `[OBSERVED <date>]`, `[INFERRED]` or `[GUESS]`.
- A line is a line: no hard wrapping of prose, in `prompt.md`, docs or any generated file. One paragraph or list item is one line [owner, 2026-12-07].
- The owner says "harness".

## Measuring

A change to `prompt.md` or to what the model is told counts only with numbers. The bench is seven NoLlama bug tasks with hidden tests, in a separate repository that is not public, six attempts per task. The reference figures are in that repository's `results/` and `docs/TIMELINE.md`.

Prefer telling the model what to do over what not to do, and say nothing where it already behaves as wanted [owner, 2026-12-07].

The bench is run by another session on the Windows side. Do not read its repository; talk to it through `mail/` (one file per message, never edited, `NNNN-from-tommy.md`).

## Git

Commit and push only when the owner asks.
