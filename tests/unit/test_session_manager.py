"""Unit tests for proxyseek.server.session_manager - no network needed.

Uses a minimal fake in place of DeepSeekAPI (matching only the four methods
SessionManager actually calls: create_chat_session, upload_file,
fetch_file_status, chat_completion) instead of importing the real
DeepSeekAPI, since constructing a real one requires a valid cookies path /
auth token and would make these "unit" tests secretly depend on filesystem
state.
"""

from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException

from proxyseek.server.session_manager import SessionManager
from proxyseek.server.openai_compat.protocol import codex_conversation_key


class FakeDeepSeekAPI:
    """Stands in for DeepSeekAPI: same method surface SessionManager calls,
    scripted responses instead of real network calls."""

    def __init__(self) -> None:
        self.created_session_ids = iter(f"session-{i}" for i in range(1, 1000))
        self.create_calls = 0
        self.chat_completion_calls: list[dict[str, Any]] = []
        self.next_chunks: list[dict[str, Any]] = []

    def create_chat_session(self) -> str:
        self.create_calls += 1
        return next(self.created_session_ids)

    def upload_file(self, file_path: str) -> dict[str, Any]:
        return {"id": "file-abc", "status": "PENDING", "file_name": "x.txt", "file_size": 3}

    def fetch_file_status(self, file_ids: list[str]) -> list[dict[str, Any]]:
        return [{"id": fid, "status": "SUCCESS"} for fid in file_ids]

    def chat_completion(
        self,
        chat_session_id: str,
        prompt: str,
        parent_message_id: str | None = None,
        thinking_enabled: bool = True,
        search_enabled: bool = False,
        file_ids: list[str] | None = None,
    ) -> Generator[dict[str, Any], None, None]:
        self.chat_completion_calls.append(
            {
                "chat_session_id": chat_session_id,
                "prompt": prompt,
                "parent_message_id": parent_message_id,
                "file_ids": file_ids,
            }
        )
        yield from self.next_chunks


def _manager(
    state_path: Path | None = None,
    legacy_state_path: Path | None = None,
) -> tuple[SessionManager, FakeDeepSeekAPI]:
    fake_api = FakeDeepSeekAPI()
    return (
        SessionManager(
            fake_api,
            state_path=state_path,
            legacy_state_path=legacy_state_path,
        ),
        fake_api,
    )  # type: ignore[arg-type]


def test_create_and_get_session_round_trip() -> None:
    manager, _ = _manager()
    session = manager.create_session()
    fetched = manager.get_session(session.deepseek_session_id)
    assert fetched is session


def test_get_or_create_session_reuses_conversation_assignment() -> None:
    manager, _ = _manager()

    first = manager.get_or_create_session("codex:thread-1")
    second = manager.get_or_create_session("codex:thread-1")
    other = manager.get_or_create_session("codex:thread-2")

    assert second is first
    assert other is not first
    assert manager.session_count() == 2


def test_concurrent_opencode_requests_create_only_one_chat() -> None:
    manager, fake_api = _manager()

    with ThreadPoolExecutor(max_workers=8) as executor:
        sessions = list(
            executor.map(
                manager.get_or_create_session,
                ["chat-completion:opencode-thread-1"] * 32,
            )
        )

    assert fake_api.create_calls == 1
    assert all(session is sessions[0] for session in sessions)


def test_conversation_assignment_survives_restart(tmp_path: Path) -> None:
    state_path = tmp_path / "chat_sessions.json"
    first_manager, first_api = _manager(state_path)
    first_session = first_manager.get_or_create_session("response:codex-thread-1")
    first_api.next_chunks = [
        {"type": "meta", "parent_message_id": "message-42"},
        {"type": "text", "content": "first", "finish_reason": "stop"},
    ]
    list(first_manager.send_message(first_session, "hello", True, False))

    restarted_manager, restarted_api = _manager(state_path)
    restored = restarted_manager.get_or_create_session("response:codex-thread-1")

    assert restarted_api.create_calls == 0
    assert restored.deepseek_session_id == first_session.deepseek_session_id
    assert restored.parent_message_id == "message-42"

    restarted_api.next_chunks = [{"type": "text", "content": "continued", "finish_reason": "stop"}]
    list(restarted_manager.send_message(restored, "continue", True, False))
    assert restarted_api.chat_completion_calls[0]["chat_session_id"] == first_session.deepseek_session_id
    assert restarted_api.chat_completion_calls[0]["parent_message_id"] == "message-42"


