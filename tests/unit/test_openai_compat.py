"""Unit tests for the Codex/OpenAI Responses compatibility layer."""

from __future__ import annotations

import json
from collections.abc import Generator
from typing import Any

import pytest
from fastapi import Request
from fastapi.responses import StreamingResponse

from proxyseek.server.openai_compat.app import (
    compact_response,
    create_app,
    create_chat_completion,
    create_response,
)
from proxyseek.server.openai_compat.protocol import (
    CODEX_SUMMARY_PREFIX,
    chat_completions_planner_prompt,
    build_responses_payload,
    codex_conversation_key,
    extract_response_tool_call,
    flatten_response_tools,
    responses_planner_prompt,
)


class FakeManager:
    def __init__(self, reply: str = "done", thinking: str = "") -> None:
        self.reply = reply
        self.thinking = thinking
        self.prompts: list[str] = []
        self.thinking_enabled_values: list[bool] = []
        self.created_sessions: list[object] = []
        self.conversation_sessions: dict[str, object] = {}

    def create_session(self) -> object:
        session = object()
        self.created_sessions.append(session)
        return session

    def get_or_create_session(self, conversation_key: str | None) -> object:
        if not conversation_key:
            return self.create_session()
        if conversation_key not in self.conversation_sessions:
            self.conversation_sessions[conversation_key] = self.create_session()
        return self.conversation_sessions[conversation_key]

    def send_message(
        self,
        session: object,
        prompt: str,
        thinking_enabled: bool,
        search_enabled: bool,
        file_ids: list[str] | None = None,
    ) -> Generator[dict[str, Any], None, None]:
        self.prompts.append(prompt)
        self.thinking_enabled_values.append(thinking_enabled)
        if self.thinking:
            yield {"type": "thinking", "content": self.thinking, "finish_reason": None}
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
    assert {
        "/v1/models",
        "/v1/responses",
        "/v1/responses/compact",
        "/v1/chat/completions",
    } <= paths


def test_chat_completions_prompt_preserves_opencode_messages_tools_and_results() -> None:
    body = {
        "model": "gpt-5.5",
        "messages": [
            {"role": "system", "content": "Follow the repository rules."},
            {"role": "user", "content": "Inspect the project."},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "shell_command", "arguments": '{"command":"pwd"}'},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": "/repo"},
        ],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "shell_command",
                    "description": "Run a command",
                    "parameters": {"type": "object", "properties": {"command": {"type": "string"}}},
                },
            }
        ],
    }

    prompt = chat_completions_planner_prompt(body, code_root="/repo")

    assert "Follow the repository rules." in prompt
    assert "Inspect the project." in prompt
    assert "shell_command" in prompt
    assert '{"command":"pwd"}' in prompt
    assert "/repo" in prompt


def test_non_streaming_chat_completion_text_response() -> None:
    manager = FakeManager("hello")
    result = create_chat_completion(
        {
            "model": "gpt-5.5",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": False,
        },
        manager=manager,  # type: ignore[arg-type]
    )

    assert result["object"] == "chat.completion"
    assert result["model"] == "gpt-5.5"
    assert result["choices"] == [
        {
            "index": 0,
            "message": {"role": "assistant", "content": "hello"},
            "finish_reason": "stop",
        }
    ]
    assert result["usage"]["total_tokens"] >= 2


def test_non_streaming_chat_completion_exposes_deepseek_reasoning() -> None:
    manager = FakeManager("final answer", thinking="Inspecting the repository...")

    result = create_chat_completion(
        {
            "model": "gpt-5.5",
            "messages": [{"role": "user", "content": "inspect"}],
            "stream": False,
        },
        manager=manager,  # type: ignore[arg-type]
    )

    message = result["choices"][0]["message"]
    assert message["reasoning_content"] == "Inspecting the repository..."
    assert message["content"] == "final answer"
    assert result["usage"]["completion_tokens_details"]["reasoning_tokens"] > 0
    assert manager.thinking_enabled_values == [True]


