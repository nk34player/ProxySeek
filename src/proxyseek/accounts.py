"""Authorized account discovery and sticky request routing.

Accounts are added through the existing interactive browser login flow.  The
pool never creates accounts, stores passwords, retries a request on another
account, or moves an in-progress conversation between accounts.  It only
round-robins newly-created sessions across credentials the operator has
explicitly captured under ``data/accounts/<name>/cookies.json``.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from proxyseek.client.api import DeepSeekAPI
from proxyseek.exceptions import AccountSuspendedError, AuthenticationError

if TYPE_CHECKING:
    from proxyseek.config import Settings

logger = logging.getLogger(__name__)


def _token_from_cookie_file(path: Path) -> str | None:
    """Read a captured user token without logging or returning cookie data."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("suspended") is True:
            return None
        token_raw = payload.get("cookies", {}).get("userToken")
    except (OSError, json.JSONDecodeError, AttributeError):
        return None

    if not isinstance(token_raw, str) or not token_raw:
        return None
    try:
        decoded = json.loads(token_raw)
    except json.JSONDecodeError:
        return token_raw
    if isinstance(decoded, dict):
        value = decoded.get("value")
        return value if isinstance(value, str) and value else None
    return token_raw


@dataclass(frozen=True)
class _Account:
    account_id: str
    api: DeepSeekAPI


@dataclass(frozen=True)
class _SessionLease:
    account: _Account
    actual_session_id: str


