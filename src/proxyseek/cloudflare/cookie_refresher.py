"""Obtains and saves cf_clearance cookies for chat.deepseek.com.

This replaces THREE overlapping scripts from the old layout:

- dsk/bypass.py            - automated: launches dsk.server, hits /cookies, saves.
- dsk/run_and_get_cookies.py - near-duplicate of bypass.py (fewer retries, no
                                SERVER_PORT env support) - dropped, no unique
                                behaviour worth keeping separately.
- dsk/get_cookies_nodriver.py - manual: opens a real (visible) browser via
                                 `nodriver`, waits for a human to log in, then
                                 reads cookies + the userToken from
                                 localStorage directly.

Both real *use cases* survive as two functions here instead of two files:

- refresh_via_bypass_server(): the automated path used by
  Transport.refresh_cookies() (spawns cloudflare.bypass_server as a
  subprocess) and by docker/entrypoint.sh at container startup.
- refresh_via_manual_login(): the interactive path for a developer who
  needs a *fresh* userToken (not just a fresh cf_clearance) - e.g. first
  setup, or after the account's token itself expired. Run explicitly via
  `python -m proxyseek.cloudflare.cookie_refresher --manual`.

Running this module directly (`python -m proxyseek.cloudflare.cookie_refresher`)
defaults to the automated path, matching the previous dsk.bypass behaviour
that Transport.refresh_cookies() and docker/entrypoint.sh both rely on.
"""

import argparse
import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests

from proxyseek.config import get_settings

logger = logging.getLogger(__name__)


def _merge_refreshed_cookies(cookies: dict, cookies_path: Path) -> dict:
    """Keep the account token when an automated clearance refresh omits it."""
    refreshed = dict(cookies)
    if refreshed.get("userToken"):
        return refreshed
    try:
        existing = json.loads(cookies_path.read_text(encoding="utf-8"))
        user_token = existing.get("cookies", {}).get("userToken")
    except (OSError, json.JSONDecodeError, AttributeError):
        return refreshed
    if isinstance(user_token, str) and user_token:
        refreshed["userToken"] = user_token
    return refreshed


