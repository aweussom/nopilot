#!/usr/bin/env python3
"""nopilot: a small harness. One bash tool, a history the model can edit, and a meter.

Why: harnesses decide a great deal for the model (workflow, tools, compaction). This one decides almost nothing,
and keeps everything it knows as plain files, so the model and the owner can read and change the same state with
cat, rg and sed.

State: every session has its own directory, .nopilot/sessions/<date>-<time>-<milliseconds>/, under the directory
the harness is started in, and .nopilot/latest is a symlink to the newest. The name sorts by time and needs no
counter. In a session directory:
  steps/0001.json   one step: a user message, or the model's message with the answers to its tool calls.
                    Written once, never changed.
  context.txt       what is sent to the model, in order. A number is a step. A line starting with # is sent as
                    it stands. The model edits this file to drop, summarise or bring back steps.
  out/              the whole output of every command, one file per call.
  meter.log         one line per request: tokens, cost, time.
  transcript.log    commands and answers, for a person to follow with tail -F.

Configuration: ~/.config/nopilot/nopilot.ini, one section per endpoint (nopilot.ini.example shows the form).
The section is chosen with NOPILOT_PROFILE, or with "profile" in the [default] section. Keys in a section:
  base_url    OpenAI-compatible endpoint, for example http://127.0.0.1:11434/v1
  model       model id, required
  api_key     optional; local Ollama needs none. The file is outside the repository and is never copied or logged.
  effort      optional reasoning_effort value
  price       optional "input,cached,output" or "input,cached,output,cache-write" in USD per million tokens, for
              the meter. Not used when the provider reports the cost itself.
  max_steps   stop after this many model steps, default 200
  prompt      optional path to a system prompt used instead of prompt.md, so a bench can compare wordings
  api         optional: "chat" (default) for /chat/completions, "responses" for OpenAI's /responses. OpenAI refuses
              function tools on /chat/completions for some models when reasoning is on, and names /responses.
              "copilot" goes through GitHub's Copilot SDK (setup-copilot.sh installs it; sign in with "copilot login", or put a token in api_key; base_url is not used). The SDK gives a session that keeps the history itself, so with this api context.txt does not decide what is sent: steps are still written, the meter still runs, and the prompt leaves out its lines about context.txt.
  overlay     "apply" (default), "keep" or "off". Unless off, commands see the project through an overlayfs whose
              upper layer is in the ramdisk (/dev/shm), so the real files are untouched while the session runs.
              After every command the upper layer (only the changed files) is copied to snap/ in the session
              directory, and before/ there shows the project as it is on disk, read-only. With "apply" the changes are written into the project every time the model stops and hands the word back, and what they replaced is kept in undo/, so the owner can take the latest turn back; every turn starts with an empty upper layer, so what the owner changed by hand in between is what the model sees. "keep" never writes: one upper layer for the whole session, left in the ramdisk, and the harness says where. Needs unprivileged user namespaces; inside, the user shows as root.
  python_env  the Python toolbox put on the model's PATH: a virtual environment with pytest, ruff, mypy, ipython and
              the like, made by setup-python.sh. Default ~/.local/share/nopilot/python; "off" leaves it out.
              A project's own environment (.venv or venv in the project, or the one active when the harness
              starts) comes before it, so "python" is the project's interpreter where there is one.
              The prompt names python-tools.txt, so the model knows what it has, and wishlist.txt beside the
              toolbox, where it is asked to note what it missed. The owner reads that file.
  extra       optional: a JSON object merged into every request body, for what one provider wants and others do
              not know, for example {"cache_control": {"type": "ephemeral"}} for Claude models on OpenRouter.
              Provider quirks live here, in the owner's file, and not in the code.
  confirm     optional: "on" asks the model once per turn, the first time it answers without calling the tool, to give its final answer again or to go on. For models that stop in the middle of the work: a local model's reasoning was split by the server so that the rest of it arrived as the answer, and the harness took it for the final one [OBSERVED 2026-12-08 by the bench session, GLM 5.3 Flash through Ollama]. Costs one request per turn. Off by default until it is measured. Not used with api = copilot, where the SDK decides when a turn is over.
  stream      optional, for api = chat: "on", or a number of seconds. The answer is then read as it is written. The model's thinking is shown while it comes (on a terminal, and in transcript.log for tail -F), and a request is given up and tried again when nothing at all has arrived for that many seconds (180 with "on"), where a request that is not streamed is waited for up to 900 s whether or not anything is happening. The step stored and the meter are the same as without it.
  pass_back   optional comma-separated extra fields of the model's message to send back to it, for example
              reasoning_content. Steps always store the whole message; this only decides what is sent.
An environment variable NOPILOT_<KEY IN CAPITALS> overrides the file, so a benchmark runner can set the model.

Usage:
  nopilot.py                 interactive, asks for a message each time the model stops
  nopilot.py -p < task.md    one task from stdin, exits when the model stops calling the tool
  -c                       with either: continue the latest session here instead of starting a new one
  --undo                   take back the changes of the latest turn of the latest session here, and exit
At the nopilot> prompt, /undo does the same. Run again, it takes back the turn before that.
"""
import configparser
import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
import glob
import shutil
import stat
import tempfile
import hashlib

for s in (sys.stdout, sys.stderr):
    s.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(os.getcwd(), ".nopilot")
LATEST = os.path.join(ROOT, "latest")
STATE = STEPS = CONTEXT = METER = TRANSCRIPT = OUT = ""
BIN = os.path.join(HERE, "bin")
MAX_SENT_CHARS = 30000
SENT_FIELDS = ("role", "content", "tool_calls", "tool_call_id")
CONFIG = {}
LEFT_RUNNING = []
LAYER = ""
TURN = ""
TURN_STEP = 0
TOOL_PATH = []
TOOL_ENV = {}
COPILOT = {}
WISHLIST = os.path.expanduser("~/.local/share/nopilot/wishlist.txt")

BASH_TOOL = {
    "type": "function",
    "function": {
        "name": "bash",
        "description": "Run a command with bash in the working directory. Returns stdout and stderr together, "
                       "and the exit code.",
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "The command."},
                "timeout_s": {"type": "integer", "description": "Seconds before the command is killed. You choose."},
            },
            "required": ["command", "timeout_s"],
        },
    },
}


