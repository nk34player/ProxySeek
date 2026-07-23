"""Regression tests for chat stream error classification.

An empty or unrecognized response and a generic HTTP 403 do not prove that
the DeepSeek account is suspended.  Only an explicit suspension signal may
be classified as AccountSuspendedError.
"""

import threading
from typing import Any

import pytest

from proxyseek.client import api as api_module
from proxyseek.client.api import DeepSeekAPI
from proxyseek.client.transport import Transport
from proxyseek.exceptions import APIError, AccountSuspendedError


class _FakeTransport:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.cookies = {"session": "redacted"}

    def request_locked(self, method: str, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        return {"data": {"biz_data": {"challenge": {"algorithm": "test"}}}}

    def get_headers(self, pow_response: str | None = None) -> dict[str, str]:
        return {"x-ds-pow-response": pow_response or ""}


class _FakePowSolver:
    def solve_challenge(self, challenge: dict[str, Any]) -> str:
        return "solved"


class _FakeResponse:
    def __init__(
        self,
        status_code: int,
        lines: list[bytes],
        *,
        text: str = "",
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self._lines = lines
        self.text = text
        self.headers = headers or {}

    def iter_lines(self):
        return iter(self._lines)


def _client() -> DeepSeekAPI:
    client = DeepSeekAPI.__new__(DeepSeekAPI)
    client._transport = _FakeTransport()  # type: ignore[attr-defined]
    client.pow_solver = _FakePowSolver()  # type: ignore[assignment]
    return client


@pytest.mark.parametrize(
    "lines",
    [
        [],
        [b": keep-alive", b"data: {not-json", b"event: unrelated"],
    ],
    ids=["empty-stream", "unrecognized-stream"],
)
def test_empty_or_unrecognized_200_stream_is_api_error_not_suspension(monkeypatch, lines) -> None:
    response = _FakeResponse(
        200,
        lines,
        headers={"content-type": "text/event-stream", "x-request-id": "request-123"},
    )
    monkeypatch.setattr(api_module.requests, "post", lambda *args, **kwargs: response)

    with pytest.raises(APIError) as exc_info:
        list(_client().chat_completion("chat-1", "hello"))

    assert not isinstance(exc_info.value, AccountSuspendedError)


def test_generic_403_is_api_error_not_suspension(monkeypatch) -> None:
    response = _FakeResponse(
        403,
        [b"Cloudflare request blocked"],
        text="Cloudflare request blocked",
        headers={"content-type": "text/plain", "cf-ray": "ray-123"},
    )
    monkeypatch.setattr(api_module.requests, "post", lambda *args, **kwargs: response)

    with pytest.raises(APIError) as exc_info:
        list(_client().chat_completion("chat-1", "hello"))

    assert exc_info.value.status_code == 403
    assert not isinstance(exc_info.value, AccountSuspendedError)


def test_explicit_suspension_403_remains_account_suspended(monkeypatch) -> None:
    response = _FakeResponse(
        403,
        [b"This account has been suspended for a policy violation"],
        # Streaming error bodies may not yet be available via response.text;
        # classification must also inspect the first streamed line.
        text="",
        headers={"content-type": "text/plain", "x-request-id": "request-456"},
    )
    monkeypatch.setattr(api_module.requests, "post", lambda *args, **kwargs: response)

    with pytest.raises(AccountSuspendedError):
        list(_client().chat_completion("chat-1", "hello"))


def test_transport_generic_403_is_api_error_not_suspension() -> None:
    response = _FakeResponse(403, [], text="Forbidden by edge security policy")

    with pytest.raises(APIError) as exc_info:
        Transport.raise_for_status(response)

    assert exc_info.value.status_code == 403
    assert not isinstance(exc_info.value, AccountSuspendedError)


def test_transport_explicit_suspension_remains_account_suspended() -> None:
    response = _FakeResponse(403, [], text="Account suspended")

    with pytest.raises(AccountSuspendedError):
        Transport.raise_for_status(response)


def test_response_diagnostics_include_metadata_and_redact_secrets() -> None:
    response = _FakeResponse(
        403,
        [],
        text="",
        headers={"content-type": "text/plain", "x-request-id": "request-789"},
    )
    diagnostic = Transport.response_diagnostics(
        response,
        b"Authorization: Bearer secret-token token=secret-value password=hunter2",
    )

    assert "status=403" in diagnostic
    assert "content_type=text/plain" in diagnostic
    assert "request_id=request-789" in diagnostic
    assert "secret-token" not in diagnostic
    assert "secret-value" not in diagnostic
    assert "hunter2" not in diagnostic
    assert "[REDACTED]" in diagnostic
