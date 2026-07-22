"""Regression tests for safe clearance refresh behavior."""

from __future__ import annotations

import json

from proxyseek.cloudflare.cookie_refresher import _merge_refreshed_cookies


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