def load_config():
    """Read the endpoint settings from nopilot.ini and the environment.

    Why: keys belong in one file in the owner's home directory, not in shell history or in the repository.
    The environment wins over the file so a runner can change model or effort per round without editing it.
    In: nothing. Out: dict with base_url, model, api_key, effort, price, max_steps, prompt, pass_back, api, overlay, extra, python_env
    (strings, "" when unset).
    """
    path = os.path.expanduser("~/.config/nopilot/nopilot.ini")
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(path, encoding="utf-8")
    profile = os.environ.get("NOPILOT_PROFILE") or parser.get("default", "profile", fallback="")
    if profile and not parser.has_section(profile):
        sys.exit("nopilot: no section [%s] in %s" % (profile, path))
    config = {}
    for key in ("base_url", "model", "api_key", "effort", "price", "max_steps", "prompt", "pass_back", "api", "overlay", "extra", "python_env", "confirm", "stream"):
        from_file = parser.get(profile, key, fallback="") if profile else ""
        config[key] = os.environ.get("NOPILOT_" + key.upper(), from_file).strip()
    if not config["model"]:
        sys.exit("nopilot: no model. Set it in %s or in NOPILOT_MODEL." % path)
    if config["api"] not in ("", "chat", "responses", "copilot"):
        sys.exit("nopilot: api must be chat, responses or copilot, not %r" % config["api"])
    if config["confirm"] not in ("", "on", "off"):
        sys.exit("nopilot: confirm must be on or off, not %r" % config["confirm"])
    config["confirm"] = "" if config["confirm"] == "off" else config["confirm"]
    if config["stream"] not in ("", "on", "off") and not config["stream"].isdigit():
        sys.exit("nopilot: stream must be on, off or a number of seconds, not %r" % config["stream"])
    config["stream"] = {"off": "", "on": "180"}.get(config["stream"], config["stream"])
    if config["overlay"] not in ("", "apply", "keep", "off"):
        sys.exit("nopilot: overlay must be apply, keep or off, not %r" % config["overlay"])
    config["overlay"] = {"": "apply", "off": ""}.get(config["overlay"], config["overlay"])
    if config["extra"]:
        try:
            extra = json.loads(config["extra"])
        except ValueError as error:
            sys.exit("nopilot: extra is not JSON (%s)" % error)
        if not isinstance(extra, dict):
            sys.exit("nopilot: extra must be a JSON object")
    if not config["base_url"] and config["api"] != "copilot":
        sys.exit("nopilot: no base_url. Set it in %s or in NOPILOT_BASE_URL." % path)
    return config


def open_session(continue_latest):
    """Choose this run's session directory and point the paths at it.

    Why: one directory per session keeps two sessions in the same project apart and leaves old ones readable.
    The name is local date and time with milliseconds, so ls shows them in order; mkdir fails if the name is
    taken, and then the next millisecond is tried. .nopilot/latest is swapped with a rename, so a reader following
    it sees the old session or the new one.
    In: True to continue the session .nopilot/latest points to. Out: nothing; STATE and the paths under it are set.
    """
    global STATE, STEPS, CONTEXT, METER, TRANSCRIPT, OUT
    sessions = os.path.join(ROOT, "sessions")
    if continue_latest:
        if not os.path.isdir(LATEST):
            sys.exit("nopilot: -c given, but there is no session to continue in %s" % ROOT)
        STATE = os.path.realpath(LATEST)
    else:
        os.makedirs(sessions, exist_ok=True)
        while True:
            now = time.time()
            name = time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + "-%03d" % (now % 1 * 1000)
            try:
                os.mkdir(os.path.join(sessions, name))
                break
            except FileExistsError:
                time.sleep(0.001)
        STATE = os.path.join(sessions, name)
        os.symlink(os.path.join("sessions", name), LATEST + ".tmp")
        os.replace(LATEST + ".tmp", LATEST)
    STEPS = os.path.join(STATE, "steps")
    CONTEXT = os.path.join(STATE, "context.txt")
    METER = os.path.join(STATE, "meter.log")
    TRANSCRIPT = os.path.join(STATE, "transcript.log")
    OUT = os.path.join(STATE, "out")
    for folder in (STEPS, OUT):
        os.makedirs(folder, exist_ok=True)


def open_layer():
    """Make this session's directory in the ramdisk, where the overlay's upper layers live.

    Why: upper and work must be on one filesystem; the ramdisk makes every write of the model a memory write and leaves the real project as it was until the turn is over. The directory gets a random ending: two sessions in different projects can start in the same millisecond, and with the session name alone they shared one upper layer, so one session's changes went to the other's project or nowhere [OBSERVED 2026-12-07, three attempts started together].
    In: nothing. Out: nothing; LAYER is set.
    """
    global LAYER
    probe = subprocess.run(["unshare", "-Urm", "true"], capture_output=True)
    if probe.returncode != 0:
        sys.exit("nopilot: the overlay needs unprivileged user namespaces, and 'unshare -Urm true' failed here (%s). "
                 "Set overlay = off (or NOPILOT_OVERLAY=off) to run without it."
                 % probe.stderr.decode("utf-8", errors="replace").strip())
    parent = "/dev/shm/nopilot-%d" % os.getuid()
    os.makedirs(parent, exist_ok=True)
    LAYER = tempfile.mkdtemp(prefix=os.path.basename(STATE) + "-", dir=parent)
    os.makedirs(os.path.join(STATE, "before"), exist_ok=True)


def open_turn(step_id):
    """Make an empty upper layer for the turn that starts with the owner's message in this step.

    Why: a turn's changes are written into the project when it ends, so the next turn must start from the project as it is then, including what the owner changed by hand in between; an upper layer kept from the turn before would hide that. A process the model left running keeps the layer of the turn it was started in. state and lower are where overlay-enter.sh holds the real .nopilot and the real project while it mounts. With overlay = keep nothing is ever written to the project, so the first layer is used for the whole session.
    In: the step number of the owner's message. Out: nothing; TURN and TURN_STEP are set.
    """
    global TURN, TURN_STEP
    if TURN and CONFIG["overlay"] == "keep":
        return
    TURN = os.path.join(LAYER, "%04d" % step_id)
    TURN_STEP = step_id
    for name in ("upper", "work", "state", "lower"):
        os.makedirs(os.path.join(TURN, name))


def content_mark(path):
    """Say what is at a path, in one short string that is equal for equal content.

    Why: applying a turn skips what is already the same, and undo must know whether a path is still what the turn left there before it touches it. Mode bits are part of the mark, so a chmod counts as a change.
    In: a path. Out: None when nothing is there, "dir", "link:<where it points>", "special" for anything that is neither file, directory nor link, else the SHA-256 of the file and its mode.
    """
    if not os.path.lexists(path):
        return None
    if os.path.islink(path):
        return "link:" + os.readlink(path)
    if os.path.isdir(path):
        return "dir"
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode):
        return "special"
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return "%s:%o" % (digest.hexdigest(), stat.S_IMODE(info.st_mode))


def set_aside(target, saved):
    """Move a file or a whole directory out of the project into the turn's undo directory.

    Why: what a turn deletes or replaces is kept, so the turn can be taken back. A move and not a copy: the path is about to be removed anyway, and on one filesystem a move is a rename.
    In: the path in the project, the path to keep it at. Out: nothing.
    """
    os.makedirs(os.path.dirname(saved), exist_ok=True)
    shutil.move(target, saved)


