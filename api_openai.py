"""api_openai.py: one request to an OpenAI-compatible endpoint, through OpenAI's own Python package.

Why: this file is everything nopilot knows about talking to OpenAI, OpenRouter and Ollama. The package puts a streamed answer together, tool calls and signed reasoning included, and keeps the fields it does not know (reasoning, reasoning_details, a provider's cost), so none of that is done by hand here [OBSERVED 2026-12-08 against OpenRouter, ollama.com and OpenAI]. The loop, the steps and the files are nopilot.py's; nothing here reads or writes them.

Two request forms: "chat" (/chat/completions) and "responses" (OpenAI's /responses, stateless: store false and encrypted reasoning included, so that context.txt and not the provider's stored conversation decides what the model sees). Both are streamed, and the model's thinking is handed to the caller piece by piece while it comes.
"""
import json
import random
import sys
import time

import openai

for s in (sys.stdout, sys.stderr):
    s.reconfigure(encoding="utf-8", errors="replace")


def send(config, messages, tool, on_thinking, on_text):
    """Send one request and give the answer in the one form the loop reads.

    Why: the two request forms say the same things with different names. The loop needs the text, the bash calls, whether the answer was cut at the output limit, and the token counts; the step file needs the model's own items as they came, so they can be sent back. Rate limits, server errors, failed connections and a silence longer than the limit are tried again three times, by this function and not by the package, so each wait is said on stderr; anything else stops the run with the server's own words. What had arrived of an answer that went silent is dropped, though the caller has been handed its pieces.
    In: config (the harness's settings: base_url, model, api_key, api, effort, extra, silence, stall), the message list with the system prompt first, the tool in chat form, a function that is given each piece of thinking as text, and one that is given each piece of the answer's text.
    Out: dict with items (to store), text, calls (list of (id, arguments as JSON text)), cut_short, usage (in the chat form's names), result_item (function making the item that carries a command's output back).
    """
    # The read timeout is per read, so for a streamed answer it is the longest silence allowed.
    client = openai.OpenAI(base_url=config["base_url"], api_key=config["api_key"] or "none", max_retries=0,
                           timeout=openai.Timeout(float(config["silence"]), connect=30.0))
    rest = json.loads(config["extra"]) if config["extra"] else {}
    if rest.get("seed") == "fresh":
        # A server that starts every request from the same seed when none is sent draws the same random numbers each time; NoLlama does [OBSERVED 2026-12-10 by the NoLlama session]. One number per request, kept for its retries.
        rest["seed"] = random.getrandbits(31)
    for attempt in (1, 2, 3, 4):
        try:
            if config["api"] == "responses":
                return send_responses(client, config, messages, tool, rest, on_thinking, on_text)
            return send_chat(client, config, messages, tool, rest, on_thinking, on_text)
        except openai.APIStatusError as error:
            if error.status_code not in (429, 500, 502, 503, 529) or attempt == 4:
                sys.exit("nopilot: the endpoint answered %d: %s" % (error.status_code, error.response.text[:2000]))
            print("nopilot: endpoint answered %d, waiting %d s" % (error.status_code, 15 * attempt), file=sys.stderr)
        except (openai.APIConnectionError, OSError) as error:
            if attempt == 4:
                sys.exit("nopilot: no answer from %s: %s" % (config["base_url"], error))
            print("nopilot: no answer from the endpoint (%s), waiting %d s" % (error, 15 * attempt), file=sys.stderr)
        time.sleep(15 * attempt)


