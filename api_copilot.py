"""api_copilot.py: a GitHub Copilot session used as a model, through GitHub's Copilot SDK.

Why: this file is everything nopilot knows about the SDK. Copilot hands out agent sessions, not single model calls: the session keeps the history and runs the loop of model call, tool call, model call itself. Three options make a session behave like a bare model: our system prompt replaces Copilot's, only the tools we declare are available (our bash is declared as replacing Copilot's built-in tool of that name, which the runtime otherwise refuses), and Copilot's instructions and skills are left out [DOCUMENTED cuckoos-nest README and bridge.py, read 2026-12-08]. What the session does is handed to nopilot.py as plain events; the steps and the files are nopilot.py's, and nothing here reads or writes them.

The SDK is asyncio and the harness is not. The SDK's loop runs in its own thread for the whole session, so its events keep flowing while the main thread waits for the owner at the prompt.
"""
import asyncio
import json
import threading

from copilot import CopilotClient, Tool, ToolResult, ToolSet

STATE = {}


def wait(work, timeout=None):
    """Run one piece of the SDK's asynchronous work on its loop and wait for it. In: a coroutine, optional seconds. Out: what it returns."""
    return asyncio.run_coroutine_threadsafe(work, STATE["loop"]).result(timeout=timeout)


def start(config, system_prompt, tool, session_id, on_event, run_tool):
    """Start the Copilot client and open or resume a session.

    Why: bash is declared with a handler, so the SDK calls run_tool itself and pairs the answer with the call; nothing has to be matched by hand.
    In: the harness's settings (model, effort, api_key as an optional GitHub token), the system prompt, the tool in chat form, a session id to resume or "", on_event(kind, payload) which is called on the SDK's thread, and run_tool(call_id, arguments) -> text which is called in a worker thread so the SDK's loop keeps reading events while a command runs.
    Out: the session's id, for the caller to keep so -c can resume it.
    """
    import os
    STATE.update({"loop": asyncio.new_event_loop(), "on_event": on_event, "run_tool": run_tool})
    threading.Thread(target=STATE["loop"].run_forever, daemon=True).start()
    STATE["client"] = CopilotClient(working_directory=os.getcwd(), github_token=config["api_key"] or None, log_level="error")
    wait(STATE["client"].start())
    declared = Tool(name=tool["function"]["name"], description=tool["function"]["description"], parameters=tool["function"]["parameters"],
                    handler=handle_tool, skip_permission=True, overrides_built_in_tool=True)
    options = {"model": config["model"], "tools": [declared], "available_tools": ToolSet().add_custom("*"),
               "system_message": {"mode": "replace", "content": system_prompt}, "skip_custom_instructions": True,
               "enable_skills": False, "on_event": handle_event}
    if config["effort"]:
        options["reasoning_effort"] = config["effort"]
    if session_id:
        STATE["session"] = wait(STATE["client"].resume_session(session_id, **options))
    else:
        STATE["session"] = wait(STATE["client"].create_session(**options))
    return STATE["session"].session_id


def handle_event(event):
    """Turn one SDK event into a plain one for the harness.

    Why: the harness should not know the SDK's types. A message is given in the chat form the other request forms store, so steps read the same whoever wrote them. Usage is given in the chat form's names; Copilot's price is in billionths of an AI credit, one credit being $0.01, and is given in dollars. The usage of a model call comes before its message [OBSERVED 2026-12-08, SDK 1.0.35].
    In: the SDK's event. Out: nothing; on_event is called with ("message", dict), ("usage", dict), ("error", text) or ("idle", None).
    """
    kind = event.type.value
    data = event.data
    if kind == "assistant.message":
        message = {"role": "assistant", "content": data.content or ""}
        calls = [{"id": request.tool_call_id, "type": "function", "function": {"name": request.name, "arguments": json.dumps(request.arguments)}}
                 for request in data.tool_requests or []]
        if calls:
            message["tool_calls"] = calls
        STATE["on_event"]("message", message)
    if kind == "assistant.usage":
        usage = {"prompt_tokens": data.input_tokens or 0, "completion_tokens": data.output_tokens or 0,
                 "prompt_tokens_details": {"cached_tokens": data.cache_read_tokens or 0, "cache_write_tokens": data.cache_write_tokens or 0}}
        if data.copilot_usage:
            usage["cost"] = data.copilot_usage.total_nano_aiu / 1e9 * 0.01
        STATE["on_event"]("usage", usage)
    if kind == "session.error":
        STATE["on_event"]("error", data.message or "an error without a message")
    if kind == "session.idle":
        STATE["on_event"]("idle", None)


async def handle_tool(invocation):
    """Answer one tool call of the session by asking the harness to run it. In: the SDK's invocation. Out: a ToolResult with the text the model is shown."""
    text = await asyncio.to_thread(STATE["run_tool"], invocation.tool_call_id, invocation.arguments)
    return ToolResult(text_result_for_llm=text)


def send(text):
    """Send the owner's message to the session. Why: the session then works by itself until it reports idle. In: the message. Out: nothing."""
    wait(STATE["session"].send(text))


def abort():
    """Ask the session to stop what it is doing, without waiting for it. Why: the step limit (called on the SDK's own thread) and the owner's Ctrl-C (called on the main thread). In: nothing. Out: nothing."""
    asyncio.run_coroutine_threadsafe(STATE["session"].abort(), STATE["loop"])


def stop():
    """Stop the client. Why: it runs the Copilot CLI as a child process. In: nothing. Out: nothing; raises what the SDK raises when the CLI is already gone."""
    if STATE.get("client"):
        wait(STATE["client"].stop(), timeout=20)
