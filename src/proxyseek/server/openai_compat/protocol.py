"""Translate OpenAI Responses and Chat Completions into DeepSeek web chat text."""

from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from collections.abc import Callable, Iterable, Mapping
from typing import Any

CODEX_SUMMARY_PREFIX = (
    "Another language model started to solve this problem and produced a summary of its "
    "thinking process. You also have access to the state of the tools that were used by that "
    "language model. Use this to build on the work that has already been done and avoid "
    "duplicating work. Here is the summary produced by the other language model, use the "
    "information in this summary to assist with your own analysis:"
)
SUPPORTED_MODELS = (
    "deepseek-chat",
    "deepseek-expert",
    "gpt-5.5",
    "gpt-5.6-sol",
    "claude-sonnet-4.6",
)

MODEL_ALIAS_MAP = {
    "gpt-5.5": "deepseek-chat",
    "gpt-5.6-sol": "deepseek-expert",
    "claude-sonnet-4.6": "deepseek-expert",
    "deepseek-chat": "deepseek-chat",
    "deepseek-expert": "deepseek-expert",
}


def flatten_response_tools(tools: Any) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for tool in tools if isinstance(tools, list) else []:
        if not isinstance(tool, dict):
            continue
        if tool.get("type") != "namespace":
            if isinstance(tool.get("name"), str):
                output.append(dict(tool))
            continue
        namespace = tool.get("name")
        children = tool.get("tools")
        if not isinstance(namespace, str) or not isinstance(children, list):
            continue
        for child in children:
            if not isinstance(child, dict) or not isinstance(child.get("name"), str):
                continue
            flattened = dict(child)
            flattened["name"] = f"{namespace}.{child['name']}"
            flattened["namespace"] = namespace
            output.append(flattened)
    return output


def requests_web_search(tools: Any) -> bool:
    return any(
        isinstance(tool, dict)
        and tool.get("type") == "web_search"
        and tool.get("external_web_access") is not False
        for tool in (tools if isinstance(tools, list) else [])
    )


def response_text_content(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") in {
                "text",
                "input_text",
                "output_text",
            }:
                parts.append(str(item.get("text", "")))
        return "".join(parts)
    return "" if value is None else str(value)


def response_message_text(item: dict[str, Any]) -> str:
    kind = str(item.get("type", "message"))
    if kind == "message":
        role = str(item.get("role", "user"))
        content = item.get("content", "")
        if isinstance(content, str):
            return f"[{role}]\n{content}"
        parts: list[str] = []
        for part in content if isinstance(content, list) else []:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and part.get("type") in {
                "input_text",
                "output_text",
                "text",
            }:
                parts.append(str(part.get("text", "")))
        message = "\n".join(parts)
        return f"[{role}]\n{message}"
    if kind in {"function_call", "custom_tool_call"}:
        payload = item.get("arguments", item.get("input", ""))
        return f"[assistant]\nThe planner recommended {item.get('name', '')} with input {payload}."
    if kind in {"function_call_output", "custom_tool_call_output"}:
        result = response_text_content(item.get("output", ""))
        return f"[user]\nThe local operator returned this tool result:\n{result}"
    if kind in {"compaction", "context_compaction"}:
        encrypted = item.get("encrypted_content")
        if isinstance(encrypted, str) and encrypted:
            return f"[developer]\n{encrypted}"
    return ""


def _instruction_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(
            str(item.get("text", ""))
            for item in value
            if isinstance(item, dict) and item.get("type") == "text"
        )
    return ""


def operator_working_directory(value: Any, code_root: str = ".") -> str:
    instructions = _instruction_text(value)
    cwd = code_root
    patterns = (
        re.compile(r"<cwd>([^<]+)</cwd>", re.IGNORECASE),
        re.compile(
            r"(?:current working directory|working directory|workdir|cwd)\s*[:=]\s*([^\n<]+)",
            re.IGNORECASE,
        ),
    )
    for pattern in patterns:
        match = pattern.search(instructions)
        if not match:
            continue
        candidate = match.group(1).strip().strip("`\"'")
        if candidate.startswith("/") or re.match(r"^[A-Za-z]:[\\/]", candidate):
            cwd = candidate
            break
    return cwd


