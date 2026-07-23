"""Regression tests for safe clearance refresh behavior."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import types
from pathlib import Path

from proxyseek.cloudflare import cookie_refresher
from proxyseek.cloudflare.cookie_refresher import _load_saved_session, _merge_refreshed_cookies


def test_automated_refresh_preserves_existing_user_token(tmp_path) -> None:
    cookies_path = tmp_path / "cookies.json"
    cookies_path.write_text(
        json.dumps({"cookies": {"userToken": "secret", "old": "cookie"}}),
        encoding="utf-8",
    )

    merged = _merge_refreshed_cookies({"cf_clearance": "fresh"}, cookies_path)

    assert merged == {"cf_clearance": "fresh", "userToken": "secret"}


def test_automated_refresh_does_not_replace_returned_user_token(tmp_path) -> None:
    cookies_path = tmp_path / "cookies.json"
    cookies_path.write_text(
        json.dumps({"cookies": {"userToken": "old"}}),
        encoding="utf-8",
    )

    merged = _merge_refreshed_cookies(
        {"cf_clearance": "fresh", "userToken": "new"},
        cookies_path,
    )

    assert merged["userToken"] == "new"


def test_saved_account_refresh_loads_only_its_saved_session(tmp_path) -> None:
    cookies_path = tmp_path / "accounts" / "saved-profile" / "cookies.json"
    cookies_path.parent.mkdir(parents=True)
    cookies_path.write_text(
        json.dumps(
            {
                "cookies": {
                    "ds_session_id": "saved-session",
                    "userToken": "saved-user-token",
                    "empty": "",
                }
            }
        ),
        encoding="utf-8",
    )

    cookies, token = _load_saved_session(cookies_path)

    assert cookies == {
        "ds_session_id": "saved-session",
        "userToken": "saved-user-token",
    }
    assert token == "saved-user-token"


def test_launcher_cookie_refresh_uses_visible_manual_login() -> None:
    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location("proxyseek_launcher_refresh_test", root / "main.py")
    assert spec is not None and spec.loader is not None
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)

    assert "--manual" in launcher.COMMANDS["refresh"][1]
    assert "Cookie Refresh + CF Bypass" in launcher.MENU
    assert "Standalone Bypass Server" not in launcher.MENU


def test_credential_refresh_submits_sign_in_and_requires_user_token(monkeypatch, tmp_path) -> None:
    class Cookie:
        def __init__(self, name: str, value: str) -> None:
            self.name = name
            self.value = value

    class FakeCookies:
        async def clear_all(self) -> None:
            return None

        async def get_all(self, requests_cookie_format: bool = False) -> list[Cookie]:
            return [Cookie("cf_clearance", "clearance"), Cookie("ds_session_id", "session")]

    class FakePage:
        def __init__(self) -> None:
            self.sign_in_clicked = False

        async def evaluate(self, script: str):
            if 'localStorage.getItem("userToken")' in script:
                return json.dumps({"value": "fresh-user-token"}) if self.sign_in_clicked else None
            if "location.href" in script:
                return "https://chat.deepseek.com/" if self.sign_in_clicked else "https://chat.deepseek.com/sign_in"
            if "document.body ? document.body.innerText" in script:
                return "New chat" if self.sign_in_clicked else "Sign in"
            if "querySelectorAll" in script and "Sign in" in script:
                self.sign_in_clicked = True
                return "CLICKED"
            return True

    class FakeBrowser:
        def __init__(self) -> None:
            self.page = FakePage()
            self.cookies = FakeCookies()

        async def get(self, url: str) -> FakePage:
            return self.page

        def stop(self) -> None:
            return None

    browser = FakeBrowser()
    fake_nodriver = types.ModuleType("nodriver")

    async def fake_start(**kwargs):
        return browser

    async def no_sleep(seconds: float) -> None:
        return None

    saved: dict[str, str] = {}

    def capture_save(cookies: dict[str, str], user_agent: str, **kwargs) -> None:
        saved.update(cookies)

    fake_nodriver.start = fake_start  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "nodriver", fake_nodriver)
    monkeypatch.setattr(cookie_refresher.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(cookie_refresher, "_save_cookies", capture_save)

    result = asyncio.run(
        cookie_refresher._refresh_via_manual_login_async(
            tmp_path / "cookies.json",
            {
                "email": "person@example.com",
                "password": 'quote"and\\slash',
                "proxy": "",
            },
        )
    )

    assert result is True
    assert browser.page.sign_in_clicked is True
    assert saved["userToken"] == "fresh-user-token"
