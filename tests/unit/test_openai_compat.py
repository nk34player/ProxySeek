"""Unit tests for the Codex/OpenAI Responses compatibility layer."""

from __future__ import annotations

import json
from collections.abc import Generator
from typing import Any

import pytest
from fastapi.responses import StreamingResponse

from proxyseek.server.openai_compat.app import compact_response, create_app, create_response
from proxyseek.server.openai_compat.protocol import (
    CODEX_SUMMARY_PREFIX,
    build_responses_payload,
    extract_response_tool_call,
    flatten_response_tools,
    responses_planner_prompt,
)


class FakeManager:
    def __init__(self, reply: str = "done") -> None:
        self.reply = reply
        self.prompts: list[str] = []

    def create_session(self) -> object:
        return object()

    def send_message(
        self,
        session: object,
        prompt: str,
        thinking_enabled: bool,
        search_enabled: bool,
        file_ids: list[str] | None = None,
    ) -> Generator[dict[str, Any], None, None]:
        self.prompts.append(prompt)
        yield {"type": "text", "content": self.reply, "finish_reason": "stop"}


FUNCTION_TOOL = {
    "type": "function",
    "name": "shell_command",
    "description": "Run a command",
    "parameters": {"type": "object"},
}
CUSTOM_TOOL = {"type": "custom", "name": "apply_patch", "description": "Patch files"}


def test_app_exposes_required_routes() -> None:
    paths = {route.path for route in create_app().routes}
    assert {"/v1/models", "/v1/responses", "/v1/responses/compact"} <= paths


def test_namespace_tools_are_flattened() -> None:
    tools = [{"type": "namespace", "name": "multi", "tools": [{"type": "function", "name": "wait"}]}]
    assert flatten_response_tools(tools)[0]["name"] == "multi.wait"


def test_planner_prompt_preserves_tool_result_continuation() -> None:
    body = {
        "instructions": "<cwd>C:\\repo</cwd>",
        "tools": [FUNCTION_TOOL],
        "input": [
            {"type": "message", "role": "user", "content": "inspect it"},
            {"type": "function_call", "name": "shell_command", "arguments": "{}"},
            {"type": "function_call_output", "output": "Exit code: 0\nOK"},
        ],
    }
    prompt = responses_planner_prompt(body)
    assert "shell_command" in prompt
    assert "Exit code: 0\nOK" in prompt
    assert "C:\\repo" in prompt


def test_extracts_function_and_custom_tool_calls() -> None:
    function_call = extract_response_tool_call(
        '```json\n{"tool":"shell_command","arguments":{"command":"pwd"}}\n```',
        [FUNCTION_TOOL],
    )
    assert function_call is not None
    assert function_call["type"] == "function"
    assert json.loads(function_call["arguments"]) == {"command": "pwd"}

    custom_call = extract_response_tool_call(
        '{"tool":"apply_patch","input":"*** Begin Patch\\n*** End Patch\\n"}',
        [CUSTOM_TOOL],
    )
    assert custom_call == {
        "type": "custom",
        "name": "apply_patch",
        "arguments": "*** Begin Patch\n*** End Patch\n",
    }

    double_escaped_custom_call = extract_response_tool_call(
        r'{"tool":"apply_patch","input":"*** Begin Patch\\n*** Add File: probe.txt\\n+ok\\n*** End Patch"}',
        [CUSTOM_TOOL],
    )
    assert double_escaped_custom_call == {
        "type": "custom",
        "name": "apply_patch",
        "arguments": "*** Begin Patch\n*** Add File: probe.txt\n+ok\n*** End Patch",
    }

    doubled_separator = (chr(92) * 2) + "n"
    doubly_escaped_patch = doubled_separator.join(
        ["*** Begin Patch", "*** Add File: probe.txt", "+ok", "*** End Patch"]
    )
    doubly_escaped_custom_call = extract_response_tool_call(
        json.dumps({"tool": "apply_patch", "input": doubly_escaped_patch}),
        [CUSTOM_TOOL],
    )
    assert doubly_escaped_custom_call == {
        "type": "custom",
        "name": "apply_patch",
        "arguments": "*** Begin Patch\n*** Add File: probe.txt\n+ok\n*** End Patch",
    }

    planner_prose_call = extract_response_tool_call(
        'The planner recommended shell_command with input '
        '{"command":"git branch node-gui","workdir":"C:\\\\repo"}',
        [FUNCTION_TOOL],
    )
    assert planner_prose_call is not None
    assert planner_prose_call["name"] == "shell_command"
    assert json.loads(planner_prose_call["arguments"])["command"] == "git branch node-gui"

    patch_prose_call = extract_response_tool_call(
        "The planner recommended apply_patch with this content:\n"
        "*** Begin Patch\n+import react\n*** End Patch",
        [CUSTOM_TOOL],
    )
    assert patch_prose_call is not None
    assert patch_prose_call["name"] == "apply_patch"
    assert patch_prose_call["arguments"] == "*** Begin Patch\n+import react\n*** End Patch"