def test_non_streaming_chat_completion_returns_function_tool_call() -> None:
    manager = FakeManager('{"tool":"shell_command","arguments":{"command":"pwd"}}')
    result = create_chat_completion(
        {
            "model": "gpt-5.5",
            "messages": [{"role": "user", "content": "inspect"}],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "shell_command",
                        "description": "Run a command",
                        "parameters": {"type": "object"},
                    },
                }
            ],
        },
        manager=manager,  # type: ignore[arg-type]
    )

    choice = result["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    tool_call = choice["message"]["tool_calls"][0]
    assert tool_call["type"] == "function"
    assert tool_call["function"]["name"] == "shell_command"
    assert json.loads(tool_call["function"]["arguments"]) == {"command": "pwd"}


@pytest.mark.asyncio
async def test_streaming_chat_completion_has_openai_chunks_and_done_marker() -> None:
    response = create_chat_completion(
        {
            "model": "gpt-5.5",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": True,
        },
        manager=FakeManager("hello"),  # type: ignore[arg-type]
    )
    assert isinstance(response, StreamingResponse)
    raw_chunks = [chunk async for chunk in response.body_iterator]
    text = "".join(chunk.decode() if isinstance(chunk, bytes) else chunk for chunk in raw_chunks)
    payloads = [
        json.loads(line.removeprefix("data: "))
        for line in text.splitlines()
        if line.startswith("data: ") and line != "data: [DONE]"
    ]

    assert payloads[0]["object"] == "chat.completion.chunk"
    assert payloads[0]["choices"][0]["delta"] == {"role": "assistant"}
    assert any(payload["choices"][0]["delta"].get("content") == "hello" for payload in payloads)
    assert payloads[-1]["choices"][0]["finish_reason"] == "stop"
    assert text.endswith("data: [DONE]\n\n")


@pytest.mark.asyncio
async def test_streaming_chat_completion_exposes_reasoning_delta() -> None:
    response = create_chat_completion(
        {
            "model": "gpt-5.5",
            "messages": [{"role": "user", "content": "inspect"}],
            "stream": True,
        },
        manager=FakeManager("done", thinking="Checking files..."),  # type: ignore[arg-type]
    )
    assert isinstance(response, StreamingResponse)
    raw_chunks = [chunk async for chunk in response.body_iterator]
    text = "".join(chunk.decode() if isinstance(chunk, bytes) else chunk for chunk in raw_chunks)
    payloads = [
        json.loads(line.removeprefix("data: "))
        for line in text.splitlines()
        if line.startswith("data: ") and line != "data: [DONE]"
    ]

    reasoning_deltas = [
        payload["choices"][0]["delta"].get("reasoning_content")
        for payload in payloads
        if payload.get("choices")
    ]
    assert "Checking files..." in reasoning_deltas
    assert any(payload["choices"][0]["delta"].get("content") == "done" for payload in payloads)


def test_chat_completions_reuse_and_isolate_opencode_sessions() -> None:
    manager = FakeManager("ok")
    body = {
        "model": "gpt-5.5",
        "messages": [{"role": "user", "content": "first"}],
    }

    create_chat_completion(
        body,
        manager=manager,  # type: ignore[arg-type]
        request_headers={"x-session-id": "opencode-session-1"},
    )
    create_chat_completion(
        {**body, "messages": [{"role": "user", "content": "continued"}]},
        manager=manager,  # type: ignore[arg-type]
        request_headers={"x-session-id": "opencode-session-1"},
    )
    create_chat_completion(
        body,
        manager=manager,  # type: ignore[arg-type]
        request_headers={"x-session-id": "opencode-session-2"},
    )

    assert len(manager.created_sessions) == 2
    assert all(key.startswith("chat-completion:") for key in manager.conversation_sessions)


def test_codex_and_opencode_sessions_are_separate_with_the_same_identity() -> None:
    manager = FakeManager("ok")

    create_response(
        {
            "model": "gpt-5.5",
            "conversation": "same-client-identity",
            "input": "Codex request",
        },
        manager=manager,  # type: ignore[arg-type]
    )
    create_chat_completion(
        {
            "model": "gpt-5.5",
            "conversation": "same-client-identity",
            "messages": [{"role": "user", "content": "OpenCode request"}],
        },
        manager=manager,  # type: ignore[arg-type]
    )

    keys = list(manager.conversation_sessions)
    assert len(manager.created_sessions) == 2
    assert len(keys) == 2
    assert any(key.startswith("response:") for key in keys)
    assert any(key.startswith("chat-completion:") for key in keys)
    assert keys[0].split(":", 1)[1] == keys[1].split(":", 1)[1]


def test_chat_completions_reuse_opencode_session_affinity_header() -> None:
    manager = FakeManager("ok")
    first = {"model": "gpt-5.5", "messages": [{"role": "user", "content": "first"}]}
    second = {"model": "gpt-5.5", "messages": [{"role": "user", "content": "continued"}]}

    create_chat_completion(
        first,
        manager=manager,  # type: ignore[arg-type]
        request_headers={"x-session-affinity": "opencode-persistent-session"},
    )
    create_chat_completion(
        second,
        manager=manager,  # type: ignore[arg-type]
        request_headers={"x-session-affinity": "opencode-persistent-session"},
    )

    assert len(manager.created_sessions) == 1


def test_opencode_session_identity_is_hashed_before_storage() -> None:
    raw_session_id = "opencode-private-session-id"

    key = codex_conversation_key(
        {"model": "gpt-5.5", "messages": [{"role": "user", "content": "hello"}]},
        request_headers={"X-Session-Id": raw_session_id},
    )

    assert key is not None
    assert raw_session_id not in key
    assert key.startswith("codex_")
    digest = key.removeprefix("codex_")
    assert len(digest) == 64
    assert all(character in "0123456789abcdef" for character in digest)


def test_chat_completions_route_forwards_opencode_session_header() -> None:
    manager = FakeManager("ok")
    route = next(route for route in create_app().routes if route.path == "/v1/chat/completions")
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/v1/chat/completions",
            "headers": [(b"x-session-id", b"opencode-session-123")],
            "query_string": b"",
        }
    )
    first = {"model": "gpt-5.5", "messages": [{"role": "user", "content": "first"}]}
    second = {"model": "gpt-5.5", "messages": [{"role": "user", "content": "second"}]}

    route.endpoint(first, request, manager)
    route.endpoint(second, request, manager)

    assert len(manager.created_sessions) == 1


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