class AccountPool:
    """DeepSeekAPI-compatible facade with round-robin, sticky sessions.

    Selection happens once when a chat session is created. Errors are returned
    to the caller rather than silently replaying work through another account.
    This avoids duplicate prompts and keeps service-side rate-limit signals
    visible to the operator.
    """

    def __init__(self, accounts: list[tuple[str, DeepSeekAPI]]) -> None:
        if not accounts:
            raise AuthenticationError(
                "No authorized accounts were found. Add one with the manual login command."
            )
        ids = [account_id for account_id, _ in accounts]
        if len(ids) != len(set(ids)):
            raise ValueError("Account identifiers must be unique")

        self._accounts = [_Account(account_id, api) for account_id, api in accounts]
        self._lock = threading.RLock()
        self._next_index = 0
        self._sessions: dict[str, _SessionLease] = {}
        self._files: dict[str, _Account] = {}

    @classmethod
    def from_settings(cls, settings: Settings) -> AccountPool:
        discovered: list[tuple[str, DeepSeekAPI]] = []
        seen_tokens: set[str] = set()

        accounts_path = settings.accounts_path
        if accounts_path.is_dir():
            for account_dir in sorted(accounts_path.iterdir(), key=lambda path: path.name.lower()):
                cookie_path = account_dir / "cookies.json"
                if not account_dir.is_dir() or not cookie_path.is_file():
                    continue
                token = _token_from_cookie_file(cookie_path)
                if not token:
                    logger.warning("Skipping account %s: no active captured token", account_dir.name)
                    continue
                try:
                    api = DeepSeekAPI(token, cookies_path=cookie_path)
                except AccountSuspendedError:
                    logger.warning("Skipping suspended account %s", account_dir.name)
                    continue
                discovered.append((account_dir.name, api))
                seen_tokens.add(token)

        legacy_token = settings.deepseek_auth_token or _token_from_cookie_file(settings.cookies_path)
        if legacy_token and legacy_token not in seen_tokens:
            discovered.append(("default", DeepSeekAPI(legacy_token, cookies_path=settings.cookies_path)))

        pool = cls(discovered)
        logger.info("Loaded %d authorized account(s): %s", pool.account_count, ", ".join(pool.account_ids))
        return pool

    @property
    def account_count(self) -> int:
        return len(self._accounts)

    @property
    def account_ids(self) -> tuple[str, ...]:
        return tuple(account.account_id for account in self._accounts)

    @property
    def cookies(self) -> dict[str, str]:
        """Compatibility for the existing health endpoint's loaded check."""
        return self._accounts[0].api.cookies

    def _select_account(self) -> _Account:
        with self._lock:
            account = self._accounts[self._next_index]
            self._next_index = (self._next_index + 1) % len(self._accounts)
            return account

    def create_chat_session(self) -> str:
        account = self._select_account()
        actual_session_id = account.api.create_chat_session()
        with self._lock:
            self._sessions[actual_session_id] = _SessionLease(account, actual_session_id)
        logger.info("Created chat session on authorized account %s", account.account_id)
        return actual_session_id

    def session_account_id(self, session_id: str) -> str | None:
        """Return the account owning a session so sticky routing can be persisted."""
        with self._lock:
            lease = self._sessions.get(session_id)
            return lease.account.account_id if lease is not None else None

    def restore_chat_session(self, session_id: str, account_id: str) -> bool:
        """Restore a persisted session lease without creating a new DeepSeek chat."""
        with self._lock:
            account = next(
                (candidate for candidate in self._accounts if candidate.account_id == account_id),
                None,
            )
            if account is None:
                logger.warning(
                    "Cannot restore chat session %s: account %s is unavailable",
                    session_id,
                    account_id,
                )
                return False
            existing = self._sessions.get(session_id)
            if existing is not None and existing.account != account:
                logger.warning("Cannot restore chat session %s: conflicting account lease", session_id)
                return False
            self._sessions[session_id] = _SessionLease(account, session_id)
            return True

    def upload_file(self, file_path: str) -> dict[str, Any]:
        account = self._select_account()
        record = account.api.upload_file(file_path)
        file_id = record.get("id")
        if isinstance(file_id, str) and file_id:
            with self._lock:
                self._files[file_id] = account
        return record

    def fetch_file_status(self, file_ids: list[str]) -> list[dict[str, Any]]:
        grouped: dict[str, tuple[_Account, list[str]]] = {}
        with self._lock:
            for file_id in file_ids:
                account = self._files.get(file_id)
                if account is None:
                    raise ValueError(f"File '{file_id}' is not registered in this process")
                grouped.setdefault(account.account_id, (account, []))[1].append(file_id)

        by_id: dict[str, dict[str, Any]] = {}
        for account, account_file_ids in grouped.values():
            for record in account.api.fetch_file_status(account_file_ids):
                record_id = record.get("id")
                if isinstance(record_id, str):
                    by_id[record_id] = record
        return [by_id[file_id] for file_id in file_ids if file_id in by_id]

    def chat_completion(
        self,
        session_id: str,
        prompt: str,
        parent_message_id: str | None = None,
        thinking_enabled: bool = False,
        search_enabled: bool = False,
        file_ids: list[str] | None = None,
    ) -> Generator[dict[str, Any], None, None]:
        with self._lock:
            lease = self._sessions.get(session_id)
            if lease is None:
                raise ValueError(f"Session '{session_id}' is not registered in this process")

            file_accounts = {self._files[file_id] for file_id in file_ids or [] if file_id in self._files}
            missing_files = [file_id for file_id in file_ids or [] if file_id not in self._files]
            if missing_files:
                raise ValueError(f"Files are not registered in this process: {', '.join(missing_files)}")
            if len(file_accounts) > 1:
                raise ValueError("All files in one message must belong to the same authorized account")

            if file_accounts:
                file_account = next(iter(file_accounts))
                if file_account != lease.account:
                    if parent_message_id is not None:
                        raise ValueError("Files cannot move an existing conversation between accounts")
                    replacement_id = file_account.api.create_chat_session()
                    lease = _SessionLease(file_account, replacement_id)
                    self._sessions[session_id] = lease

        yield from lease.account.api.chat_completion(
            lease.actual_session_id,
            prompt,
            parent_message_id=parent_message_id,
            thinking_enabled=thinking_enabled,
            search_enabled=search_enabled,
            file_ids=file_ids,
        )