def close_turn():
    """Write the turn's changes into the project, keeping what they replace, and drop the turn's upper layer.

    Why: the upper layer is the whole of what the model changed in this turn. A character device 0,0 there means "this was deleted" and a directory marked opaque means "this replaced the old directory"; everything else is a new or changed file. The walk is done here, outside the namespace, so the files are written as the owner. Each change is noted in undo/<step>/manifest.json with what was there before (kept under undo/<step>/files) and a mark of what was written, which is all that undo_turn needs. A file is written beside its place and renamed, so the owner's file is the old one or the new one. The layer stays in the ramdisk while a process from this turn may still be running in it.
    In: nothing. Out: nothing; the project holds the changes and TURN is empty.
    """
    global TURN
    upper = os.path.join(TURN, "upper")
    project = os.getcwd()
    undo = os.path.join(STATE, "undo", "%04d" % TURN_STEP)
    saved_root = os.path.join(undo, "files")
    manifest = []
    for folder, subfolders, files in os.walk(upper):
        relative_folder = os.path.relpath(folder, upper)
        target_folder = os.path.normpath(os.path.join(project, relative_folder))
        # os.walk lists a link to a directory among the directories and does not go into it; here it is a file to copy.
        links = [name for name in subfolders if os.path.islink(os.path.join(folder, name))]
        subfolders[:] = [name for name in subfolders if name not in links and (folder != upper or name != ".nopilot")]
        names = [name for name in files + links if folder != upper or name != ".nopilot"]
        if folder != upper:
            opaque = False
            try:
                opaque = os.getxattr(folder, "user.overlay.opaque") == b"y"
            except OSError:
                pass
            before = content_mark(target_folder)
            if before != "dir":
                if before is not None:
                    set_aside(target_folder, os.path.join(saved_root, relative_folder))
                os.mkdir(target_folder)
                manifest.append({"path": relative_folder, "existed": before is not None, "written": "dir"})
            elif opaque:
                for name in sorted(os.listdir(target_folder)):
                    if name in subfolders or name in names:
                        continue
                    relative = os.path.join(relative_folder, name)
                    set_aside(os.path.join(target_folder, name), os.path.join(saved_root, relative))
                    manifest.append({"path": relative, "existed": True, "written": None})
        for name in names:
            source = os.path.join(folder, name)
            relative = os.path.normpath(os.path.join(relative_folder, name))
            target = os.path.join(project, relative)
            saved = os.path.join(saved_root, relative)
            info = os.lstat(source)
            before = content_mark(target)
            if stat.S_ISCHR(info.st_mode) and info.st_rdev == 0:
                if before is not None:
                    set_aside(target, saved)
                    manifest.append({"path": relative, "existed": True, "written": None})
                continue
            after = content_mark(source)
            if after == "special":
                print("nopilot: %s is neither a file nor a link; it was not copied into the project" % relative, file=sys.stderr)
                continue
            if after == before:
                continue
            if before == "dir":
                set_aside(target, saved)
            elif before is not None:
                os.makedirs(os.path.dirname(saved), exist_ok=True)
                shutil.copy2(target, saved, follow_symlinks=False)
            shutil.copy2(source, target + ".nopilot-tmp", follow_symlinks=False)
            os.replace(target + ".nopilot-tmp", target)
            manifest.append({"path": relative, "existed": before is not None, "written": after})
    if manifest:
        os.makedirs(undo, exist_ok=True)
        write_atomic(os.path.join(undo, "manifest.json"), json.dumps(manifest, ensure_ascii=False, indent=1))
        print("nopilot: %d paths changed in the project (/undo takes this turn back)" % len(manifest), file=sys.stderr)
    if not LEFT_RUNNING:
        subprocess.run(["unshare", "-Ur", "rm", "-rf", TURN], check=False)
    TURN = ""


def undo_turn():
    """Take back the newest turn that has not been taken back, and tell the model in a step.

    Why: the owner sees the result of a turn in the real files and must be able to say no to it without git. The manifest is walked backwards, so what is inside a directory is handled before the directory. A path that is no longer what the turn left there has been changed by someone since; it is left alone and named, not overwritten. A file undone.txt marks the turn, so the next undo takes the turn before it. The step makes the model read what happened together with the owner's next message.
    In: nothing. Out: the sentence the model is told, "" when there was nothing to undo; the project is changed and a line is printed.
    """
    root = os.path.join(STATE, "undo")
    names = sorted(os.listdir(root)) if os.path.isdir(root) else []
    waiting = [name for name in names if not os.path.exists(os.path.join(root, name, "undone.txt"))]
    if not waiting:
        print("nopilot: nothing to undo in %s" % STATE)
        return ""
    name = waiting[-1]
    with open(os.path.join(root, name, "manifest.json"), encoding="utf-8") as f:
        manifest = json.load(f)
    project = os.getcwd()
    put_back = []
    left = []
    for entry in reversed(manifest):
        target = os.path.join(project, entry["path"])
        saved = os.path.join(root, name, "files", entry["path"])
        now = content_mark(target)
        if now != entry["written"] or (now == "dir" and os.listdir(target)):
            left.append(entry["path"])
            continue
        if now == "dir":
            os.rmdir(target)
        elif now is not None:
            os.remove(target)
        if entry["existed"]:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.move(saved, target)
        put_back.append(entry["path"])
    report = "The owner took back the changes of the turn that began at step %s. Now as before that turn: %s." % (
        name, ", ".join(sorted(put_back)) or "nothing")
    if left:
        report += " Left as they are, because they were changed after the turn: %s." % ", ".join(sorted(left))
    write_atomic(os.path.join(root, name, "undone.txt"), report + "\n")
    step_id = save_step([{"role": "user", "content": "[harness] " + report}])
    append_line(TRANSCRIPT, "\n===== %04d harness\n%s" % (step_id, report))
    print("nopilot: " + report)
    return "[harness] " + report


def close_layer():
    """End the overlay when the session ends: apply a turn that was cut short, and empty the ramdisk.

    Why: a session can end in the middle of a turn (the step limit, a runner's SIGTERM, an endpoint that gives up). What the model had changed by then is written into the project like a finished turn, with its undo. With overlay = keep nothing is written and the layer is left where the owner can read it.
    In: nothing. Out: nothing.
    """
    if CONFIG["overlay"] == "keep":
        print("nopilot: overlay = keep, the project is unchanged. This session's changes are in %s" % os.path.join(TURN, "upper"), file=sys.stderr)
        return
    if TURN:
        close_turn()
    subprocess.run(["unshare", "-Ur", "rm", "-rf", LAYER], check=False)


