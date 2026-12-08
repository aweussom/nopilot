#!/usr/bin/env python3
"""Check undo per turn against a scripted endpoint: no key, no model, a few seconds.

Why: undo writes and removes the owner's files, so it is checked on a made-up project before any real one. Each case builds a small project in a temporary directory, lets nopilot.py run commands the script hands out as if a model had asked for them, and compares the project with what it should be, path by path, content and mode.
Usage: tests/test_undo.py    Exit code 0 when every case holds; a failing case says what differs.
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

for s in (sys.stdout, sys.stderr):
    s.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
NOPILOT = os.path.join(os.path.dirname(HERE), "nopilot.py")
SCRIPT = []
FAILED = []

TURN_ONE = ("echo changed > a.txt; rm b.txt; echo new > c.txt; rm -rf d; mkdir d; echo z > d/z; chmod +x run.sh; "
            "mkdir -p n/m; echo q > n/m/q; rm -rf e; echo now a file > e; rm f; mkdir f; echo in > f/in; ln -sfn d/z link")


class Handler(BaseHTTPRequestHandler):
    """Answer each request with the next entry of SCRIPT: a command to run, None for a final answer, or {"say": text} for an answer with that text and no command."""

    def do_POST(self):
        """Serve one chat request. Why: the harness needs nothing more from an endpoint. In: the request. Out: JSON."""
        asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        entry = SCRIPT.pop(0)
        if entry == "stall":
            # Start an answer and then say nothing, to see the harness give up on the silence and ask again.
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b'data: {"id": "c1", "object": "chat.completion.chunk", "created": 1, "model": "scripted", "choices": [{"index": 0, "delta": {"role": "assistant", "reasoning": "hm"}}]}\n\n')
            self.wfile.flush()
            time.sleep(6)
            return
        message = {"role": "assistant", "content": "done"}
        if isinstance(entry, dict):
            message = {"role": "assistant", "content": entry["say"]}
        elif entry is not None:
            message = {"role": "assistant", "content": "", "tool_calls": [{"id": "c%d" % len(SCRIPT), "type": "function", "function": {"name": "bash", "arguments": json.dumps({"command": entry, "timeout_s": 20})}}]}
        if asked.get("stream"):
            # The same message in pieces: thinking in two, text in two, and the tool call's arguments cut in the middle.
            pieces = [{"role": "assistant", "reasoning": "think"}, {"reasoning": "ing"}]
            text = message["content"]
            pieces += [{"content": text[:len(text) // 2]}, {"content": text[len(text) // 2:]}]
            for call in message.get("tool_calls", []):
                arguments = call["function"]["arguments"]
                pieces.append({"tool_calls": [{"index": 0, "id": call["id"], "type": "function", "function": {"name": "bash", "arguments": arguments[:7]}}]})
                pieces.append({"tool_calls": [{"index": 0, "function": {"arguments": arguments[7:]}}]})
            head = {"id": "c1", "object": "chat.completion.chunk", "created": 1, "model": "scripted"}
            lines = ["data: " + json.dumps(dict(head, choices=[{"index": 0, "delta": piece}])) for piece in pieces]
            lines.append("data: " + json.dumps(dict(head, choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}])))
            lines.append("data: " + json.dumps(dict(head, choices=[], usage={"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18})))
            lines.append("data: [DONE]")
            body = ("\n\n".join(lines) + "\n\n").encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        body = json.dumps({"choices": [{"message": message, "finish_reason": "stop"}], "usage": {}}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *arguments):
        """Stay quiet. Why: the test prints its own lines. In: ignored. Out: nothing."""


def make_project():
    """Build the made-up project. Why: one of every kind of path a turn can touch. In: nothing. Out: its path."""
    project = tempfile.mkdtemp(prefix="nopilot-undo-")
    for name, text in (("a.txt", "one\n"), ("b.txt", "two\n"), ("run.sh", "echo hi\n"), ("f", "a file\n"), ("d/x", "x\n"), ("d/sub/y", "y\n"), ("e/inside", "e\n")):
        os.makedirs(os.path.dirname(os.path.join(project, name)), exist_ok=True)
        with open(os.path.join(project, name), "w", encoding="utf-8") as f:
            f.write(text)
    os.symlink("a.txt", os.path.join(project, "link"))
    return project


def tree(project):
    """Describe every path of the project outside .nopilot. Why: two trees are equal when these are. In: path. Out: dict."""
    found = {}
    for folder, subfolders, files in os.walk(project):
        if folder == project and ".nopilot" in subfolders:
            subfolders.remove(".nopilot")
        for name in subfolders + files:
            path = os.path.join(folder, name)
            relative = os.path.relpath(path, project)
            if os.path.islink(path):
                found[relative] = "link:" + os.readlink(path)
            elif os.path.isdir(path):
                found[relative] = "dir"
            else:
                with open(path, "rb") as f:
                    found[relative] = "%s:%o" % (hashlib.sha256(f.read()).hexdigest()[:12], os.stat(path).st_mode & 0o777)
    return found


def nopilot(project, arguments, stdin_text, script):
    """Run the harness once in the project. Why: every case does this. In: path, argv, stdin, the commands. Out: its output."""
    SCRIPT[:] = script
    environment = dict(os.environ, HOME=project + "-home", NOPILOT_HARNESS_ENV=os.environ.get("NOPILOT_HARNESS_ENV") or os.path.expanduser("~/.local/share/nopilot/harness"), NOPILOT_BASE_URL="http://127.0.0.1:%d/v1" % PORT, NOPILOT_MODEL="scripted")
    done = subprocess.run([sys.executable, NOPILOT] + arguments, cwd=project, input=stdin_text, capture_output=True, text=True, encoding="utf-8", env=environment, timeout=120)
    if done.returncode != 0:
        FAILED.append("nopilot.py %s exited %d: %s" % (arguments, done.returncode, done.stderr[-500:]))
        print("FAIL  " + FAILED[-1])
    return done.stdout + done.stderr


def check(case, got, wanted):
    """Compare two descriptions and note what differs. Why: a failing case must say where. In: name, two values. Out: nothing."""
    if got == wanted:
        print("ok    " + case)
        return
    FAILED.append(case)
    print("FAIL  " + case)
    if isinstance(got, dict) and isinstance(wanted, dict):
        for path in sorted(set(got) | set(wanted)):
            if got.get(path) != wanted.get(path):
                print("        %s: is %s, should be %s" % (path, got.get(path), wanted.get(path)))
    else:
        print("        is %r, should be %r" % (got, wanted))


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
PORT = server.server_address[1]
threading.Thread(target=server.serve_forever, daemon=True).start()

# One turn that changes, adds and deletes files, replaces a directory, swaps a file and a directory both ways, then --undo.
project = make_project()
start = tree(project)
SHM = "/dev/shm/nopilot-%d" % os.getuid()
session_layers = "ls -d %s/$(basename $(readlink -f .nopilot/latest))-* 2>/dev/null | wc -l" % SHM
nopilot(project, ["-p"], "task", [TURN_ONE, None])
after_one = tree(project)
check("the turn reached the project", (after_one.get("c.txt") is not None, "b.txt" in after_one, after_one.get("e", "dir") != "dir", after_one.get("f"), after_one.get("link"), "d/x" in after_one, "d/z" in after_one), (True, False, True, "dir", "link:d/z", False, True))
nopilot(project, ["--undo"], "", [])
check("one turn, --undo: as before", tree(project), start)
check("this session left nothing in the ramdisk", subprocess.run(session_layers, shell=True, cwd=project, capture_output=True, text=True).stdout.strip(), "0")

# Two turns in one interactive session, /undo once: only the second is taken back. Then --undo takes the first.
project = make_project()
start = tree(project)
nopilot(project, ["-p"], "task", [TURN_ONE, None])
after_one = tree(project)
output = nopilot(project, ["-c"], "more\n/undo\n", ["echo again > a.txt; rm c.txt; echo g > d/g; rm -rf n", None])
check("two turns, /undo: the first turn stands", tree(project), after_one)
with open(os.path.join(project, ".nopilot", "latest", "context.txt"), encoding="utf-8") as f:
    last_step = f.read().split()[-1]
with open(os.path.join(project, ".nopilot", "latest", "steps", last_step + ".json"), encoding="utf-8") as f:
    check("the model is told in a step", "[harness] The owner took back" in f.read(), True)
nopilot(project, ["--undo"], "", [])
check("then --undo: as at the start", tree(project), start)
check("a third undo has nothing to do", "nothing to undo" in nopilot(project, ["--undo"], "", []), True)

# A file edited by hand after the turn is left alone and named; the rest is taken back.
project = make_project()
nopilot(project, ["-p"], "task", ["echo changed > a.txt; echo new > c.txt", None])
with open(os.path.join(project, "a.txt"), "w", encoding="utf-8") as f:
    f.write("the owner's own edit\n")
output = nopilot(project, ["--undo"], "", [])
with open(os.path.join(project, "a.txt"), encoding="utf-8") as f:
    check("hand-edited file is left alone", f.read(), "the owner's own edit\n")
check("the new file is removed", os.path.exists(os.path.join(project, "c.txt")), False)
check("the report names the file", "Left as they are, because they were changed after the turn: a.txt." in output, True)

# What the owner changes between two turns is what the model sees in the next one.
project = make_project()
nopilot(project, ["-p"], "task", ["echo changed > a.txt", None])
with open(os.path.join(project, "a.txt"), "w", encoding="utf-8") as f:
    f.write("edited between turns\n")
nopilot(project, ["-c", "-p"], "task", ["cat a.txt > seen.txt; cat .nopilot/latest/before/a.txt > seen-before.txt", None])
with open(os.path.join(project, "seen.txt"), encoding="utf-8") as f:
    check("the next turn sees the owner's edit", f.read(), "edited between turns\n")
with open(os.path.join(project, "seen-before.txt"), encoding="utf-8") as f:
    check("before/ is the project before this turn", f.read(), "edited between turns\n")

# overlay = keep still writes nothing.
project = make_project()
start = tree(project)
os.environ["NOPILOT_OVERLAY"] = "keep"
output = nopilot(project, ["-p"], "task", ["echo changed > a.txt", None])
del os.environ["NOPILOT_OVERLAY"]
check("overlay = keep leaves the project alone", tree(project), start)
kept = output.split("changes are in ")[-1].strip()
check("overlay = keep says where the changes are", os.path.exists(os.path.join(kept, "a.txt")), True)
# Only this test's own layer is removed. Other sessions, a bench round among them, have theirs in the same ramdisk directory.
subprocess.run(["unshare", "-Ur", "rm", "-rf", os.path.dirname(os.path.dirname(kept))], check=False)

# A process left running does not stop the turn from being applied, and is gone with its layer when the harness exits.
project = make_project()
nopilot(project, ["-p"], "task", ["sleep 300 & echo changed > a.txt", None])
with open(os.path.join(project, "a.txt"), encoding="utf-8") as f:
    check("a turn with a process left running is applied", f.read(), "changed\n")
check("and its layer is gone from the ramdisk", subprocess.run(session_layers, shell=True, cwd=project, capture_output=True, text=True).stdout.strip(), "0")

# An answer with no text and no command is not taken as final: the model is sent back once and goes on.
project = make_project()
nopilot(project, ["-p"], "task", [{"say": ""}, "echo changed > a.txt", None])
with open(os.path.join(project, "a.txt"), encoding="utf-8") as f:
    check("an empty answer does not end the turn", f.read(), "changed\n")
check("the scripted endpoint was asked three times", SCRIPT, [])

# Two empty answers in a row do end it, so a model that has nothing to say cannot loop.
project = make_project()
nopilot(project, ["-p"], "task", [{"say": ""}, {"say": ""}, "echo never > a.txt"])
check("a second empty answer in a row ends the turn", len(SCRIPT), 1)

# confirm = on: the first answer without a command is asked about once; without it the same answer ends the turn.
project = make_project()
os.environ["NOPILOT_CONFIRM"] = "on"
nopilot(project, ["-p"], "task", [{"say": "thinking that leaked into the answer"}, "echo changed > a.txt", None])
del os.environ["NOPILOT_CONFIRM"]
with open(os.path.join(project, "a.txt"), encoding="utf-8") as f:
    check("confirm = on lets the model go on after a stray answer", f.read(), "changed\n")
check("and asks only once in the turn", SCRIPT, [])
project = make_project()
nopilot(project, ["-p"], "task", [{"say": "thinking that leaked into the answer"}, "echo never > a.txt"])
check("without confirm the first answer ends the turn", len(SCRIPT), 1)

# stream is the default, so every case above was streamed. Here: the pieces become the same step and the same commands as an answer read whole, and the meter keeps its numbers.
project = make_project()
os.environ["NOPILOT_STREAM"] = "off"
nopilot(project, ["-p"], "task", [TURN_ONE, None])
check("stream = off: an answer read whole changes the project the same way", tree(project), after_one)
project = make_project()
start = tree(project)
os.environ["NOPILOT_STREAM"] = "on"
nopilot(project, ["-p"], "task", [TURN_ONE, None])
check("a streamed turn changes the project as a whole one does", tree(project), after_one)
with open(os.path.join(project, ".nopilot", "latest", "steps", "0002.json"), encoding="utf-8") as f:
    stored = json.load(f)["messages"][0]
check("the stored message is whole", (stored.get("reasoning"), json.loads(stored["tool_calls"][0]["function"]["arguments"])["command"]), ("thinking", TURN_ONE))
with open(os.path.join(project, ".nopilot", "latest", "meter.log"), encoding="utf-8") as f:
    check("the meter has the usage from the last piece", "context 11 tokens" in f.read(), True)
with open(os.path.join(project, ".nopilot", "latest", "transcript.log"), encoding="utf-8") as f:
    check("the thinking is in transcript.log", "===== thinking\nthinking\n" in f.read(), True)

# A stream that goes silent is given up after the limit and the request is sent again.
project = make_project()
os.environ["NOPILOT_STREAM"] = "2"
began = time.time()
output = nopilot(project, ["-p"], "task", ["stall", "echo changed > a.txt", None])
del os.environ["NOPILOT_STREAM"]
with open(os.path.join(project, "a.txt"), encoding="utf-8") as f:
    check("a silent stream is given up and asked again", f.read(), "changed\n")
check("and that is said on stderr", "no answer from the endpoint" in output, True)

print("%d failed" % len(FAILED))
sys.exit(1 if FAILED else 0)
