"""Regression tests for Microsoft OAuth and Graph inbox access."""

from __future__ import annotations

from typing import Any

from proxyseek.cloudflare import ms_auth


class _Response:
    def __init__(self, status_code: int, payload: dict[str, Any]) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> dict[str, Any]:
        return self._payload


def _account() -> dict[str, str]:
    return {
        "email": "person@example.com",
        "password": "unused",
        "refresh_token": "refresh-token",
        "client_id": "00000000-0000-0000-0000-000000000000",
        "proxy": "",
    }


def test_list_recent_emails_sends_valid_graph_query_parameters(monkeypatch) -> None:
    request: dict[str, Any] = {}

    monkeypatch.setattr(ms_auth, "get_oauth_access_token", lambda *args, **kwargs: "access-token")

    def fake_get(url: str, **kwargs: Any) -> _Response:
        request["url"] = url
        request.update(kwargs)
        return _Response(200, {"value": []})

    monkeypatch.setattr(ms_auth.requests, "get", fake_get)

    assert ms_auth.list_recent_emails(_account(), limit=7) == []
    assert request["url"] == "https://graph.microsoft.com/v1.0/me/messages"
    assert request["params"] == {"$orderby": "receivedDateTime desc", "$top": 7}


def test_list_recent_emails_reports_graph_rejection(monkeypatch, capsys) -> None:
    monkeypatch.setattr(ms_auth, "get_oauth_access_token", lambda *args, **kwargs: "access-token")
    monkeypatch.setattr(
        ms_auth.requests,
        "get",
        lambda *args, **kwargs: _Response(
            403,
            {"error": {"code": "ErrorAccessDenied", "message": "Mail.Read permission is missing"}},
        ),
    )

    assert ms_auth.list_recent_emails(_account()) is None
    output = capsys.readouterr().out
    assert "HTTP 403" in output
    assert "ErrorAccessDenied" in output
    assert "Mail.Read permission is missing" in output


def test_oauth_rejection_is_not_silently_swallowed(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        ms_auth.requests,
        "post",
        lambda *args, **kwargs: _Response(
            400,
            {
                "error": "invalid_grant",
                "error_description": "The refresh token has expired or was revoked.",
            },
        ),
    )

    assert ms_auth.get_oauth_access_token("refresh-token", "client-id") is None
    output = capsys.readouterr().out
    assert "invalid_grant" in output
    assert "expired or was revoked" in output


def test_proxy_options_do_not_fall_back_to_direct_access() -> None:
    proxy = "socks4://127.0.0.1:1080"

    assert ms_auth._proxy_options(proxy) == [{"http": proxy, "https": proxy}]
    assert ms_auth._proxy_options("") == [None]


def test_list_recent_emails_does_not_retry_direct_when_proxy_fails(monkeypatch) -> None:
    proxy = "socks5://127.0.0.1:1080"
    account = {**_account(), "proxy": proxy}
    routes: list[dict[str, str] | None] = []

    monkeypatch.setattr(ms_auth, "get_oauth_access_token", lambda *args, **kwargs: "access-token")

    def fake_get(*args: Any, **kwargs: Any) -> _Response:
        routes.append(kwargs.get("proxies"))
        raise RuntimeError("proxy unavailable")

    monkeypatch.setattr(ms_auth.requests, "get", fake_get)

    assert ms_auth.list_recent_emails(account) is None
    assert routes == [{"http": proxy, "https": proxy}]


def test_verification_code_fetch_does_not_retry_direct_when_proxy_fails(monkeypatch) -> None:
    proxy = "socks4://127.0.0.1:1080"
    routes: list[dict[str, str] | None] = []

    monkeypatch.setattr(ms_auth, "get_oauth_access_token", lambda *args, **kwargs: "access-token")

    def fake_get(*args: Any, **kwargs: Any) -> _Response:
        routes.append(kwargs.get("proxies"))
        raise RuntimeError("proxy unavailable")

    monkeypatch.setattr(ms_auth.requests, "get", fake_get)

    assert ms_auth.fetch_verification_code_via_oauth("refresh-token", "client-id", proxy=proxy) is None
    assert routes == [{"http": proxy, "https": proxy}]


def test_proxy_loader_preserves_supported_schemes_and_removes_duplicates(tmp_path) -> None:
    proxy_file = tmp_path / "proxy.txt"
    proxy_file.write_text(
        "socks4://127.0.0.1:1001\n"
        "http://127.0.0.1:1002\n"
        "socks5h://127.0.0.1:1003\n"
        "socks4://127.0.0.1:1001\n",
        encoding="utf-8",
    )

    assert ms_auth.load_proxies(proxy_file) == [
        "socks4://127.0.0.1:1001",
        "http://127.0.0.1:1002",
        "socks5h://127.0.0.1:1003",
    ]


def test_accounts_receive_different_proxies(tmp_path) -> None:
    account_file = tmp_path / "email_accounts.txt"
    account_file.write_text(
        "first@example.com|password|M." + "a" * 80 + "|00000000-0000-0000-0000-000000000001\n"
        "second@example.com|password|M." + "b" * 80 + "|00000000-0000-0000-0000-000000000002\n",
        encoding="utf-8",
    )
    proxy_file = tmp_path / "proxy.txt"
    proxy_file.write_text(
        "socks4://127.0.0.1:1001\nhttp://127.0.0.1:1002\n",
        encoding="utf-8",
    )

    accounts = ms_auth.parse_microsoft_accounts(account_file, proxy_filepath=proxy_file)

    assert [account["proxy"] for account in accounts] == [
        "socks4://127.0.0.1:1001",
        "http://127.0.0.1:1002",
    ]