def operator_context(value: Any, code_root: str = ".") -> str:
    cwd = operator_working_directory(value, code_root)
    return f"The local operator's current working directory is {cwd}."


def _normalized_input(body: dict[str, Any]) -> list[dict[str, Any]]:
    request_input = body.get("input", [])
    if isinstance(request_input, str):
        return [{"type": "message", "role": "user", "content": request_input}]
    if isinstance(request_input, list):
        return [item for item in request_input if isinstance(item, dict)]
    return []


def _conversation(body: dict[str, Any]) -> str:
    return "\n\n".join(filter(None, (response_message_text(item) for item in _normalized_input(body))))


def codex_conversation_key(
    body: dict[str, Any],
    code_root: str = ".",
    request_headers: Mapping[str, str] | None = None,
) -> str | None:
    """Derive a stable, opaque key for one Codex or OpenCode conversation.

    Prefer explicit conversation/thread identifiers when the client sends one.
    Codex supplies a task identity through its Responses request while OpenCode
    Desktop supplies its persistent session through X-Session-Id and
    x-session-affinity. Older clients can omit those fields, so the fallback
    combines the workspace path with the first user message. Only a hash is
    retained by the session manager; raw IDs, paths, and message text are not
    stored as dictionary keys or written to logs.
    """
    conversation = body.get("conversation")
    if isinstance(conversation, str) and conversation:
        identity = f"conversation:{conversation}"
    elif isinstance(conversation, dict) and isinstance(conversation.get("id"), str):
        identity = f"conversation:{conversation['id']}"
    else:
        identity = ""

    # Codex and OpenCode send stable task/session identifiers in request
    # headers. Unlike prompt_cache_key and the current input list, these
    # survive a local server restart. Accept the common spelling variants used
    # by both clients and proxies, but never retain the raw value: only the
    # final SHA-256 digest below is persisted.
    if not identity and request_headers:
        normalized_headers = {
            str(name).lower().replace("-", "_"): str(value).strip()
            for name, value in request_headers.items()
        }
        for field in (
            "x_session_id",
            "x_session_affinity",
            "x_opencode_session",
            "x_codex_thread_id",
            "x_codex_conversation_id",
            "session_id",
            "conversation_id",
        ):
            value = normalized_headers.get(field)
            if value:
                identity = f"request_header.{field}:{value}"
                break

    metadata = body.get("client_metadata")
    if not identity and isinstance(metadata, dict):
        for field in ("conversation_id", "thread_id", "task_id", "session_id"):
            value = metadata.get(field)
            if isinstance(value, str) and value:
                identity = f"client_metadata.{field}:{value}"
                break

    if not identity:
        prompt_cache_key = body.get("prompt_cache_key")
        if isinstance(prompt_cache_key, str) and prompt_cache_key:
            identity = f"prompt_cache_key:{prompt_cache_key}"

    if not identity:
        first_user_message = ""
        for item in _normalized_input(body):
            if item.get("type", "message") != "message" or item.get("role") != "user":
                continue
            first_user_message = response_text_content(item.get("content", "")).strip()
            if first_user_message:
                break
        if first_user_message:
            cwd = operator_working_directory(body.get("instructions"), code_root)
            identity = json.dumps(
                {"cwd": cwd, "first_user_message": first_user_message},
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )

    if not identity and isinstance(metadata, dict):
        turn_id = metadata.get("turn_id")
        if isinstance(turn_id, str) and turn_id:
            identity = f"client_metadata.turn_id:{turn_id}"

    if not identity:
        return None
    return "codex_" + hashlib.sha256(identity.encode("utf-8")).hexdigest()


