#!/usr/bin/env python3
"""A fake chat endpoint for testing nopilot.py without a key or a model.

Why: the loop, the step files and context.txt can be checked for free and in a second. The script is fixed:
request 1 gets a bash call that edits context.txt, request 2 a bash call with a bad line in context.txt and a
timeout, request 3 a command that leaves a process running, request 4 an edit with show and put, request 5 an
answer cut at the output limit, request 6 a final answer. Every answer carries a reasoning_content field, which
the harness must store and must not send back. Each request body is saved so the test can look at what the
harness sent. A request to a path ending in /responses gets the same script in OpenAI's Responses form, with a
reasoning item that the harness must send back whole.
Usage: fake_endpoint.py <port> <dir for request bodies>
"""
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

for s in (sys.stdout, sys.stderr):
    s.reconfigure(encoding="utf-8", errors="replace")

PORT = int(sys.argv[1])
SAVE = sys.argv[2]
COUNT = {"n": 0}
SCRIPT = [
    {"command": "echo hello; echo '# step 0001 was the task: say hello' > .nopilot/latest/context.txt.new; "
                "sed -n '2,$p' .nopilot/latest/context.txt >> .nopilot/latest/context.txt.new; "
                "mv .nopilot/latest/context.txt.new .nopilot/latest/context.txt", "timeout_s": 10},
    {"command": "echo nonsense >> .nopilot/latest/context.txt; sleep 5", "timeout_s": 1},
    {"command": "sleep 30 & echo started", "timeout_s": 10},
    {"command": "printf 'one\\ntwo\\n' > t.txt; put t.txt $(show t.txt 2 | cut -d'|' -f1) <<'EOF'\nTWO\nEOF", "timeout_s": 10},
    "cut",
    None,
]


def tool_call(n, arguments):
    """Build an assistant message with one bash call. Why: the shape the harness expects. In: n, dict. Out: dict."""
    return {"role": "assistant", "content": "", "reasoning_content": "thinking %d" % n, "tool_calls": [
        {"id": "call_%d" % n, "type": "function", "function": {"name": "bash", "arguments": json.dumps(arguments)}}]}


class Handler(BaseHTTPRequestHandler):
    """Answer every POST with the next entry of SCRIPT."""

    def do_POST(self):
        """Save the request body and send the scripted answer. Why: see module text. In/Out: HTTP."""
        body = self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8")
        COUNT["n"] += 1
        n = COUNT["n"]
        with open("%s/request-%d.json" % (SAVE, n), "w", encoding="utf-8") as f:
            f.write(body)
        entry = SCRIPT[min(n, len(SCRIPT)) - 1]
        finish = "stop"
        if entry == "cut":
            message = {"role": "assistant", "content": "Half an ans", "reasoning_content": "thinking %d" % n}
            finish = "length"
        elif entry:
            message = tool_call(n, entry)
            finish = "tool_calls"
        else:
            message = {"role": "assistant", "content": "Done: said hello."}
        answer = {"choices": [{"message": message, "finish_reason": finish}],
                  "usage": {"prompt_tokens": 100 * n, "completion_tokens": 10,
                            "prompt_tokens_details": {"cached_tokens": 50 * (n - 1)}}}
        if self.path.endswith("/responses"):
            output = [{"type": "reasoning", "id": "rs_%d" % n, "summary": [], "encrypted_content": "sealed %d" % n}]
            if message["content"]:
                output.append({"type": "message", "id": "msg_%d" % n, "role": "assistant",
                               "content": [{"type": "output_text", "text": message["content"]}]})
            for call in message.get("tool_calls") or []:
                output.append({"type": "function_call", "id": "fc_%d" % n, "call_id": call["id"], "name": "bash",
                               "arguments": call["function"]["arguments"]})
            answer = {"status": "incomplete" if finish == "length" else "completed", "output": output,
                      "incomplete_details": {"reason": "max_output_tokens"} if finish == "length" else None,
                      "usage": {"input_tokens": 100 * n, "output_tokens": 10,
                                "input_tokens_details": {"cached_tokens": 50 * (n - 1)}}}
        data = json.dumps(answer).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        """Stay quiet. Why: the test prints its own lines. In: ignored. Out: nothing."""


HTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