def find_python():
    """Work out which Python directories go on the model's PATH, and whether the toolbox is among them.

    Why: models call python and pytest as if they were there. The project's own environment goes first, because
    only it has the project's packages; the toolbox comes after it and supplies whatever the project's lacks.
    The same order holds inside any interpreter the model starts by its full path: pyfallback/sitecustomize.py,
    put on PYTHONPATH here, adds the toolbox's packages after that interpreter's own.
    In: nothing. Out: True when the toolbox exists and is used; TOOL_PATH holds the directories, in order.
    """
    candidates = [os.path.join(os.getcwd(), ".venv", "bin"), os.path.join(os.getcwd(), "venv", "bin")]
    if os.environ.get("VIRTUAL_ENV"):
        candidates.append(os.path.join(os.environ["VIRTUAL_ENV"], "bin"))
    for folder in candidates:
        if os.path.exists(os.path.join(folder, "python")):
            TOOL_PATH.append(folder)
            break
    toolbox = CONFIG["python_env"] or os.path.expanduser("~/.local/share/nopilot/python")
    if toolbox == "off" or not os.path.exists(os.path.join(toolbox, "bin", "python")):
        return False
    TOOL_PATH.append(os.path.join(toolbox, "bin"))
    sites = glob.glob(os.path.join(toolbox, "lib", "python3.*", "site-packages"))
    if sites:
        fallback = os.path.join(HERE, "pyfallback")
        TOOL_ENV["NOPILOT_TOOLBOX_SITE"] = sites[0]
        TOOL_ENV["PYTHONPATH"] = os.pathsep.join(p for p in (fallback, os.environ.get("PYTHONPATH", "")) if p)
    os.makedirs(os.path.dirname(WISHLIST), exist_ok=True)
    return True


def write_atomic(path, text):
    """Replace a file with new text so that a reader sees the old file or the new one, never half of each.

    Why: the model and the harness both write context.txt, and a crash must not leave it cut short.
    In: path, text. Out: nothing; the file at path holds text.
    """
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def append_line(path, text):
    """Append text to a log file.

    Why: meter.log and transcript.log are followed with tail -F, so they are only ever appended to.
    In: path, text (a trailing newline is added). Out: nothing.
    """
    with open(path, "a", encoding="utf-8") as f:
        f.write(text + "\n")


def step_path(step_id):
    """Give the file name of a step. Why: one place decides the four-digit form. In: int. Out: path."""
    return os.path.join(STEPS, "%04d.json" % step_id)


def next_step_id():
    """Find the number for the next step.

    Why: steps are never deleted, so the highest number on disk plus one is always free.
    In: nothing. Out: int, 1 for an empty session.
    """
    numbers = [int(name[:4]) for name in os.listdir(STEPS) if name.endswith(".json")]
    if not numbers:
        return 1
    return max(numbers) + 1


def save_step(messages):
    """Write one step to disk and add its number at the end of context.txt.

    Why: context.txt is read again here, not kept in memory, because the model may have edited it while its
    command ran; the new step goes after whatever the model left there.
    In: list of API messages that belong together. Out: the step's number.
    """
    step_id = next_step_id()
    write_atomic(step_path(step_id), json.dumps({"id": step_id, "messages": messages}, ensure_ascii=False, indent=1))
    current = ""
    if os.path.exists(CONTEXT):
        with open(CONTEXT, encoding="utf-8") as f:
            current = f.read()
    if current and not current.endswith("\n"):
        current += "\n"
    write_atomic(CONTEXT, current + "%04d\n" % step_id)
    return step_id


def build_messages(system_prompt):
    """Turn context.txt into the message list for the next request.

    Why: this is the whole of the model's memory. A number sends that step, "12-20" sends a range, a # line is
    sent as a note, and anything else is reported back to the model instead of crashing the session. A step
    holds the model's message exactly as the endpoint gave it; only the fields every endpoint accepts are sent
    back, plus those named in pass_back. With api = responses the stored items are sent back whole, because
    that endpoint wants its own reasoning items returned as it gave them. A message of the model with neither text nor a tool call is kept in its step and not sent: some endpoints refuse an empty message.
    In: the system prompt. Out: (messages, problems) where problems is a list of sentences about bad lines.
    """
    with open(CONTEXT, encoding="utf-8") as f:
        lines = f.read().splitlines()
    messages = [{"role": "system", "content": system_prompt}]
    fields = SENT_FIELDS + tuple(name.strip() for name in CONFIG["pass_back"].split(",") if name.strip())
    whole = CONFIG["api"] == "responses"
    problems = []
    sent_steps = 0
    for number, raw in enumerate(lines, start=1):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            messages.append({"role": "user", "content": "[context.txt note] " + line.lstrip("# ")})
            continue
        first, _, last = line.partition("-")
        if not first.isdigit() or (last and not last.isdigit()):
            problems.append("context.txt line %d (%r) is neither a step number nor a # note; it was skipped." % (number, raw))
            continue
        for step_id in range(int(first), int(last or first) + 1):
            if not os.path.exists(step_path(step_id)):
                problems.append("context.txt line %d names step %04d, which does not exist; it was skipped." % (number, step_id))
                continue
            with open(step_path(step_id), encoding="utf-8") as f:
                stored = json.load(f)["messages"]
            if not whole:
                stored = [message for message in stored if message.get("role") != "assistant" or message.get("content") or message.get("tool_calls")]
            messages.extend(message if whole else {k: v for k, v in message.items() if k in fields} for message in stored)
            sent_steps += 1
    if sent_steps == 0:
        problems.append("context.txt named no steps, so step 0001 was sent.")
        with open(step_path(1), encoding="utf-8") as f:
            stored = json.load(f)["messages"]
        messages.extend(message if whole else {k: v for k, v in message.items() if k in fields} for message in stored)
    if problems:
        messages.append({"role": "user", "content": "[harness] " + " ".join(problems)})
    return messages, problems


def call_model(messages):
    """Send one request, in the form the configured api wants, and return the parsed answer.

    Why: plain urllib, so the harness has no packages to install. Rate limits, server errors and failed
    connections are retried three times; anything else stops the run with the server's own words. With stream set, a silence longer than the limit counts as a failed connection, and what had arrived of that answer is dropped.
    With api = responses the request is stateless (store false, encrypted reasoning included), so that
    context.txt and not the provider's stored conversation decides what the model sees.
    In: message list, the system prompt first. Out: the response as a dict.
    """
    if CONFIG["api"] == "responses":
        tool = dict(BASH_TOOL["function"], type="function")
        body = {"model": CONFIG["model"], "instructions": messages[0]["content"], "input": messages[1:],
                "tools": [tool], "store": False, "include": ["reasoning.encrypted_content"]}
        if CONFIG["effort"]:
            body["reasoning"] = {"effort": CONFIG["effort"]}
        url = CONFIG["base_url"].rstrip("/") + "/responses"
    else:
        body = {"model": CONFIG["model"], "messages": messages, "tools": [BASH_TOOL]}
        if CONFIG["effort"]:
            body["reasoning_effort"] = CONFIG["effort"]
        url = CONFIG["base_url"].rstrip("/") + "/chat/completions"
    if CONFIG["extra"]:
        body.update(json.loads(CONFIG["extra"]))
    streamed = bool(CONFIG["stream"]) and CONFIG["api"] != "responses"
    if streamed:
        body["stream"] = True
        body["stream_options"] = {"include_usage": True}
    # The timeout is per read. For a whole answer that is the wait for all of it; for a streamed one it is the longest silence allowed.
    wait = int(CONFIG["stream"]) if streamed else 900
    key = CONFIG["api_key"]
    request = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST")
    request.add_header("Content-Type", "application/json")
    if key:
        request.add_header("Authorization", "Bearer " + key)
    for attempt in (1, 2, 3, 4):
        try:
            with urllib.request.urlopen(request, timeout=wait) as response:
                if streamed:
                    return read_stream(response)
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            text = error.read().decode("utf-8", errors="replace")
            if error.code not in (429, 500, 502, 503, 529) or attempt == 4:
                sys.exit("nopilot: the endpoint answered %d: %s" % (error.code, text[:2000]))
            print("nopilot: endpoint answered %d, waiting %d s" % (error.code, 15 * attempt), file=sys.stderr)
            time.sleep(15 * attempt)
        except (urllib.error.URLError, OSError) as error:
            if attempt == 4:
                sys.exit("nopilot: no answer from %s: %s" % (url, error))
            print("nopilot: no answer from the endpoint (%s), waiting %d s" % (error, 15 * attempt), file=sys.stderr)
            time.sleep(15 * attempt)