def send_chat(client, config, messages, tool, rest, on_thinking, on_text):
    """One /chat/completions request. Why and Out: see send. In: the client, and send's arguments taken apart.

    Thinking has no event of its own in the package's stream; it is in the raw pieces, in the field reasoning [OBSERVED 2026-12-08 with Ollama and OpenRouter] or reasoning_content [DOCUMENTED NoLlama docs/API.md; not yet run].
    """
    body = dict(rest)
    if config["effort"]:
        body["reasoning_effort"] = config["effort"]
    last_piece = time.monotonic()
    with client.chat.completions.stream(model=config["model"], messages=messages, tools=[tool], extra_body=body,
                                        stream_options={"include_usage": True}) as stream:
        for event in stream:
            if event.type == "content.delta" and event.delta:
                # Ollama sends an empty piece of text with every piece of thinking [OBSERVED 2026-12-08, the owner's screen: each piece of thinking on its own line].
                on_text(event.delta)
            if event.type != "chunk" or not event.chunk.choices:
                continue
            extras = event.chunk.choices[0].delta.model_extra or {}
            piece = extras.get("reasoning") or extras.get("reasoning_content") or ""
            if piece:
                on_thinking(piece)
            delta = event.chunk.choices[0].delta
            if piece or delta.content or delta.tool_calls:
                last_piece = time.monotonic()
            if time.monotonic() - last_piece > float(config["stall"]):
                # A server can keep the connection alive with empty pieces while it produces nothing: NoLlama sends one every 15 s, also when its generation has hung, so the read never times out [OBSERVED 2026-12-12 by the bench session: five attempts waited an hour each]. Raised as a timeout so that send gives the request up and sends it again, as for silence.
                raise TimeoutError("only empty pieces for %s s" % config["stall"])
        try:
            completion = stream.get_final_completion()
        except openai.LengthFinishReasonError as error:
            # The package refuses to hand over an answer that was cut at the output limit, and raises with the answer inside. The loop wants it: it tells the model that it was cut [OBSERVED 2026-12-08 by the bench session: a traceback at NoLlama's limit of 4,096 answer tokens, mail/0045-from-bench.md].
            completion = error.completion
    if not completion.choices:
        sys.exit("nopilot: the endpoint sent no choices: %s" % completion.model_dump_json()[:2000])
    kept = completion.choices[0].message.model_dump(exclude_none=True)
    kept["role"] = "assistant"
    kept["content"] = kept.get("content") or ""
    kept.pop("parsed", None)
    for call in kept.get("tool_calls") or []:
        # The stream helper adds its own reading of the arguments; the endpoint did not send it and does not want it back.
        call.get("function", {}).pop("parsed_arguments", None)
    if not kept.get("tool_calls"):
        kept.pop("tool_calls", None)
    calls = [(call["id"], (call.get("function") or {}).get("arguments", "")) for call in kept.get("tool_calls") or []]
    usage = completion.usage.model_dump(exclude_none=True) if completion.usage else {}
    return {"items": [kept], "text": kept["content"], "calls": calls, "cut_short": completion.choices[0].finish_reason == "length",
            "usage": usage, "result_item": chat_result}


def send_responses(client, config, messages, tool, rest, on_thinking, on_text):
    """One /responses request. Why and Out: see send. In: the client, and send's arguments taken apart.

    OpenAI does not send the thinking itself, only a summary of it, and only when asked, so it is asked for. The stored items are sent back whole on the next request, because this endpoint wants its own reasoning items returned as it gave them.
    """
    body = dict(rest)
    reasoning = {"summary": "auto"}
    if config["effort"]:
        reasoning["effort"] = config["effort"]
    arguments = {"model": config["model"], "instructions": messages[0]["content"], "input": messages[1:],
                 "tools": [dict(tool["function"], type="function")], "store": False, "include": ["reasoning.encrypted_content"], "reasoning": reasoning, "extra_body": body}
    with client.responses.stream(**arguments) as stream:
        for event in stream:
            if event.type == "response.reasoning_summary_text.delta":
                on_thinking(event.delta)
            if event.type == "response.reasoning_summary_part.done":
                on_thinking("\n")
            if event.type == "response.output_text.delta" and event.delta:
                on_text(event.delta)
        response = stream.get_final_response()
    items = [item.model_dump(exclude_none=True) for item in response.output]
    for item in items:
        item.pop("parsed_arguments", None)
        for part in item.get("content") or []:
            if isinstance(part, dict):
                part.pop("parsed", None)
    texts = [part.get("text", "") for item in items if item.get("type") == "message"
             for part in item.get("content") or [] if part.get("type") == "output_text"]
    calls = [(item["call_id"], item.get("arguments", "")) for item in items if item.get("type") == "function_call"]
    used = response.usage.model_dump(exclude_none=True) if response.usage else {}
    usage = {"prompt_tokens": used.get("input_tokens", 0), "completion_tokens": used.get("output_tokens", 0),
             "prompt_tokens_details": {"cached_tokens": (used.get("input_tokens_details") or {}).get("cached_tokens", 0)}}
    cut_short = bool(response.incomplete_details) and response.incomplete_details.reason == "max_output_tokens"
    return {"items": items, "text": "\n".join(texts), "calls": calls, "cut_short": cut_short, "usage": usage, "result_item": responses_result}


def chat_result(call_id, text):
    """Make the chat message that carries a command's output back. Why: the form differs per request form. In: call id, text. Out: dict."""
    return {"role": "tool", "tool_call_id": call_id, "content": text}


def responses_result(call_id, text):
    """Make the /responses item that carries a command's output back. Why: the form differs per request form. In: call id, text. Out: dict."""
    return {"type": "function_call_output", "call_id": call_id, "output": text}
