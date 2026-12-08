# TODONT

Things tried or considered and dropped, with the reason. Read before proposing anything structural.

## SQLite as the history store, with FTS5 for search

**Verdict:** dropped at the design stage, 2026-12-07. Not built.

**Why not:** the first design had a `step` table, an FTS5 index and a `mem` command for the model. Every part had a file equivalent that needed no code: steps as files, `rg` for search, one `context.txt` for what is sent. The one thing SQLite offers beyond files, a transaction over several records, is not needed: dropping forty steps is one atomic rename of one file. Markdown notes indexed into the database would have been a hand-made cache with its own invalidation.

**Would change the verdict:** sessions with so many steps that `rg` over `steps/` is slow, measured.

## A vector database from the start

**Verdict:** not built, 2026-12-07. Deferred behind a measurement.

**Why not:** in a coding session the model searches for function names and error messages, which are exact words [INFERRED, not measured]. `TODO.md` has the form it would take if `rg` is shown to miss things: a `recall` command and vectors as files beside steps that never change.

## A `mem` command for the model

**Verdict:** dropped at the design stage, 2026-12-07.

**Why not:** list, drop, restore, search and pin are `cat`, `sed` and `rg` on `context.txt` and `steps/`. A command of our own is one more thing to explain in the prompt and to keep working.

## A web chat interface

**Verdict:** not built, 2026-12-07.

**Why not:** the owner wants tmux/byobu. The state is files, so each view is `tail -F` or `watch cat` in its own window (`nopilot-tmux.sh`) with no interface code.

## A directory with one file per line, as the way to edit

**Verdict:** not built, 2026-12-07. `bin/show` and `bin/put` were built instead.

**Why not:** the tests and the compiler read the real file, so a directory of lines is a second copy to keep in step, or a FUSE mount with a process to keep alive. The part of the idea that carries the gain, naming a line instead of repeating its text, works on the real file. A bare number goes stale after the first insert, so each line also gets a three-character MD5.

**Would change the verdict:** `put` measured as no better than `sed` and heredocs, with stale anchors as the cause.

## Streaming

**Verdict:** dropped from the plan 2026-12-07, built 2026-12-08 as a setting, and the only way since the clean-up the same day (see "Switches nothing exercised"). This entry stays for what was wrong in it.

**Why not, as written on 2026-12-07:** the tmux windows already show commands and output as they happen. Aider lost its cost figures when streaming [DOCUMENTED aider.chat caching page, via a summary], and the meter is the point of this harness.

**What changed the verdict:** the owner wants to use the harness interactively, and a request that is not streamed is waited for up to 900 s with nothing to show whether the model is at work; in bench round nl7 one attempt waited 628 s for an Ollama that was not running [OBSERVED 2026-12-08 by the bench session]. The cost figures are not lost: Ollama and OpenRouter both send the usage in the last piece when asked with `stream_options` [OBSERVED 2026-12-08]. The reason given on 2026-12-07 was taken from a summary of another harness and not checked here.

## PowerShell 7 as the one tool

**Verdict:** built, tried, removed, 2026-12-07. The code is in commit `db702e8` (`shell = pwsh`, `prompts/pwsh.md`).

**Why not:** GPT-6 Luna passed the scratch task 3 of 3 in both shells, but with PowerShell it used 101,000 to 144,000 input tokens against 23,000 to 30,000 with bash, and three times the time [OBSERVED 2026-12-07]. It printed the whole file where the bash runs read ranges, and when a .NET string edit threw it finished the job in Python. The model writes what the tool is named, and goes back to what it knows at the first failure.

**Would change the verdict:** a task made of structured system data rather than source code, or a model shown to be as fluent in PowerShell as in bash.

## Telling the model about `show`/`put` and `notes/`

**Verdict:** taken out of `prompt.md`, 2026-12-07; `bin/show` and `bin/put` themselves removed 2026-12-08, never called in more than 150 attempts. They are in commit `13e5352`.

**Why not:** no call to `put`, and no file in `notes/`, in more than 120 bench attempts with GPT-6 Luna and Claude Haiku 5.5 [OBSERVED 2026-12-07 by the bench session]. Their own Python edit scripts landed every time. GLM 5.4 used `put` once in a scratch run, correctly.

**Would change the verdict:** a weaker model whose own edits fail and whose `put` edits land.

## Switches nothing exercised

**Verdict:** removed 2026-12-08 in one clean-up, after round nl8 held on `4a71b5d` (Luna 7 of 7, Haiku 7 of 7, no retries, no silent streams) [OBSERVED 2026-12-08 by the bench session]. All of it is in commit `4a71b5d`.

**What went:** `stream = off` and the 900 s wait for a whole answer (every answer is streamed; the one setting left is `silence`, the seconds before a request is given up); `overlay = keep` (undo per turn does its job; `off` stays for machines without user namespaces); reading thinking from `reasoning_content` (no endpoint tried sends it); `bin/show` and `bin/put`; `prompts/d.md` and `prompts/e.md` (their sentences are in `prompt.md`); `tests/fake_endpoint.py` (could not answer a streamed request; `tests/test_undo.py` has its own scripted endpoint).

**Why not:** a switch or fallback that no run exercises is not known to work, and reads as if it were. The bench session pointed at the backward compatibility; the owner's secondreader has the rule as its invariant 9.

**Would change the verdict:** an endpoint that cannot stream, or one that sends its thinking under another name. Then that one thing comes back with the run that showed the need.

## Sending back only the fields every endpoint accepts (`pass_back`)

**Verdict:** removed 2026-12-08. The model's message is sent back as it was stored.

**Why not:** the cautious default left the thinking out, so models that think between tool calls were not shown their own reasons, and nothing failed loudly to say so: Ollama accepts a request without it. The setting that would have fixed it was only set for one profile. Found by reading how pi, OpenCode and qwen-code treat DeepSeek, after DeepSeek V4.1 Flash answered none of six questions.

**Would change the verdict:** an endpoint that refuses a field it sent itself. Then that field is named in `extra`-style configuration for that endpoint, not filtered for all.

## Asking the model whether its answer is final (`confirm`)

**Verdict:** built 2026-12-08, removed the same day. The code is in commit `665e7bf`.

**Why not:** it was made for GLM 5.3 Flash stopping in the middle of the work. In round nl9 the question was asked in 5 of 7 attempts and the result was 5 of 7 with it and without it. The cause was elsewhere: the model was not handed its own earlier thinking. With that fixed it passed 7 of 7 without `confirm` [OBSERVED 2026-12-08 by the bench session, `mail/0039-from-bench.md`]. A remedy built before the cause was known.

**Would change the verdict:** a model that, with its thinking sent back, still ends turns in the middle of the work.