def merge_delta(whole, delta):
    """Add one piece of a streamed message to what has been gathered so far.

    Why: a streamed answer comes as many small dicts shaped like the whole message. Text grows by being joined; everything else (ids, names, types, signatures) is given once, or repeated unchanged, and is set. Lists hold tool calls or reasoning details whose pieces say which entry they belong to with "index". The result must be exactly the message a request that is not streamed would have given, because it is stored and sent back.
    In: the dict gathered so far (changed in place), one delta. Out: nothing.
    """
    for key, value in delta.items():
        if value is None:
            continue
        if isinstance(value, str) and key in ("content", "reasoning", "reasoning_content", "arguments", "text", "summary", "data"):
            whole[key] = (whole.get(key) or "") + value
        elif isinstance(value, dict):
            whole.setdefault(key, {})
            merge_delta(whole[key], value)
        elif isinstance(value, list) and value and all(isinstance(entry, dict) for entry in value):
            entries = whole.setdefault(key, [])
            for entry in value:
                index = entry.get("index", len(entries) - 1 if entries else 0)
                while len(entries) <= index:
                    entries.append({})
                merge_delta(entries[index], entry)
        else:
            whole[key] = value


def read_stream(response):
    """Read a streamed chat answer to its end and give it in the form of one that was not streamed.

    Why: so the rest of the harness does not know the difference. While reading, the model's thinking is written out as it comes: to the terminal when there is one, and to transcript.log, so the owner sees that the model is at work and what it is at. The answer's own text is printed by the loop when it is whole, as before. The usage comes in the last piece, because the request asks for it; that keeps the meter.
    In: the open HTTP response. Out: dict with choices (one message, finish_reason) and usage.
    """
    message = {}
    finish_reason = None
    usage = {}
    thinking_shown = False
    show = sys.stdout.isatty()
    for raw in response:
        line = raw.decode("utf-8", errors="replace").strip()
        if not line.startswith("data:") or line == "data: [DONE]":
            continue
        chunk = json.loads(line[5:])
        if chunk.get("error"):
            sys.exit("nopilot: the endpoint reported an error in the middle of an answer: %s" % json.dumps(chunk["error"])[:2000])
        if chunk.get("usage"):
            usage = chunk["usage"]
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            thinking = delta.get("reasoning") or delta.get("reasoning_content") or ""
            if thinking:
                with open(TRANSCRIPT, "a", encoding="utf-8") as f:
                    f.write(thinking if thinking_shown else "\n===== thinking\n" + thinking)
                if show:
                    sys.stdout.write("\033[2m" + thinking + "\033[0m")
                    sys.stdout.flush()
                thinking_shown = True
            merge_delta(message, delta)
            finish_reason = choice.get("finish_reason") or finish_reason
    if thinking_shown:
        append_line(TRANSCRIPT, "")
        if show:
            print()
    return {"choices": [{"message": message, "finish_reason": finish_reason}], "usage": usage}


def read_answer(response):
    """Bring the answer of either api into one form for the loop.

    Why: the two endpoints say the same things with different names. The loop needs the text, the bash calls,
    whether the answer was cut at the output limit, and the token counts; the step file needs the model's own
    items exactly as they came, so they can be sent back unchanged.
    In: the response dict. Out: dict with items (to store), text, calls (list of (id, arguments as JSON text)),
    cut_short, usage (in the chat api's names, which meter_line reads), result_item (function making the item
    that carries a command's output back).
    """
    if CONFIG["api"] == "responses":
        if "output" not in response:
            sys.exit("nopilot: the endpoint sent no output: %s" % json.dumps(response)[:2000])
        items = response["output"]
        texts = [part.get("text", "") for item in items if item.get("type") == "message"
                 for part in item.get("content") or [] if part.get("type") == "output_text"]
        calls = [(item["call_id"], item.get("arguments", "")) for item in items if item.get("type") == "function_call"]
        used = response.get("usage") or {}
        usage = {"prompt_tokens": used.get("input_tokens", 0), "completion_tokens": used.get("output_tokens", 0),
                 "prompt_tokens_details": {"cached_tokens": (used.get("input_tokens_details") or {}).get("cached_tokens", 0)}}
        cut_short = (response.get("incomplete_details") or {}).get("reason") == "max_output_tokens"
        return {"items": items, "text": "\n".join(texts), "calls": calls, "cut_short": cut_short, "usage": usage,
                "result_item": lambda call_id, text: {"type": "function_call_output", "call_id": call_id, "output": text}}
    if not response.get("choices"):
        sys.exit("nopilot: the endpoint sent no choices: %s" % json.dumps(response)[:2000])
    kept = dict(response["choices"][0]["message"])
    kept["role"] = "assistant"
    kept["content"] = kept.get("content") or ""
    if not kept.get("tool_calls"):
        kept.pop("tool_calls", None)
    calls = [(call["id"], (call.get("function") or {}).get("arguments", "")) for call in kept.get("tool_calls") or []]
    cut_short = response["choices"][0].get("finish_reason") == "length"
    return {"items": [kept], "text": kept["content"], "calls": calls, "cut_short": cut_short,
            "usage": response.get("usage") or {},
            "result_item": lambda call_id, text: {"role": "tool", "tool_call_id": call_id, "content": text}}


def copilot_wait(work):
    """Run one piece of the SDK's asynchronous work and wait for it.

    Why: the SDK is asyncio and the harness is not. The SDK's loop runs in its own thread for the whole session, as in the owner's cuckoos-nest bridge, so its events keep flowing while the main thread waits for the owner at the prompt.
    In: a coroutine. Out: what it returns.
    """
    import asyncio
    return asyncio.run_coroutine_threadsafe(work, COPILOT["loop"]).result()