def _save_cookies(
    cookies: dict,
    user_agent: str,
    suspended: bool = False,
    suspension_reason: str = "",
    cookies_path: Path | None = None,
) -> None:
    settings = get_settings()
    target_path = cookies_path or settings.cookies_path
    target_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "cookies": cookies,
        "user_agent": user_agent,
        "suspended": suspended,
        "suspension_reason": suspension_reason,
    }
    with open(target_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    logger.info("Cookies saved to %s (suspended=%s)", target_path, suspended)


def _fetch_cookies_from_bypass_server(server_url: str, max_retries: int = 5) -> dict | None:
    for attempt in range(max_retries):
        try:
            response = requests.get(server_url, timeout=120)
            response.raise_for_status()
            return response.json()
        except requests.exceptions.RequestException as e:
            logger.warning("Connection error on attempt %d/%d: %s", attempt + 1, max_retries, e)
            if attempt < max_retries - 1:
                time.sleep(5)
    return None


def refresh_via_bypass_server(cookies_path: Path | None = None) -> bool:
    """Automated cf_clearance refresh: launches cloudflare.bypass_server as a
    background subprocess, asks it to solve the Cloudflare challenge for
    chat.deepseek.com, saves the resulting cookies, then tears the
    subprocess down. Returns True on success.

    This is what Transport.refresh_cookies() runs (via
    `python -m proxyseek.cloudflare.cookie_refresher`) whenever a live
    request hits a Cloudflare challenge mid-session.
    """
    settings = get_settings()

    process = subprocess.Popen(
        [sys.executable, "-m", "proxyseek.cloudflare.bypass_server"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )

    try:
        # Fixed settle delay before the first request, mirroring the old
        # bypass.py - the bypass server needs a moment to bind its port
        # before /cookies can be queried at all.
        time.sleep(10)
        server_url = f"http://localhost:{settings.server_port}/cookies?url=https://chat.deepseek.com"
        cookies_data = _fetch_cookies_from_bypass_server(server_url, max_retries=5)

        if cookies_data is None:
            logger.error("Failed to obtain valid cookies from bypass server after all attempts")
            return False

        target_path = cookies_path or settings.cookies_path
        refreshed_cookies = _merge_refreshed_cookies(
            cookies_data.get("cookies", {}),
            target_path,
        )
        _save_cookies(
            refreshed_cookies,
            cookies_data.get("user_agent", ""),
            cookies_path=target_path,
        )
        return True
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


async def _refresh_via_manual_login_async(cookies_path: Path | None = None) -> None:
    import nodriver as uc

    for logger_name in (
        "nodriver",
        "uc",
        "asyncio",
        "websockets",
        "nodriver.core.browser",
        "nodriver.core.util",
    ):
        logging.getLogger(logger_name).setLevel(logging.ERROR)

    print("\033[96m[*] Opening clean browser profile to chat.deepseek.com...\033[0m")
    print("\033[93m[*] Auto-detecting login status (no need to press Enter)...\033[0m\n")

    clean_profile_dir = tempfile.mkdtemp(prefix="proxyseek_clean_")

    try:
        browser = await uc.start(
            browser_executable_path=r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
            user_data_dir=clean_profile_dir,
            headless=False,
            browser_args=[
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-component-update",
                "--disable-background-networking",
                "--disable-sync",
                "--disable-translate",
            ],
        )
        page = await browser.get("https://chat.deepseek.com")
        try:
            await browser.cookies.clear_all()
            await page.evaluate("localStorage.clear(); sessionStorage.clear();")
        except Exception:
            pass

        user_token_raw = None
        body_text = ""
        is_suspended = False
        suspension_reason = ""

        # Auto-detect login or suspension state rapidly (poll every 350ms)
        keywords = ("suspended until", "account has been suspended", "violation of user policies")
        for _ in range(500):
            await asyncio.sleep(0.35)
            try:
                user_token_raw = await page.evaluate('localStorage.getItem("userToken")')
                body_text = await page.evaluate("document.body ? document.body.innerText : ''")
            except Exception:
                continue

            if isinstance(body_text, str) and any(k in body_text.lower() for k in keywords):
                is_suspended = True
                break

            if user_token_raw:
                break

        if is_suspended:
            notice = await page.evaluate(
                "Array.from(document.querySelectorAll('div,p,span'))"
                ".map(e => e.innerText)"
                ".find(t => t && t.includes('account has been suspended')) || ''"
            )
            if isinstance(notice, str) and notice:
                lines = [
                    line.strip()
                    for line in notice.splitlines()
                    if line.strip() and "Start chatting" not in line
                ]
                suspension_reason = " ".join(lines)
            if not suspension_reason:
                suspension_reason = "Account suspended due to user policy violation"

            print("\033[91m[!] NOTICE: This DeepSeek account is SUSPENDED!\033[0m")
            print(f"\033[93m    Details: {suspension_reason}\033[0m\n")
        elif user_token_raw:
            print("\033[92m[✓] Login detected successfully! Capturing token & cookies...\033[0m\n")

        raw_cookies = await browser.cookies.get_all(requests_cookie_format=False)
        cookies_dict = {c.name: c.value for c in raw_cookies}

        if user_token_raw:
            try:
                user_token = json.loads(user_token_raw).get("value", user_token_raw)
            except json.JSONDecodeError:
                user_token = user_token_raw
            cookies_dict["userToken"] = user_token

        try:
            user_agent = await page.evaluate("navigator.userAgent")
        except Exception:
            user_agent = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/132.0.0.0"

        try:
            browser.stop()
        except Exception:
            pass
        await asyncio.sleep(0.3)

        _save_cookies(
            cookies_dict,
            user_agent,
            suspended=is_suspended,
            suspension_reason=suspension_reason,
            cookies_path=cookies_path,
        )
        if is_suspended:
            print("\033[91mCookies saved, but account is flagged as SUSPENDED.\033[0m")
        else:
            print("\033[92mCookies and userToken saved successfully.\033[0m")
    finally:
        shutil.rmtree(clean_profile_dir, ignore_errors=True)


def refresh_via_manual_login(cookies_path: Path | None = None) -> None:
    """Interactive cf_clearance + userToken refresh with auto-login detection
    and suppressed process warnings.
    """
    import warnings

    warnings.filterwarnings("ignore", category=ResourceWarning)
    warnings.filterwarnings("ignore", category=DeprecationWarning)
    asyncio.run(_refresh_via_manual_login_async(cookies_path))


def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))

    parser = argparse.ArgumentParser(description="Refresh chat.deepseek.com cookies")
    parser.add_argument(
        "--manual",
        action="store_true",
        help="Interactive login flow via a visible browser (also captures a fresh userToken)",
    )
    parser.add_argument(
        "--account",
        help="Account label for manual login; saves under data/accounts/<label>/cookies.json",
    )
    parser.add_argument(
        "--cookies-path",
        type=Path,
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args()

    if args.account and args.cookies_path:
        parser.error("--account and --cookies-path cannot be combined")
    cookies_path = args.cookies_path
    if args.account:
        if not args.manual:
            parser.error("--account requires --manual")
        account = args.account.strip()
        if (
            not account
            or len(account) > 64
            or account in {".", ".."}
            or any(not (character.isalnum() or character in "-_.") for character in account)
        ):
            parser.error("account labels may contain only letters, numbers, '-', '_' and '.'")
        cookies_path = get_settings().accounts_path / account / "cookies.json"

    if args.manual:
        refresh_via_manual_login(cookies_path)
        return

    if not refresh_via_bypass_server(cookies_path):
        sys.exit(1)


if __name__ == "__main__":
    main()
