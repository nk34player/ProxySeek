"""In-memory chat session state on top of DeepSeekAPI.

ChatSession/SessionManager moved 1:1 out of old/example.py. Locking
semantics are unchanged: SessionManager._global_lock guards the sessions
dict itself, while each ChatSession.lock serializes concurrent
send_message() calls against *that* session (DeepSeek threads messages via
parent_message_id, so two concurrent requests into the same session would
race on which message becomes the parent of the next one). DeepSeekAPI is
itself thread-safe (see client/transport.py Transport.lock) - this class
only protects its own dict and per-session history from concurrent HTTP
requests, it does not rely on the lower layer also doing so.

Client conversation assignments can optionally be persisted to a small JSON
state file. Only opaque conversation keys, DeepSeek session/message IDs, and
the owning account ID are stored; prompts and response content are not. This
allows restarted Codex and OpenCode clients to continue the same service-side
conversation.
"""

import json
import logging
import threading
import time
from collections.abc import Generator
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from proxyseek.accounts import AccountPool
from proxyseek.client.api import DeepSeekAPI
from proxyseek.server.schemas import ChatMessage, SessionInfo

logger = logging.getLogger(__name__)


class ChatSession:
    """Local state for one chat session: the DeepSeek-side id,
    parent_message_id for threading, and display history."""

    def __init__(
        self,
        deepseek_session_id: str,
        *,
        parent_message_id: str | None = None,
        created_at: float | None = None,
    ) -> None:
        self.deepseek_session_id = deepseek_session_id
        self.parent_message_id = parent_message_id
        self.history: list[ChatMessage] = []
        self.created_at = created_at if created_at is not None else time.time()
        self.lock = threading.Lock()