def test_non_streaming_text_response() -> None:
    manager = FakeManager("hello")
    result = create_response(
        {"model": "deepseek-chat", "input": "hi", "stream": False},
        manager=manager,  # type: ignore[arg-type]
    )
    assert result["output"][0]["content"][0]["text"] == "hello"
    assert result["end_turn"] is True


def test_function_response_uses_json_arguments() -> None:
    manager = FakeManager('{"tool":"shell_command","arguments":{"command":"Get-Location"}}')
    result = create_response(
        {"model": "deepseek-chat", "input": "inspect", "tools": [FUNCTION_TOOL]},
        manager=manager,  # type: ignore[arg-type]
    )
    item = result["output"][0]
    assert item["type"] == "function_call"
    assert json.loads(item["arguments"]) == {"command": "Get-Location"}
    assert result["end_turn"] is False


def test_custom_response_uses_string_input() -> None:
    manager = FakeManager('{"tool":"apply_patch","input":"*** Begin Patch\\n*** End Patch\\n"}')
    result = create_response(
        {"model": "deepseek-chat", "input": "edit", "tools": [CUSTOM_TOOL]},
        manager=manager,  # type: ignore[arg-type]
    )
    item = result["output"][0]
    assert item["type"] == "custom_tool_call"
    assert item["input"].startswith("*** Begin Patch")


@pytest.mark.asyncio
async def test_text_stream_has_codex_event_order_and_done_marker() -> None:
    response = create_response(
        {"model": "deepseek-chat", "input": "hi", "stream": True},
        manager=FakeManager("hello"),  # type: ignore[arg-type]
    )
    assert isinstance(response, StreamingResponse)
    raw_chunks = [chunk async for chunk in response.body_iterator]
    text = "".join(chunk.decode() if isinstance(chunk, bytes) else chunk for chunk in raw_chunks)
    event_names = [line.removeprefix("event: ") for line in text.splitlines() if line.startswith("event: ")]
    assert event_names == [
        "response.created",
        "response.output_item.added",
        "response.content_part.added",
        "response.output_text.delta",
        "response.output_text.done",
        "response.content_part.done",
        "response.output_item.done",
        "response.completed",
    ]
    assert text.endswith("data: [DONE]\n\n")


def test_compaction_returns_handoff_item() -> None:
    result = compact_response(
        {"model": "deepseek-chat", "input": "long transcript"},
        manager=FakeManager("dense checkpoint"),  # type: ignore[arg-type]
    )
    item = result["output"][0]
    assert item["type"] == "compaction"
    assert item["encrypted_content"].startswith(CODEX_SUMMARY_PREFIX)
    assert item["encrypted_content"].endswith("dense checkpoint")


def test_payload_has_complete_usage_shape() -> None:
    response, _ = build_responses_payload(
        "ok", "deepseek-chat", 2, 1, [], id_factory=lambda prefix: f"{prefix}test", now=lambda: 1
    )
    assert response["usage"]["total_tokens"] == 3
    assert response["usage"]["input_tokens_details"] == {"cached_tokens": 0}