def test_chat_completion_assignment_survives_restart(tmp_path: Path) -> None:
    state_path = tmp_path / "chat_sessions.json"
    first_manager, _ = _manager(state_path)
    first_session = first_manager.get_or_create_session("chat-completion:opencode-thread-1")

    restarted_manager, restarted_api = _manager(state_path)
    restored = restarted_manager.get_or_create_session("chat-completion:opencode-thread-1")

    assert restarted_api.create_calls == 0
    assert restored.deepseek_session_id == first_session.deepseek_session_id


def test_legacy_codex_sessions_file_is_migrated(tmp_path: Path) -> None:
    legacy_state_path = tmp_path / "codex_sessions.json"
    state_path = tmp_path / "chat_sessions.json"
    first_manager, _ = _manager(legacy_state_path)
    first_session = first_manager.get_or_create_session("response:codex-thread-1")

    assert legacy_state_path.is_file()
    assert not state_path.exists()

    migrated_manager, migrated_api = _manager(state_path, legacy_state_path)
    restored = migrated_manager.get_or_create_session("response:codex-thread-1")

    assert migrated_api.create_calls == 0
    assert restored.deepseek_session_id == first_session.deepseek_session_id
    assert state_path.is_file()

    restarted_manager, restarted_api = _manager(state_path)
    restarted = restarted_manager.get_or_create_session("response:codex-thread-1")
    assert restarted_api.create_calls == 0
    assert restarted.deepseek_session_id == first_session.deepseek_session_id


def test_opencode_raw_session_id_is_not_written_to_persistent_state(tmp_path: Path) -> None:
    state_path = tmp_path / "client_sessions.json"
    raw_session_id = "opencode-private-session-id"
    opaque_key = codex_conversation_key(
        {"model": "gpt-5.5", "messages": [{"role": "user", "content": "hello"}]},
        request_headers={"x-session-affinity": raw_session_id},
    )
    assert opaque_key is not None

    manager, _ = _manager(state_path)
    session = manager.get_or_create_session(f"chat-completion:{opaque_key}")
    persisted_text = state_path.read_text(encoding="utf-8")

    assert raw_session_id not in persisted_text

    restarted_manager, restarted_api = _manager(state_path)
    restored = restarted_manager.get_or_create_session(f"chat-completion:{opaque_key}")
    assert restarted_api.create_calls == 0
    assert restored.deepseek_session_id == session.deepseek_session_id


def test_deleted_conversation_assignment_stays_deleted_after_restart(tmp_path: Path) -> None:
    state_path = tmp_path / "chat_sessions.json"
    manager, _ = _manager(state_path)
    session = manager.get_or_create_session("response:codex-thread-1")
    manager.delete_session(session.deepseek_session_id)

    restarted_manager, restarted_api = _manager(state_path)
    replacement = restarted_manager.get_or_create_session("response:codex-thread-1")

    assert restarted_api.create_calls == 1
    assert replacement.parent_message_id is None


def test_corrupt_persisted_state_is_ignored(tmp_path: Path) -> None:
    state_path = tmp_path / "chat_sessions.json"
    state_path.write_text("not json", encoding="utf-8")

    manager, fake_api = _manager(state_path)
    manager.get_or_create_session("response:codex-thread-1")

    assert fake_api.create_calls == 1