def copilot_start(system_prompt, continue_latest):
    """Start the Copilot client and open this session's Copilot session.

    Why: Copilot hands out agent sessions, not single model calls. Three options make a session behave like a bare model: our system prompt replaces Copilot's, only the tools we declare are available (so none of Copilot's own run; our bash is declared as replacing Copilot's built-in tool of that name, which the runtime otherwise refuses), and Copilot's instructions and skills are left out [DOCUMENTED cuckoos-nest README and bridge.py, read 2026-12-08]. bash is declared with a handler, so the SDK calls copilot_bash itself and feeds the result to the model. The session's id is kept in copilot-session.txt, so -c can resume the same session with its history.
    In: the system prompt, True when -c was given. Out: nothing; COPILOT holds loop, client and session.
    """
    import asyncio
    import threading
    from copilot import CopilotClient, Tool, ToolSet
    COPILOT.update({"loop": asyncio.new_event_loop(), "step": [], "step_id": 0, "calls": 0, "model_steps": 0, "meter": "", "error": "",
                    "totals": {"prompt": 0, "cached": 0, "completion": 0}, "started": time.time(), "done": threading.Event()})
    threading.Thread(target=COPILOT["loop"].run_forever, daemon=True).start()
    COPILOT["client"] = CopilotClient(working_directory=os.getcwd(), github_token=CONFIG["api_key"] or None, log_level="error")
    copilot_wait(COPILOT["client"].start())
    tool = Tool(name="bash", description=BASH_TOOL["function"]["description"], parameters=BASH_TOOL["function"]["parameters"],
                handler=copilot_bash, skip_permission=True, overrides_built_in_tool=True)
    options = {"model": CONFIG["model"], "tools": [tool], "available_tools": ToolSet().add_custom("*"),
               "system_message": {"mode": "replace", "content": system_prompt}, "skip_custom_instructions": True,
               "enable_skills": False, "on_event": copilot_event}
    if CONFIG["effort"]:
        options["reasoning_effort"] = CONFIG["effort"]
    id_file = os.path.join(STATE, "copilot-session.txt")
    if continue_latest and os.path.exists(id_file):
        with open(id_file, encoding="utf-8") as f:
            COPILOT["session"] = copilot_wait(COPILOT["client"].resume_session(f.read().strip(), **options))
    else:
        COPILOT["session"] = copilot_wait(COPILOT["client"].create_session(**options))
        write_atomic(id_file, COPILOT["session"].session_id + "\n")


def copilot_save():
    """Write the step that is being gathered, if there is one.

    Why: a step is the model's message with the answers to its tool calls. With the SDK those arrive as separate events, so they are gathered in COPILOT["step"] and written when the next message comes or the session goes idle.
    In: nothing. Out: nothing.
    """
    if COPILOT["step"]:
        save_step(COPILOT["step"])
    COPILOT["step"] = []
    COPILOT["calls"] = 0


def copilot_event(event):
    """Take one event from the Copilot session: a message of the model, the usage of a model call, an error, or idle.

    Why: this is where the SDK's stream becomes the harness's files. A message starts a new step, stored in the chat form the other apis store, so steps read the same whatever api wrote them. Usage becomes a meter line; Copilot's price is in billionths of an AI credit, one credit being $0.01. Idle means the model has stopped calling the tool. The step limit is kept here by aborting the session. Runs on the SDK's thread, as does copilot_bash, so the two never write at once.
    In: the event. Out: nothing.
    """
    kind = event.type.value
    data = event.data
    if kind == "assistant.message":
        copilot_save()
        COPILOT["model_steps"] += 1
        COPILOT["step_id"] = next_step_id()
        calls = [{"id": request.tool_call_id, "type": "function", "function": {"name": request.name, "arguments": json.dumps(request.arguments)}}
                 for request in data.tool_requests or []]
        message = {"role": "assistant", "content": data.content or ""}
        if calls:
            message["tool_calls"] = calls
        COPILOT["step"] = [message]
        if data.content:
            print(data.content)
            append_line(TRANSCRIPT, "\n===== %04d model\n%s" % (COPILOT["step_id"], data.content))
        if COPILOT["model_steps"] > int(CONFIG["max_steps"] or "200") and not COPILOT["error"]:
            COPILOT["error"] = "stopped after NOPILOT_MAX_STEPS=%s model steps" % (CONFIG["max_steps"] or "200")
            COPILOT["loop"].create_task(COPILOT["session"].abort())
    if kind == "assistant.usage":
        usage = {"prompt_tokens": data.input_tokens or 0, "completion_tokens": data.output_tokens or 0,
                 "prompt_tokens_details": {"cached_tokens": data.cache_read_tokens or 0, "cache_write_tokens": data.cache_write_tokens or 0}}
        if data.copilot_usage:
            usage["cost"] = data.copilot_usage.total_nano_aiu / 1e9 * 0.01
        # The usage of a model call comes before its message [OBSERVED 2026-12-08, SDK 1.0.35], so the step it belongs to is the next one to be written, after the one still being gathered.
        upcoming = next_step_id() + (1 if COPILOT["step"] else 0)
        COPILOT["meter"] = meter_line(upcoming, usage, COPILOT["totals"], COPILOT["started"])
        append_line(METER, time.strftime("%H:%M:%S ") + COPILOT["meter"])
    if kind == "session.error":
        COPILOT["error"] = COPILOT["error"] or "the Copilot session reported: %s" % (data.message or "an error without a message")
        copilot_save()
        COPILOT["done"].set()
    if kind == "session.idle":
        copilot_save()
        COPILOT["done"].set()


async def copilot_bash(invocation):
    """Run one bash call the model made through the Copilot session, and give the SDK the answer.

    Why: the SDK calls this itself and pairs the answer with the call, so nothing has to be matched by hand. The command runs in a worker thread, so the SDK's loop keeps reading events while it runs. The meter line added is the newest one known, which is that of the call that asked for this command, since usage arrives before the message [OBSERVED 2026-12-08, SDK 1.0.35].
    In: the SDK's invocation (arguments, tool_call_id). Out: a ToolResult with the text the model is shown.
    """
    import asyncio
    from copilot import ToolResult
    if not COPILOT["step"]:
        COPILOT["step_id"] = next_step_id()
    COPILOT["calls"] += 1
    index = COPILOT["calls"]
    try:
        arguments = invocation.arguments if isinstance(invocation.arguments, dict) else json.loads(invocation.arguments)
        command = arguments["command"]
        timeout_s = int(arguments.get("timeout_s", 120))
    except (ValueError, KeyError, TypeError) as error:
        result = "[harness] the tool call could not be read (%s). Send JSON with command and timeout_s." % error
    else:
        print("$ " + command)
        append_line(TRANSCRIPT, "\n===== %04d $ %s" % (COPILOT["step_id"], command))
        result = await asyncio.to_thread(run_bash, command, timeout_s, "%04d-%d" % (COPILOT["step_id"], index))
        append_line(TRANSCRIPT, result[-4000:])
    if COPILOT["meter"]:
        result += "\n[meter] " + COPILOT["meter"]
    COPILOT["step"].append({"role": "tool", "tool_call_id": invocation.tool_call_id, "content": result})
    return ToolResult(text_result_for_llm=result)