def test_conversation_key_prefers_codex_thread_id() -> None:
    first = {
        "instructions": "<cwd>/repo</cwd>",
        "client_metadata": {"thread_id": "thread-123", "turn_id": "turn-1"},
        "input": "first request",
    }
    continuation = {
        "instructions": "<cwd>/repo</cwd>",
        "client_metadata": {"thread_id": "thread-123", "turn_id": "turn-2"},
        "input": "different request payload",
    }

    assert codex_conversation_key(first) == codex_conversation_key(continuation)


def test_conversation_key_falls_back_to_workspace_and_first_user_message() -> None:
    first = {
        "instructions": "<cwd>/repo</cwd>",
        "input": [{"type": "message", "role": "user", "content": "fix it"}],
    }
    continuation = {
        "instructions": "<cwd>/repo</cwd>",
        "input": [
            {"type": "message", "role": "user", "content": "fix it"},
            {"type": "function_call_output", "output": "done"},
        ],
    }

    assert codex_conversation_key(first) == codex_conversation_key(continuation)


def test_conversation_key_uses_codex_session_header_across_server_restart() -> None:
    """Codex keeps its task id in the session_id request header.

    The body-level prompt cache key and input can change when the local
    Responses server reconnects.  Those transient values must not create a
    second DeepSeek chat for the same still-open Codex task.
    """
    before_restart = {
        "instructions": "<cwd>/repo</cwd>",
        "prompt_cache_key": "connection-before-restart",
        "input": [{"type": "message", "role": "user", "content": "fix it"}],
    }
    after_restart = {
        "instructions": "<cwd>/repo</cwd>",
        "prompt_cache_key": "connection-after-restart",
        "input": [{"type": "function_call_output", "output": "inspection complete"}],
    }
    request_headers = {"session_id": "codex-task-123"}

    assert codex_conversation_key(
        before_restart, request_headers=request_headers
    ) == codex_conversation_key(after_restart, request_headers=request_headers)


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


def test_responses_reuse_one_deepseek_chat_for_one_codex_conversation() -> None:
    manager = FakeManager("ok")
    first = {
        "model": "deepseek-chat",
        "instructions": "<cwd>/repo</cwd>",
        "client_metadata": {"thread_id": "thread-123", "turn_id": "turn-1"},
        "input": [{"type": "message", "role": "user", "content": "fix it"}],
    }
    continuation = {
        **first,
        "client_metadata": {"thread_id": "thread-123", "turn_id": "turn-2"},
        "input": [
            {"type": "message", "role": "user", "content": "fix it"},
            {"type": "function_call_output", "output": "inspection complete"},
        ],
    }

    create_response(first, manager=manager)  # type: ignore[arg-type]
    create_response(continuation, manager=manager)  # type: ignore[arg-type]

    assert len(manager.created_sessions) == 1


def test_responses_route_forwards_codex_session_header() -> None:
    manager = FakeManager("ok")
    app = create_app()
    route = next(route for route in app.routes if route.path == "/v1/responses")
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/v1/responses",
            "headers": [(b"session_id", b"codex-task-123")],
            "query_string": b"",
        }
    )
    before_restart = {
        "model": "deepseek-chat",
        "instructions": "<cwd>/repo</cwd>",
        "prompt_cache_key": "connection-before-restart",
        "input": [{"type": "message", "role": "user", "content": "fix it"}],
    }
    after_restart = {
        "model": "deepseek-chat",
        "instructions": "<cwd>/repo</cwd>",
        "prompt_cache_key": "connection-after-restart",
        "input": [{"type": "function_call_output", "output": "inspection complete"}],
    }

    first = route.endpoint(before_restart, request, manager)
    second = route.endpoint(after_restart, request, manager)

    assert first["object"] == "response"
    assert second["object"] == "response"
    assert len(manager.created_sessions) == 1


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
