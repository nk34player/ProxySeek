"""Tests for authorized multi-account discovery and sticky routing."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any

import pytest

from proxyseek.accounts import AccountPool


class FakeAPI:
    def __init__(self, name: str) -> None:
        self.name = name
        self.created = 0
        self.chat_sessions: list[str] = []

    @property
    def cookies(self) -> dict[str, str]:
        return {"account": self.name}

    def create_chat_session(self) -> str:
        self.created += 1
        return f"{self.name}-session-{self.created}"

    def chat_completion(
        self, session_id: str, prompt: str, **kwargs: Any
    ) -> Generator[dict[str, Any], None, None]:
        self.chat_sessions.append(session_id)
        yield {"type": "text", "content": self.name, "finish_reason": "stop"}

    def upload_file(self, file_path: str) -> dict[str, Any]:
        return {"id": f"{self.name}-file", "status": "PENDING"}

    def fetch_file_status(self, file_ids: list[str]) -> list[dict[str, Any]]:
        return [{"id": file_id, "status": "SUCCESS"} for file_id in file_ids]


def _pool() -> tuple[AccountPool, FakeAPI, FakeAPI]:
    first = FakeAPI("first")
    second = FakeAPI("second")
    pool = AccountPool([("first", first), ("second", second)])  # type: ignore[list-item]
    return pool, first, second


def test_new_sessions_round_robin_and_stay_sticky() -> None:
    pool, first, second = _pool()
    first_session = pool.create_chat_session()
    second_session = pool.create_chat_session()

    assert first_session.startswith("first-")
    assert second_session.startswith("second-")
    assert list(pool.chat_completion(first_session, "one"))[0]["content"] == "first"
    assert list(pool.chat_completion(second_session, "two"))[0]["content"] == "second"
    assert first.chat_sessions == [first_session]
    assert second.chat_sessions == [second_session]


def test_persisted_session_lease_restores_to_original_account() -> None:
    pool, first, second = _pool()
    session_id = pool.create_chat_session()

    assert pool.session_account_id(session_id) == "first"

    restarted_pool = AccountPool([("first", first), ("second", second)])  # type: ignore[list-item]
    assert restarted_pool.restore_chat_session(session_id, "first") is True
    assert list(restarted_pool.chat_completion(session_id, "continued"))[0]["content"] == "first"
    assert first.chat_sessions == [session_id]


def test_persisted_session_lease_rejects_missing_account() -> None:
    pool, _, _ = _pool()

    assert pool.restore_chat_session("old-session", "removed-account") is False


def test_file_can_move_only_a_new_conversation_to_owning_account() -> None:
    pool, first, second = _pool()
    session_id = pool.create_chat_session()
    record = pool.upload_file("unused")
    assert record["id"] == "second-file"

    chunks = list(pool.chat_completion(session_id, "inspect", file_ids=["second-file"]))
    assert chunks[0]["content"] == "second"
    assert second.chat_sessions == ["second-session-1"]

    other_record = pool.upload_file("unused")
    assert other_record["id"] == "first-file"

    with pytest.raises(ValueError, match="cannot move"):
        list(
            pool.chat_completion(
                session_id,
                "again",
                parent_message_id="message-1",
                file_ids=["first-file"],
            )
        )


def test_unknown_files_are_rejected() -> None:
    pool, _, _ = _pool()
    session_id = pool.create_chat_session()
    with pytest.raises(ValueError, match="not registered"):
        list(pool.chat_completion(session_id, "inspect", file_ids=["missing-file"]))