def copilot_turn(user_text):
    """Send the owner's message to the Copilot session and wait until the model has stopped.

    Why: with this api the loop of model call, command, model call is the SDK's; the harness's part is the tool, the files and the wait.
    In: the message. Out: nothing; exits loud when the session reported an error or the step limit was reached.
    """
    COPILOT["done"].clear()
    copilot_wait(COPILOT["session"].send(user_text))
    COPILOT["done"].wait()
    if COPILOT["error"]:
        sys.exit("nopilot: " + COPILOT["error"])


def run_bash(command, timeout_s, label):
    """Run one command for the model and return what it is told.

    Why: the model sets the time limit itself. Output goes to a file under out/, not to a pipe: a pipe is only
    finished when every process holding it has exited, so "server &" would keep the harness waiting after bash
    itself was done. With a file the harness waits for bash alone, and a process left running keeps writing to
    the same file, where the model can read it later. The command runs in its own process group so a timeout
    kills everything it started. Long output is sent with the middle cut, so one cat of a big file cannot fill
    the context without the model choosing it.
    In: command, timeout in seconds, a label for the output file. Out: text for the tool result.
    """
    started = time.time()
    full = os.path.join(OUT, label + ".txt")
    environment = dict(os.environ, PATH=os.pathsep.join([BIN] + TOOL_PATH + [os.environ.get("PATH", "")]))
    environment.update(TOOL_ENV)
    argv = ["bash", "-c", command]
    turn = TURN
    if CONFIG["overlay"]:
        argv = ["unshare", "-Urm", os.path.join(HERE, "overlay-enter.sh"), os.getcwd(), TURN, STATE] + argv
    with open(full, "wb") as sink:
        process = subprocess.Popen(argv, stdout=sink, stderr=subprocess.STDOUT,
                                   stdin=subprocess.DEVNULL, start_new_session=True, env=environment)
    LEFT_RUNNING.append(process.pid)
    try:
        process.wait(timeout=timeout_s)
        status = "exit code %d" % process.returncode
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        status = "killed after %d s (the timeout you set)" % timeout_s
    try:
        os.killpg(process.pid, 0)
    except ProcessLookupError:
        LEFT_RUNNING.remove(process.pid)
    if CONFIG["overlay"] and TURN == turn:
        # TURN differs only when the session ended while this command ran (with api = copilot commands run in a worker thread); the layer is applied and gone then.
        snapshot = os.path.join(STATE, "snap", label)
        subprocess.run(["unshare", "-Ur", "cp", "-a", os.path.join(TURN, "upper"), snapshot], check=False)
    with open(full, "rb") as f:
        output = f.read().decode("utf-8", errors="replace")
    if len(output) > MAX_SENT_CHARS:
        half = MAX_SENT_CHARS // 2
        output = "%s\n[... %d characters cut; the whole output is in %s ...]\n%s" % (
            output[:half], len(output) - MAX_SENT_CHARS, full, output[-half:])
    return "%s\n[%s, %.1f s]" % (output, status, time.time() - started)