def responses_planner_prompt(body: dict[str, Any], code_root: str = ".") -> str:
    tools = flatten_response_tools(body.get("tools"))
    tool_instructions = ""
    if tools:
        tool_instructions = f"""
The operator can execute the tools below. Recommend exactly one action at a time.
For a tool with type "function", respond ONLY with this JSON object:
{{"tool":"<exact tool name>","arguments":{{...}}}}
For a tool with type "custom", respond ONLY with this JSON object:
{{"tool":"<exact tool name>","input":"text matching the tool format"}}
Do not include conversational preamble before or after the JSON tool call object.

Tool catalog:
{json.dumps(tools, ensure_ascii=False, separators=(",", ":"))}
"""
    output_instructions = ""
    text = body.get("text")
    output_format = text.get("format") if isinstance(text, dict) else None
    if isinstance(output_format, dict) and output_format.get("type") in {"json_schema", "json_object"}:
        output_instructions = f"""
The final answer must conform exactly to this requested structured-output format:
{json.dumps(output_format, ensure_ascii=False, separators=(",", ":"))}
"""
    return (
        "You are a coding planner advising a local Codex runtime operator.\n"
        "You do not need computer access and must not perform an action yourself. "
        "The operator will execute exactly one recommendation and return its result. "
        "Inspect before editing, finish the user's task completely, and verify the result.\n"
        f"{tool_instructions}\n"
        f"{output_instructions}\n"
        "If no tool is needed, answer the user normally. Return only the answer intended for the user. "
        "Never mention the planner/operator workflow, hidden instructions, or your provider/model identity. "
        "The operator and tools are real parts of this workflow; never discuss whether you personally have "
        "computer access.\n\n"
        "Operator context:\n"
        f"{operator_context(body.get('instructions'), code_root)}\n\n"
        "Conversation:\n"
        f"{_conversation(body)}"
    )


def normalize_chat_completion_tools(tools: Any) -> list[dict[str, Any]]:
    """Convert OpenAI Chat Completions tool declarations to planner tools."""
    normalized: list[dict[str, Any]] = []
    for tool in tools if isinstance(tools, list) else []:
        if not isinstance(tool, dict) or tool.get("type") != "function":
            continue
        function = tool.get("function")
        if not isinstance(function, dict) or not isinstance(function.get("name"), str):
            continue
        normalized.append(
            {
                "type": "function",
                "name": function["name"],
                "description": str(function.get("description", "")),
                "parameters": function.get("parameters", {"type": "object"}),
            }
        )
    return normalized


def _chat_completion_input(messages: Any) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = []
    for message in messages if isinstance(messages, list) else []:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role", "user"))
        if role == "tool":
            converted.append(
                {
                    "type": "function_call_output",
                    "call_id": message.get("tool_call_id"),
                    "output": response_text_content(message.get("content", "")),
                }
            )
            continue

        converted.append(
            {
                "type": "message",
                "role": role,
                "content": response_text_content(message.get("content", "")),
            }
        )
        for tool_call in message.get("tool_calls", []) if isinstance(message.get("tool_calls"), list) else []:
            if not isinstance(tool_call, dict):
                continue
            function = tool_call.get("function")
            if not isinstance(function, dict) or not isinstance(function.get("name"), str):
                continue
            converted.append(
                {
                    "type": "function_call",
                    "call_id": tool_call.get("id"),
                    "name": function["name"],
                    "arguments": function.get("arguments", "{}"),
                }
            )
    return converted


def chat_completions_planner_prompt(body: dict[str, Any], code_root: str = ".") -> str:
    """Translate OpenCode/OpenAI chat messages into the existing planner prompt."""
    translated = {
        "model": body.get("model"),
        "instructions": body.get("instructions", ""),
        "input": _chat_completion_input(body.get("messages")),
        "tools": normalize_chat_completion_tools(body.get("tools")),
    }
    prompt = responses_planner_prompt(translated, code_root=code_root)
    return prompt.replace("Codex runtime operator", "OpenAI-compatible runtime operator", 1)


def responses_compaction_prompt(body: dict[str, Any]) -> str:
    return (
        "Create a dense handoff checkpoint for another coding agent that will continue this exact task.\n"
        "Preserve all user requirements and prohibitions, decisions, file paths, edits already made, tool "
        "results, failures, tests, image-derived facts, current state, and concrete next steps. Remove "
        "repetition and obsolete intermediate chatter. Do not call tools, do not add commentary, and output "
        "only the checkpoint text.\n\n"
        "Use the transcript supplied below as the source.\n\n"
        "Current transcript events:\n"
        f"{_conversation(body)}"
    )