class SessionManager:
    """Thread-safe in-memory store of chat sessions."""

    def __init__(
        self,
        api: DeepSeekAPI | AccountPool,
        state_path: Path | None = None,
        legacy_state_path: Path | None = None,
    ) -> None:
        self._api = api
        self._state_path = state_path
        self._legacy_state_path = legacy_state_path
        self._sessions: dict[str, ChatSession] = {}
        self._conversation_sessions: dict[str, str] = {}
        self._global_lock = threading.Lock()
        self._load_state()

    def _load_state(self) -> None:
        if self._state_path is None:
            return

        source_path = self._state_path
        loaded_legacy_state = False
        if not source_path.is_file():
            if self._legacy_state_path is None or not self._legacy_state_path.is_file():
                return
            source_path = self._legacy_state_path
            loaded_legacy_state = True
        try:
            payload = json.loads(source_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            logger.warning("Ignoring unreadable client session state: %s", error)
            return

        if not isinstance(payload, dict):
            logger.warning("Ignoring invalid client session state in %s", source_path)
            return
        records = payload.get("conversations")
        if payload.get("version") != 1 or not isinstance(records, dict):
            logger.warning("Ignoring unsupported client session state in %s", source_path)
            return

        restore_lease = getattr(self._api, "restore_chat_session", None)
        restored = 0
        with self._global_lock:
            for conversation_key, record in records.items():
                if not isinstance(conversation_key, str) or not isinstance(record, dict):
                    continue
                session_id = record.get("deepseek_session_id")
                parent_message_id = record.get("parent_message_id")
                account_id = record.get("account_id")
                created_at = record.get("created_at")
                if not isinstance(session_id, str) or not session_id:
                    continue
                if parent_message_id is not None and not isinstance(parent_message_id, str):
                    continue
                if created_at is not None and not isinstance(created_at, (int, float)):
                    continue
                if callable(restore_lease):
                    if not isinstance(account_id, str) or not account_id:
                        continue
                    if not restore_lease(session_id, account_id):
                        continue

                session = self._sessions.get(session_id)
                if session is None:
                    session = ChatSession(
                        session_id,
                        parent_message_id=parent_message_id,
                        created_at=float(created_at) if created_at is not None else None,
                    )
                    self._sessions[session_id] = session
                self._conversation_sessions[conversation_key] = session_id
                restored += 1
        if restored:
            logger.info("Restored %d client conversation assignment(s)", restored)
            if loaded_legacy_state:
                self._persist_state()
                logger.info(
                    "Migrated client conversation assignments from %s to %s",
                    source_path,
                    self._state_path,
                )

    def _persist_state_locked(self) -> None:
        if self._state_path is None:
            return
        account_lookup = getattr(self._api, "session_account_id", None)
        conversations: dict[str, dict[str, Any]] = {}
        for conversation_key, session_id in self._conversation_sessions.items():
            session = self._sessions.get(session_id)
            if session is None:
                continue
            record: dict[str, Any] = {
                "deepseek_session_id": session.deepseek_session_id,
                "parent_message_id": session.parent_message_id,
                "created_at": session.created_at,
            }
            if callable(account_lookup):
                account_id = account_lookup(session_id)
                if isinstance(account_id, str) and account_id:
                    record["account_id"] = account_id
            conversations[conversation_key] = record

        payload = {"version": 1, "conversations": conversations}
        temporary_path = self._state_path.with_name(self._state_path.name + ".tmp")
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            temporary_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            temporary_path.replace(self._state_path)
            try:
                self._state_path.chmod(0o600)
            except OSError:
                pass
        except OSError as error:
            logger.warning("Could not persist client session state: %s", error)

    def _persist_state(self) -> None:
        with self._global_lock:
            self._persist_state_locked()

    def create_session(self, character_id: str | None = None) -> ChatSession:
        deepseek_session_id = self._api.create_chat_session()
        session = ChatSession(deepseek_session_id)
        with self._global_lock:
            self._sessions[deepseek_session_id] = session
        return session

    def get_or_create_session(self, conversation_key: str | None) -> ChatSession:
        """Return the DeepSeek chat assigned to a stable client conversation.

        A missing key intentionally preserves the old create-per-request behavior.
        Session creation stays inside the global lock so concurrent requests for
        the same Codex or OpenCode conversation cannot race and create duplicate chats.
        """
        if not conversation_key:
            return self.create_session()

        with self._global_lock:
            existing_id = self._conversation_sessions.get(conversation_key)
            if existing_id is not None:
                existing = self._sessions.get(existing_id)
                if existing is not None:
                    return existing

            deepseek_session_id = self._api.create_chat_session()
            session = ChatSession(deepseek_session_id)
            self._sessions[deepseek_session_id] = session
            self._conversation_sessions[conversation_key] = deepseek_session_id
            self._persist_state_locked()
            return session

    def get_session(self, session_id: str) -> ChatSession:
        with self._global_lock:
            session = self._sessions.get(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail=f"Session '{session_id}' not found")
        return session

    def list_sessions(self) -> list[SessionInfo]:
        with self._global_lock:
            sessions = list(self._sessions.values())
        return [
            SessionInfo(
                session_id=s.deepseek_session_id,
                created_at=s.created_at,
                message_count=len(s.history),
            )
            for s in sessions
        ]

    def session_count(self) -> int:
        with self._global_lock:
            return len(self._sessions)

    def delete_session(self, session_id: str) -> None:
        with self._global_lock:
            if session_id not in self._sessions:
                raise HTTPException(status_code=404, detail=f"Session '{session_id}' not found")
            del self._sessions[session_id]
            stale_keys = [
                key
                for key, mapped_session_id in self._conversation_sessions.items()
                if mapped_session_id == session_id
            ]
            for key in stale_keys:
                del self._conversation_sessions[key]
            self._persist_state_locked()

    def upload_file(self, file_path: str) -> dict[str, Any]:
        """Uploads via the base DeepSeekAPI - not tied to a specific chat
        session on DeepSeek's side (files are only attached to a message via
        ref_file_ids at send time)."""
        return self._api.upload_file(file_path)

    def fetch_file_status(self, file_ids: list[str]) -> list[dict[str, Any]]:
        return self._api.fetch_file_status(file_ids)

    def send_message(
        self,
        session: ChatSession,
        prompt: str,
        thinking_enabled: bool,
        search_enabled: bool,
        file_ids: list[str] | None = None,
    ) -> Generator[dict[str, Any], None, None]:
        """Yields response chunks. One in-flight request per session at a
        time (session.lock), since DeepSeek threads parent_message_id
        sequentially and concurrent requests into one session would race on
        message order."""
        with session.lock:
            session.history.append(
                ChatMessage(role="user", content=prompt, created_at=time.time())
            )

            text_parts: list[str] = []
            thinking_parts: list[str] = []

            try:
                for chunk in self._api.chat_completion(
                    session.deepseek_session_id,
                    prompt,
                    parent_message_id=session.parent_message_id,
                    thinking_enabled=thinking_enabled,
                    search_enabled=search_enabled,
                    file_ids=file_ids,
                ):
                    if chunk.get("type") == "meta" and chunk.get("parent_message_id"):
                        session.parent_message_id = chunk["parent_message_id"]
                        self._persist_state()
                    elif chunk.get("type") == "text" and chunk.get("content"):
                        text_parts.append(chunk["content"])
                    elif chunk.get("type") == "thinking" and chunk.get("content"):
                        thinking_parts.append(chunk["content"])

                    yield chunk
            finally:
                # Save whatever was received even if the stream was cut off
                # or errored mid-way.
                if text_parts or thinking_parts:
                    session.history.append(
                        ChatMessage(
                            role="assistant",
                            content="".join(text_parts),
                            thinking="".join(thinking_parts) or None,
                            created_at=time.time(),
                        )
                    )