def stop_left_running():
    """Kill what the model's commands left running, when the session ends.

    Why: a command may start a server with & and return; that is allowed and useful during the session. When the harness ends, by itself or because a bench runner's timeout sent SIGTERM, those processes must not live on and hold a port for the next attempt. A group is remembered from the moment its command starts, so one that is still running when SIGTERM arrives is stopped too, and forgotten as soon as it is seen to be gone, so a finished group's number is never signalled later.
    In: nothing. Out: nothing.
    """
    for group in LEFT_RUNNING:
        try:
            os.killpg(group, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if LAYER:
        close_layer()


def on_sigterm(number, frame):
    """Turn SIGTERM into an ordinary exit. Why: so stop_left_running runs when a runner's timeout ends the harness. In: signal arguments. Out: exits with 143."""
    sys.exit(143)


def meter_line(step_id, usage, totals, started):
    """Add one request to the running totals and make the meter line.

    Why: the model is told what its context costs after every step, so that pruning is its own informed choice.
    Cached tokens are shown because editing early history throws the provider's cache away. When the provider
    reports the cost of a request itself (OpenRouter does), that figure is summed and shown, since it knows its
    own price tiers; otherwise the cost is worked out from price, whose optional fourth number is the price of
    tokens written to the cache.
    In: step number, the usage dict from the response, the totals dict (changed in place), session start time.
    Out: the line.
    """
    prompt = usage.get("prompt_tokens", 0)
    details = usage.get("prompt_tokens_details") or {}
    cached = details.get("cached_tokens", 0)
    written = details.get("cache_write_tokens", 0)
    totals["written"] = totals.get("written", 0) + written
    if isinstance(usage.get("cost"), (int, float)):
        totals["reported_cost"] = totals.get("reported_cost", 0.0) + usage["cost"]
    completion = usage.get("completion_tokens", 0)
    totals["prompt"] += prompt
    totals["cached"] += cached
    totals["completion"] += completion
    line = "step %04d: context %d tokens (%d cached), answer %d tokens; session %d in, %d out, %d s" % (
        step_id, prompt, cached, completion, totals["prompt"], totals["completion"], time.time() - started)
    if written:
        line += ", %d written to cache" % written
    price = CONFIG["price"]
    if "reported_cost" in totals:
        line += ", $%.4f (as the provider reports it)" % totals["reported_cost"]
    elif price:
        numbers = [float(x) for x in price.split(",")]
        p_in, p_cached, p_out = numbers[:3]
        p_written = numbers[3] if len(numbers) > 3 else p_in
        plain = totals["prompt"] - totals["cached"] - totals["written"]
        cost = (plain * p_in + totals["cached"] * p_cached + totals["written"] * p_written
                + totals["completion"] * p_out) / 1e6
        line += ", $%.4f" % cost
    return line


def main():
    """Run the session: read a message, let the model work until it stops calling the tool, repeat.

    Why: flat on purpose. Every turn rebuilds the request from the files, so whatever the model or the owner
    changed on disk is what the model sees next. An answer the endpoint cut at its output limit is not taken
    as the model being finished: the model is told, and the loop goes on. Neither is an answer with no text and no tool call: a model that stops like that has usually stopped in the middle of its own thinking [OBSERVED 2026-12-08 by the bench session], so it is sent back once.
    In: argv (-p for one task from stdin, -c to continue the latest session, --undo to take back the latest turn and exit), the environment. Out: exit code 0 when the model stopped by itself.
    """
    one_shot = "-p" in sys.argv[1:]
    if "--undo" in sys.argv[1:]:
        open_session(True)
        undo_turn()
        return
    signal.signal(signal.SIGTERM, on_sigterm)
    CONFIG.update(load_config())
    if CONFIG["api"] == "copilot":
        # The SDK lives in its own environment (setup-copilot.sh). The harness starts itself again with that Python, so no other api needs any package.
        copilot_env = os.environ.get("NOPILOT_COPILOT_ENV") or os.path.expanduser("~/.local/share/nopilot/copilot")
        copilot_python = os.path.join(copilot_env, "bin", "python")
        if os.path.realpath(sys.prefix) != os.path.realpath(copilot_env):
            if not os.path.exists(copilot_python):
                sys.exit("nopilot: api = copilot needs the Copilot SDK. Run %s first." % os.path.join(HERE, "setup-copilot.sh"))
            os.execv(copilot_python, [copilot_python, os.path.abspath(__file__)] + sys.argv[1:])
    open_session("-c" in sys.argv[1:])
    if CONFIG["overlay"]:
        os.makedirs(os.path.join(STATE, "snap"), exist_ok=True)
        open_layer()
    with open(CONFIG["prompt"] or os.path.join(HERE, "prompt.md"), encoding="utf-8") as f:
        prompt_lines = f.read().split("\n")
    # A line starting with a tag such as "[overlay] " describes something that exists only when that feature is
    # on: it is sent without the tag then, and left out otherwise, so the prompt never describes what is not there.
    features = {"[overlay] ": bool(CONFIG["overlay"]), "[python] ": find_python(), "[context] ": CONFIG["api"] != "copilot"}
    told = []
    for line in prompt_lines:
        tag = line[:line.find("] ") + 2] if line.startswith("[") and "] " in line else ""
        if tag in features and not features[tag]:
            continue
        told.append(line[len(tag):] if tag in features else line)
    system_prompt = "\n".join(told).replace("{state}", STATE).replace("{cwd}", os.getcwd())
    system_prompt = system_prompt.replace("{tools}", os.path.join(HERE, "python-tools.txt")).replace("{wishlist}", WISHLIST)
    # {installed} is filled with the programs that are really here, so the prompt cannot claim one that is missing.
    installed = [name for name in ("gcc", "make", "git", "curl", "wget", "jq", "rg") if shutil.which(name)]
    system_prompt = system_prompt.replace("{installed}", ", ".join(installed))
    max_steps = int(CONFIG["max_steps"] or "200")
    totals = {"prompt": 0, "cached": 0, "completion": 0}
    started = time.time()
    model_steps = 0
    undo_note = ""

    while True:
        if one_shot:
            user_text = sys.stdin.read()
        else:
            try:
                user_text = input("\nnopilot> ")
            except EOFError:
                return
        if not user_text.strip():
            if one_shot:
                sys.exit("nopilot: no task on stdin")
            continue
        if user_text.strip() == "/undo" and not one_shot:
            undo_note = undo_turn()
            continue
        step_id = save_step([{"role": "user", "content": user_text}])
        append_line(TRANSCRIPT, "\n===== %04d user\n%s" % (step_id, user_text))
        if CONFIG["overlay"]:
            open_turn(step_id)
        sent_back_empty = False
        asked_to_confirm = False
        if CONFIG["api"] == "copilot" and not COPILOT:
            copilot_start(system_prompt, "-c" in sys.argv[1:])

        while CONFIG["api"] == "copilot":
            # The Copilot session does not read steps, so what an undo changed is sent with the owner's next message.
            copilot_turn((undo_note + "\n\n" if undo_note else "") + user_text)
            undo_note = ""
            break
        while CONFIG["api"] != "copilot":
            if model_steps >= max_steps:
                sys.exit("nopilot: stopped after NOPILOT_MAX_STEPS=%d model steps" % max_steps)
            model_steps += 1
            messages, problems = build_messages(system_prompt)
            for problem in problems:
                append_line(TRANSCRIPT, "[harness] " + problem)
            answer = read_answer(call_model(messages))
            calls = answer["calls"]
            cut_short = answer["cut_short"]
            upcoming = next_step_id()
            meter = meter_line(upcoming, answer["usage"], totals, started)
            append_line(METER, time.strftime("%H:%M:%S ") + meter)
            if answer["text"]:
                print(answer["text"])
                append_line(TRANSCRIPT, "\n===== %04d model\n%s" % (upcoming, answer["text"]))
            if not calls and cut_short:
                note = "[harness] your answer was cut off at the output limit before it was finished. Continue in smaller pieces."
                append_line(TRANSCRIPT, note)
                save_step(answer["items"] + [{"role": "user", "content": note}])
                continue
            if not calls and not answer["text"].strip() and not sent_back_empty:
                note = "[harness] your last turn had no answer and no command. Continue working, or give your final answer."
                append_line(TRANSCRIPT, note)
                save_step(answer["items"] + [{"role": "user", "content": note}])
                sent_back_empty = True
                continue
            if not calls and CONFIG["confirm"] and not asked_to_confirm:
                note = "[harness] you answered without calling the tool. If you are finished, give your final answer once more, complete. If you are not, continue working."
                append_line(TRANSCRIPT, note)
                save_step(answer["items"] + [{"role": "user", "content": note}])
                asked_to_confirm = True
                continue
            if not calls:
                save_step(answer["items"])
                break
            sent_back_empty = False
            step_messages = list(answer["items"])
            for index, (call_id, arguments_text) in enumerate(calls, start=1):
                try:
                    arguments = json.loads(arguments_text)
                    command = arguments["command"]
                    timeout_s = int(arguments.get("timeout_s", 120))
                except (ValueError, KeyError, TypeError) as error:
                    result = "[harness] the tool call could not be read (%s). Send JSON with command and timeout_s." % error
                else:
                    print("$ " + command)
                    append_line(TRANSCRIPT, "\n===== %04d $ %s" % (upcoming, command))
                    result = run_bash(command, timeout_s, "%04d-%d" % (upcoming, index))
                    append_line(TRANSCRIPT, result[-4000:])
                if cut_short:
                    result += "\n[harness] your answer was cut off at the output limit; this call may be incomplete."
                if index == len(calls):
                    result += "\n[meter] " + meter
                step_messages.append(answer["result_item"](call_id, result))
            save_step(step_messages)
        if CONFIG["overlay"] == "apply":
            close_turn()
        if one_shot:
            return


if __name__ == "__main__":
    try:
        main()
    finally:
        # Cleaning up is done here and not in an atexit function. Python joins its worker threads before it runs atexit functions, so with api = copilot an exit in the middle of a command waited for that command to finish before anything was killed, and the thread pool the SDK writes through was already shut down when the client was to be stopped [OBSERVED 2026-12-08]. Every way out of main, sys.exit and SIGTERM included, passes here.
        stop_left_running()
        if COPILOT.get("client"):
            import asyncio
            try:
                asyncio.run_coroutine_threadsafe(COPILOT["client"].stop(), COPILOT["loop"]).result(timeout=20)
            except Exception as error:
                # After SIGTERM the Copilot CLI has usually exited by itself, and stop() says so with an exception; that must not replace the harness's own exit code [OBSERVED 2026-12-08: exit 1 where 143 was due].
                print("nopilot: the Copilot client was already gone or did not stop cleanly (%s)" % error, file=sys.stderr)