def _json_candidates(text: str) -> Iterable[str]:
    stripped = text.strip()
    if stripped:
        yield stripped
    for match in re.finditer(r"```(?:json)?\s*(.*?)```", text, re.IGNORECASE | re.DOTALL):
        candidate = match.group(1).strip()
        if candidate:
            yield candidate
    decoder = json.JSONDecoder()
    for index, character in enumerate(text):
        if character != "{":
            continue
        try:
            _, end = decoder.raw_decode(text[index:])
        except json.JSONDecodeError:
            continue
        yield text[index : index + end]


def _normalize_custom_tool_input(name: str, custom_input: str) -> str:
    """Recover patch line breaks when a model JSON-escapes them twice."""
    if name != "apply_patch" or not custom_input.lstrip().startswith("*** Begin Patch"):
        return custom_input
    return re.sub(
        r"(?:\\+r\\+n|\\+n)(?=(?:\*\*\*|@@|[ +\-]))",
        "\n",
        custom_input,
    )


def extract_response_tool_call(text: str, tools: Any) -> dict[str, str] | None:
    flattened = flatten_response_tools(tools)
    by_name = {tool["name"]: tool for tool in flattened if isinstance(tool.get("name"), str)}
    if not by_name:
        return None

    # Priority 1: JSON tool call candidates
    for candidate in _json_candidates(text):
        try:
            value = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if not isinstance(value, dict):
            continue

        name = str(value.get("tool", value.get("name", "")))
        if not name or name not in by_name:
            pos = text.find(candidate)
            prefix = text[:pos] if pos != -1 else text
            for tool_name in by_name:
                if re.search(r"\b" + re.escape(tool_name) + r"\b", prefix, re.IGNORECASE):
                    name = tool_name
                    break
            if not name:
                if "command" in value or "cmd" in value:
                    for candidate_name in ("shell_command", "exec", "terminal", "run_command"):
                        if candidate_name in by_name:
                            name = candidate_name
                            break
                elif "patch" in value:
                    for candidate_name in ("apply_patch", "patch"):
                        if candidate_name in by_name:
                            name = candidate_name
                            break

        tool = by_name.get(name)
        if tool is None:
            continue

        if str(tool.get("type", "function")) == "custom":
            custom_input = value.get("input", value.get("arguments", value))
            if isinstance(custom_input, dict) and name != "shell_command":
                custom_input = custom_input.get(
                    "command",
                    custom_input.get("cmd", custom_input.get("patch", json.dumps(custom_input))),
                )
            if isinstance(custom_input, dict):
                custom_input = json.dumps(custom_input, ensure_ascii=False)
            normalized_input = _normalize_custom_tool_input(name, str(custom_input))
            return {"type": "custom", "name": name, "arguments": normalized_input}

        arguments = value.get("arguments", value.get("input", value))
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except json.JSONDecodeError:
                arguments = {"input": arguments}
        if isinstance(arguments, dict):
            return {
                "type": "function",
                "name": name,
                "arguments": json.dumps(arguments, ensure_ascii=False, separators=(",", ":")),
            }

    # Priority 2: Check for raw patch text (*** Begin Patch ... *** End Patch)
    if "apply_patch" in by_name:
        patch_match = re.search(
            r"(\*\*\* Begin Patch.*?(?:\*\*\* End Patch(?:\r?\n)?|$))",
            text,
            re.DOTALL,
        )
        if patch_match:
            raw_patch = patch_match.group(1).strip()
            tool = by_name["apply_patch"]
            tool_type = str(tool.get("type", "custom"))
            normalized_patch = _normalize_custom_tool_input("apply_patch", raw_patch)
            if tool_type == "custom":
                return {"type": "custom", "name": "apply_patch", "arguments": normalized_patch}
            return {
                "type": "function",
                "name": "apply_patch",
                "arguments": json.dumps({"patch": normalized_patch}, ensure_ascii=False),
            }

    # Priority 3: Prose tool recommendations ("planner recommended <tool> with [input/content]: <text/json>")
    match = re.search(
        r"(?:planner recommended|tool|calling|execute|run)\s+([A-Za-z0-9._-]+)\s+"
        r"(?:with\s+(?:input|content|this content)\s*:?\s*)(.*)",
        text,
        re.IGNORECASE | re.DOTALL,
    )
    if match:
        name = match.group(1).strip()
        tool = by_name.get(name)
        if tool:
            raw_arg = match.group(2).strip()
            arg_val = None
            for candidate in _json_candidates(raw_arg):
                try:
                    arg_val = json.loads(candidate)
                    break
                except json.JSONDecodeError:
                    pass
            if arg_val is None:
                arg_val = raw_arg

            if str(tool.get("type", "function")) == "custom":
                raw_str = str(arg_val if isinstance(arg_val, str) else json.dumps(arg_val))
                norm = _normalize_custom_tool_input(name, raw_str)
                return {"type": "custom", "name": name, "arguments": norm}

            if not isinstance(arg_val, dict):
                arg_val = {"input": arg_val}
            return {
                "type": "function",
                "name": name,
                "arguments": json.dumps(arg_val, ensure_ascii=False, separators=(",", ":")),
            }

    return None