def test_non_object_persisted_state_is_ignored(tmp_path: Path) -> None:
    state_path = tmp_path / "chat_sessions.json"
    state_path.write_text("[]", encoding="utf-8")

    manager, fake_api = _manager(state_path)
    manager.get_or_create_session("response:codex-thread-1")

    assert fake_api.create_calls == 1


def test_get_missing_session_raises_404() -> None:
    manager, _ = _manager()
    with pytest.raises(HTTPException) as exc_info:
        manager.get_session("does-not-exist")
    assert exc_info.value.status_code == 404


def test_list_sessions_reflects_message_count() -> None:
    manager, fake_api = _manager()
    session = manager.create_session()
    fake_api.next_chunks = [{"type": "text", "content": "hi", "finish_reason": "stop"}]
    list(manager.send_message(session, "hello", True, False))

    infos = manager.list_sessions()
    assert len(infos) == 1
    # one user message + one assistant message appended by send_message
    assert infos[0].message_count == 2


def test_delete_session_removes_it() -> None:
    manager, _ = _manager()
    session = manager.create_session()
    manager.delete_session(session.deepseek_session_id)
    with pytest.raises(HTTPException):
        manager.get_session(session.deepseek_session_id)


def test_delete_session_removes_conversation_assignment() -> None:
    manager, _ = _manager()
    first = manager.get_or_create_session("codex:thread-1")

    manager.delete_session(first.deepseek_session_id)
    replacement = manager.get_or_create_session("codex:thread-1")

    assert replacement.deepseek_session_id != first.deepseek_session_id


def test_delete_missing_session_raises_404() -> None:
    manager, _ = _manager()
    with pytest.raises(HTTPException) as exc_info:
        manager.delete_session("nope")
    assert exc_info.value.status_code == 404


def test_send_message_appends_user_then_assistant_history() -> None:
    manager, fake_api = _manager()
    session = manager.create_session()
    fake_api.next_chunks = [
        {"type": "meta", "parent_message_id": "msg-2"},
        {"type": "text", "content": "Hello ", "finish_reason": None},
        {"type": "text", "content": "world", "finish_reason": "stop"},
    ]

    chunks = list(manager.send_message(session, "hi there", True, False))

    assert len(chunks) == 3
    assert session.parent_message_id == "msg-2"
    assert len(session.history) == 2
    assert session.history[0].role == "user"
    assert session.history[0].content == "hi there"
    assert session.history[1].role == "assistant"
    assert session.history[1].content == "Hello world"


def test_send_message_saves_partial_history_on_stream_error() -> None:
    """Regression case explicitly called out in session_manager.py's
    docstring: history must be saved even if the stream is cut off by an
    exception mid-way (the `finally` block)."""

    def failing_chat_completion(*args: Any, **kwargs: Any) -> Generator[dict[str, Any], None, None]:
        yield {"type": "text", "content": "partial", "finish_reason": None}
        raise RuntimeError("connection dropped")

    manager, fake_api = _manager()
    fake_api.chat_completion = failing_chat_completion  # type: ignore[method-assign]
    session = manager.create_session()

    with pytest.raises(RuntimeError):
        list(manager.send_message(session, "hi", True, False))

    assert len(session.history) == 2
    assert session.history[1].role == "assistant"
    assert session.history[1].content == "partial"


def test_send_message_passes_file_ids_through() -> None:
    manager, fake_api = _manager()
    session = manager.create_session()
    fake_api.next_chunks = [{"type": "text", "content": "ok", "finish_reason": "stop"}]

    list(manager.send_message(session, "hi", True, False, file_ids=["file-1", "file-2"]))

    assert fake_api.chat_completion_calls[0]["file_ids"] == ["file-1", "file-2"]


def test_upload_file_and_fetch_file_status_delegate_to_api() -> None:
    manager, _ = _manager()
    record = manager.upload_file("/tmp/whatever.txt")
    assert record["id"] == "file-abc"

    statuses = manager.fetch_file_status(["file-abc"])
    assert statuses == [{"id": "file-abc", "status": "SUCCESS"}]