def _default_id(prefix: str) -> str:
    return f"{prefix}{uuid.uuid4().hex}"


def estimate_tokens(text: str) -> int:
    return 0 if not text else max(1, (len(text) + 3) // 4)


def build_responses_payload(
    text: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
    tools: Any,
    *,
    id_factory: Callable[[str], str] = _default_id,
    now: Callable[[], int] = lambda: int(time.time()),
) -> tuple[dict[str, Any], dict[str, Any]]:
    response_id = id_factory("resp_")
    call = extract_response_tool_call(text, tools)
    if call:
        call_id = id_factory("call_")
        if call["type"] == "custom":
            item: dict[str, Any] = {
                "type": "custom_tool_call",
                "id": id_factory("ctc_"),
                "call_id": call_id,
                "name": call["name"],
                "input": call["arguments"],
            }
        else:
            item = {
                "type": "function_call",
                "id": id_factory("fc_"),
                "call_id": call_id,
                "name": call["name"],
                "arguments": call["arguments"],
            }
        end_turn = False
    else:
        item = {
            "type": "message",
            "id": id_factory("msg_"),
            "role": "assistant",
            "content": [{"type": "output_text", "text": text, "annotations": []}],
        }
        end_turn = True
    usage = {
        "input_tokens": input_tokens,
        "input_tokens_details": {"cached_tokens": 0},
        "output_tokens": output_tokens,
        "output_tokens_details": {"reasoning_tokens": 0},
        "total_tokens": input_tokens + output_tokens,
    }
    response = {
        "id": response_id,
        "object": "response",
        "created_at": now(),
        "status": "completed",
        "error": None,
        "incomplete_details": None,
        "model": model,
        "output": [item],
        "usage": usage,
        "end_turn": end_turn,
    }
    return response, item


def build_chat_completions_payload(
    text: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
    tools: Any,
    *,
    reasoning: str = "",
    id_factory: Callable[[str], str] = _default_id,
    now: Callable[[], int] = lambda: int(time.time()),
) -> dict[str, Any]:
    normalized_tools = normalize_chat_completion_tools(tools)
    call = extract_response_tool_call(text, normalized_tools)
    message: dict[str, Any] = {"role": "assistant", "content": text}
    finish_reason = "stop"
    if call:
        message = {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": id_factory("call_"),
                    "type": "function",
                    "function": {
                        "name": call["name"],
                        "arguments": call["arguments"],
                    },
                }
            ],
        }
        finish_reason = "tool_calls"
    if reasoning:
        # DeepSeek's OpenAI-compatible extension is understood by OpenCode's
        # provider and renders as a collapsible reasoning/details section.
        message["reasoning_content"] = reasoning
    return {
        "id": id_factory("chatcmpl_"),
        "object": "chat.completion",
        "created": now(),
        "model": model,
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
        "usage": {
            "prompt_tokens": input_tokens,
            "completion_tokens": output_tokens,
            "completion_tokens_details": {
                "reasoning_tokens": estimate_tokens(reasoning),
            },
            "total_tokens": input_tokens + output_tokens,
        },
    }


def chat_completions_sse_chunks(response: dict[str, Any], include_usage: bool = False) -> list[str]:
    choice = response["choices"][0]
    message = choice["message"]
    common = {
        "id": response["id"],
        "object": "chat.completion.chunk",
        "created": response["created"],
        "model": response["model"],
    }
    chunks: list[dict[str, Any]] = [
        {**common, "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]}
    ]
    reasoning = message.get("reasoning_content")
    if isinstance(reasoning, str) and reasoning:
        chunks.append(
            {
                **common,
                "choices": [
                    {
                        "index": 0,
                        "delta": {"reasoning_content": reasoning},
                        "finish_reason": None,
                    }
                ],
            }
        )
    if message.get("tool_calls"):
        call = message["tool_calls"][0]
        chunks.append(
            {
                **common,
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": call["id"],
                                    "type": "function",
                                    "function": call["function"],
                                }
                            ]
                        },
                        "finish_reason": None,
                    }
                ],
            }
        )
    elif message.get("content") is not None:
        chunks.append(
            {
                **common,
                "choices": [
                    {"index": 0, "delta": {"content": message["content"]}, "finish_reason": None}
                ],
            }
        )
    chunks.append(
        {
            **common,
            "choices": [{"index": 0, "delta": {}, "finish_reason": choice["finish_reason"]}],
        }
    )
    if include_usage:
        chunks.append({**common, "choices": [], "usage": response["usage"]})
    serialized = [
        f"data: {json.dumps(chunk, ensure_ascii=False, separators=(',', ':'))}\n\n" for chunk in chunks
    ]
    serialized.append("data: [DONE]\n\n")
    return serialized


def responses_sse_chunks(response: dict[str, Any], item: dict[str, Any]) -> list[str]:
    created = {**response, "status": "in_progress", "output": []}
    item_started = dict(item)
    events: list[dict[str, Any]] = [{"type": "response.created", "response": created}]
    if item["type"] == "message":
        part = item["content"][0]
        item_started["content"] = []
        events.extend(
            [
                {"type": "response.output_item.added", "output_index": 0, "item": item_started},
                {
                    "type": "response.content_part.added",
                    "item_id": item["id"],
                    "output_index": 0,
                    "content_index": 0,
                    "part": {**part, "text": ""},
                },
                {
                    "type": "response.output_text.delta",
                    "item_id": item["id"],
                    "output_index": 0,
                    "content_index": 0,
                    "delta": part["text"],
                },
                {
                    "type": "response.output_text.done",
                    "item_id": item["id"],
                    "output_index": 0,
                    "content_index": 0,
                    "text": part["text"],
                },
                {
                    "type": "response.content_part.done",
                    "item_id": item["id"],
                    "output_index": 0,
                    "content_index": 0,
                    "part": part,
                },
            ]
        )
    else:
        if item["type"] == "function_call":
            item_started["arguments"] = ""
        else:
            item_started["input"] = ""
        events.append({"type": "response.output_item.added", "output_index": 0, "item": item_started})
    events.extend(
        [
            {"type": "response.output_item.done", "output_index": 0, "item": item},
            {"type": "response.completed", "response": response},
        ]
    )
    chunks = []
    for sequence_number, event in enumerate(events):
        sequenced = {**event, "sequence_number": sequence_number}
        chunks.append(
            f"event: {event['type']}\ndata: "
            f"{json.dumps(sequenced, ensure_ascii=False, separators=(',', ':'))}\n\n"
        )
    chunks.append("data: [DONE]\n\n")
    return chunks


def compact_responses_payload(text: str, turn_key: str | None = None) -> dict[str, Any]:
    item: dict[str, Any] = {
        "type": "compaction",
        "encrypted_content": f"{CODEX_SUMMARY_PREFIX}\n{text}",
    }
    if turn_key:
        item["internal_chat_message_metadata_passthrough"] = {"turn_id": turn_key}
    return {"output": [item]}


def protocol_error_body(error: Exception) -> dict[str, Any]:
    return {"error": {"message": str(error) or "Unexpected bridge error.", "type": "api_error"}}
