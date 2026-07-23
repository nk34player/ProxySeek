# -*- coding: utf-8 -*-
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


def _load_saved_session(cookies_path: Path | None) -> tuple[dict[str, str], str | None]:
    """Load one managed account without exposing any saved credential values."""
    if cookies_path is None or not cookies_path.is_file():
        return {}, None
    try:
        payload = json.loads(cookies_path.read_text(encoding="utf-8"))
        cookies = payload.get("cookies", {})
    except (OSError, json.JSONDecodeError, AttributeError):
        return {}, None
    if not isinstance(cookies, dict):
        return {}, None
    saved = {
        str(name): str(value)
        for name, value in cookies.items()
        if isinstance(name, str) and isinstance(value, str) and value
    }
    return saved, saved.get("userToken")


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


async def _refresh_via_manual_login_async(
    cookies_path: Path | None = None,
    account_info: dict[str, str] | None = None,
) -> bool:
    import nodriver as uc
    from proxyseek.cloudflare.ms_auth import get_latest_code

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

    proxy_url = account_info.get("proxy", "") if account_info else ""
    browser_args = [
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-component-update",
        "--disable-background-networking",
        "--disable-sync",
        "--disable-translate",
    ]
    if proxy_url:
        print(f"\033[96m[*] Routing Chromium traffic via proxy: {proxy_url}\033[0m")
        browser_args.append(f"--proxy-server={proxy_url}")

    brave_path = r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe"
    start_kwargs: dict[str, Any] = {
        "user_data_dir": clean_profile_dir,
        "headless": False,
        "browser_args": browser_args,
    }
    if os.path.isfile(brave_path):
        start_kwargs["browser_executable_path"] = brave_path

    is_test_mode = bool(account_info and account_info.get("test_mode"))
    target_url = "https://chat.deepseek.com/sign_up" if is_test_mode else "https://chat.deepseek.com/sign_in"
    saved_cookies, saved_user_token = _load_saved_session(cookies_path)
    restore_saved_session = not account_info and bool(saved_cookies)

    browser = None
    try:
        browser = await uc.start(**start_kwargs)
        page = await browser.get("https://chat.deepseek.com" if restore_saved_session else target_url)
        try:
            await browser.cookies.clear_all()
            await page.evaluate("localStorage.clear(); sessionStorage.clear();")
        except Exception:
            pass

        if restore_saved_session:
            browser_cookie_params = [
                uc.cdp.network.CookieParam(
                    name=name,
                    value=value,
                    url="https://chat.deepseek.com/",
                    secure=True,
                )
                for name, value in saved_cookies.items()
                if name != "userToken"
            ]
            if browser_cookie_params:
                await browser.cookies.set_all(browser_cookie_params)
            if saved_user_token:
                try:
                    decoded_saved_token = json.loads(saved_user_token)
                except json.JSONDecodeError:
                    decoded_saved_token = None
                storage_token = (
                    saved_user_token
                    if isinstance(decoded_saved_token, dict)
                    else json.dumps({"value": saved_user_token})
                )
                await page.evaluate(
                    f"localStorage.setItem('userToken', {json.dumps(storage_token)});"
                )
            print("\033[96m[*] Restored the selected saved account session; refreshing it now...\033[0m")
            page = await browser.get("https://chat.deepseek.com")
        else:
            # Clearing browser state can interrupt the first SPA navigation.
            # Navigate again so a fresh sign-in always gets a full page load.
            page = await browser.get(target_url)

        page_ready = False
        for _ in range(120):
            try:
                page_ready = bool(
                    await page.evaluate(
                        "document.readyState === 'interactive' || "
                        "document.readyState === 'complete'"
                    )
                )
            except Exception:
                page_ready = False
            if page_ready:
                break
            await asyncio.sleep(0.5)
        if not page_ready:
            print(
                "\033[91m[!] DeepSeek did not finish loading in the browser. "
                "No account data was changed.\033[0m"
            )
            return False

        if not account_info and not restore_saved_session:
            print(
                "\033[93m[*] Browser is ready. Complete the DeepSeek sign-in; "
                "this process will wait up to 10 minutes.\033[0m"
            )

        # Auto-fill credentials if provided
        if account_info and account_info.get("email"):
            email_val = account_info["email"]
            pass_val = account_info.get("password", "")

            async def fill_field(selector_js: str, text: str) -> bool:
                if not text:
                    return True
                encoded_text = json.dumps(text)
                js_code = f"""
                (() => {{
                    const input = {selector_js};
                    if (!input) return false;
                    input.focus();
                    input.select();
                    try {{
                        document.execCommand('selectAll', false, null);
                        document.execCommand('insertText', false, {encoded_text});
                    }} catch(e) {{}}

                    if (input.value !== {encoded_text}) {{
                        const valueSetter = Object.getOwnPropertyDescriptor(input, 'value')?.set;
                        const prototypeSetter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(input), 'value')?.set;
                        const setter = valueSetter || prototypeSetter;
                        const tracker = input._valueTracker;
                        if (tracker) tracker.setValue({encoded_text} + '_diff');
                        if (setter) setter.call(input, {encoded_text});
                        else input.value = {encoded_text};
                    }}

                    input.dispatchEvent(new InputEvent('input', {{ bubbles: true, inputType: 'insertText', data: {encoded_text} }}));
                    input.dispatchEvent(new Event('change', {{ bubbles: true }}));
                    return true;
                }})();
                """
                try:
                    return bool(await page.evaluate(js_code))
                except Exception:
                    return False

            if is_test_mode:
                print(f"\033[96m[*] [TEST SIGN UP] Waiting for https://chat.deepseek.com/sign_up form to load and populating credentials for: {email_val}...\033[0m")
                for _ in range(30):
                    await asyncio.sleep(0.5)
                    ok_e = await fill_field('document.querySelector(\'input[placeholder="Email address"]\') || document.querySelector(\'input[placeholder*="Email"]\')', email_val)
                    ok_p = await fill_field('document.querySelector(\'input[placeholder="Password"]\')', pass_val)
                    ok_c = await fill_field('document.querySelector(\'input[placeholder="Confirm password"]\')', pass_val)
                    if ok_e and ok_p and ok_c:
                        print("\033[92m[✓] Successfully populated Email address, Password, and Confirm password fields!\033[0m")
                        break
            else:
                print(f"\033[96m[*] [SIGN IN MODE] Waiting for https://chat.deepseek.com form to load and populating login for: {email_val}...\033[0m")
                for _ in range(30):
                    await asyncio.sleep(0.5)
                    ok_e = await fill_field('document.querySelector(\'input[placeholder*="Phone"]\') || document.querySelector(\'input[placeholder*="email"]\') || document.querySelector(\'input[placeholder*="Email"]\')', email_val)
                    ok_p = await fill_field('document.querySelector(\'input[type="password"]\')', pass_val)
                    if ok_e and ok_p:
                        print("\033[92m[✓] Successfully populated Email and Password fields!\033[0m")
                        try:
                            submit_result = await page.evaluate(
                                """
                                (() => {
                                    const allowedLabels = new Set(['Sign in', 'Log in', 'Continue']);
                                    const candidates = Array.from(document.querySelectorAll(
                                        'button, [role="button"], input[type="submit"]'
                                    ));
                                    const button = candidates.find((element) => {
                                        const label = (element.innerText || element.value || '').trim();
                                        return allowedLabels.has(label)
                                            && element.offsetParent !== null
                                            && !element.disabled;
                                    });
                                    if (!button) return 'NOT_FOUND';
                                    button.click();
                                    return 'CLICKED';
                                })();
                                """
                            )
                        except Exception:
                            submit_result = "NOT_FOUND"
                        if submit_result == "CLICKED":
                            print("\033[96m[*] Sign-in form submitted; waiting for the chat interface...\033[0m")
                            break

        if is_test_mode:
            from proxyseek.cloudflare.ms_auth import get_oauth_access_token, list_recent_emails, wait_for_verification_code

            print("\033[92m[✓] [TEST MODE] Navigated to Sign Up & populated Email address, Password, and Confirm password fields!\033[0m")
            await asyncio.sleep(1.0)

            # Step 1: Pre-Check Inbox Connection & Preview Recent Emails BEFORE sending code
            if account_info:
                print(f"\033[96m[*] [PRE-CHECK] Verifying Microsoft Graph API inbox listener for ({account_info.get('email')}) BEFORE sending code...\033[0m")
                recent_pre = await asyncio.to_thread(list_recent_emails, account_info, 5)

                if recent_pre is None:
                    print(f"\n\033[91m{'='*70}\033[0m")
                    print(f"\033[91m[!] GRAPH API CONNECTION FAILED for account: {account_info.get('email')}\033[0m")
                    print(f"\033[91m[!] The OAuth Refresh Token or Client ID in data/email_accounts.txt is invalid or expired.\033[0m")
                    print(f"\033[91m{'='*70}\n\033[0m")
                    return False

                if recent_pre:
                    print(f"\033[92m[✓] [INBOX PREVIEW] Listener active! Found {len(recent_pre)} recent emails in inbox:\033[0m")
                    for item in recent_pre:
                        print(f"    - Sender: {item['sender']} | Subject: {item['subject']}")
                else:
                    print(f"\033[93m[*] [INBOX PREVIEW] Inbox connected via Graph API for ({account_info.get('email')}). Waiting for new incoming messages.\033[0m")

            # Step 2: Click 'Send code' button (or detect if already in 'Resend after XXs' state)
            print("\033[96m[*] [TEST MODE] Checking 'Send code' / 'Resend' button status...\033[0m")
            click_send_code_js = f"""
            (() => {{
                const emailInput = document.querySelector('input[placeholder="Email address"]') || document.querySelector('input[placeholder*="Email"]');
                if (emailInput && (!emailInput.value || emailInput.value !== "{email_val}")) {{
                    emailInput.focus();
                    try {{
                        document.execCommand('selectAll', false, null);
                        document.execCommand('insertText', false, "{email_val}");
                    }} catch(e) {{}}
                    emailInput.dispatchEvent(new InputEvent('input', {{ bubbles: true, inputType: 'insertText', data: "{email_val}" }}));
                    emailInput.dispatchEvent(new Event('change', {{ bubbles: true }}));
                }}

                const countdownDiv = document.querySelector('.ds-verify-code-input-countdown');
                const sendSpan = Array.from(document.querySelectorAll('span, div, button')).find(el => el.innerText && (el.innerText.includes('Send code') || el.innerText.includes('Resend')));
                const target = countdownDiv || sendSpan;

                if (target) {{
                    const txt = (target.innerText || '').trim();
                    if (txt.includes('Resend') || txt.match(/\\d+s/)) {{
                        return "ALREADY_SENT";
                    }}

                    function fireEvents(el) {{
                        if (!el) return;
                        ['pointerdown', 'mousedown', 'mouseup', 'click', 'pointerup'].forEach(type => {{
                            try {{
                                el.dispatchEvent(new MouseEvent(type, {{ bubbles: true, cancelable: true, view: window }}));
                            }} catch(e) {{}}
                        }});
                        try {{ el.click(); }} catch(e) {{}}
                    }}

                    fireEvents(target);
                    if (target.parentElement) fireEvents(target.parentElement);
                    const child = target.querySelector('.ds-button__content') || target.querySelector('.ds-button__background');
                    if (child) fireEvents(child);
                    return "CLICKED";
                }}
                return "NOT_FOUND";
            }})();
            """
            for _ in range(5):
                try:
                    res = await page.evaluate(click_send_code_js)
                    if res in ("CLICKED", "ALREADY_SENT"):
                        if res == "ALREADY_SENT":
                            print("\033[92m[✓] [TEST MODE] Verification code is already sent ('Resend after' timer active). No further click needed.\033[0m")
                        else:
                            print("\033[92m[✓] [TEST MODE] Clicked 'Send code' button successfully.\033[0m")
                        break
                except Exception:
                    pass
                await asyncio.sleep(0.5)

            # Record exact timestamp of Send code trigger to filter out old emails
            send_code_time = time.time()

            # Step 3: Listen for NEW DeepSeek verification code from inbox (every 10s)
            code = None
            if account_info:
                print(f"\033[93m[*] [TEST MODE] Waiting & listening (10s cycle) for NEW DeepSeek verification email for ({account_info.get('email')})...\033[0m")
                code = await asyncio.to_thread(wait_for_verification_code, account_info, 120, 10, min_timestamp=send_code_time)

            # Step 4: Populate code & click 'Sign up' button
            if code:
                print(f"\033[96m[*] [TEST MODE] Populating verification code {code} and clicking 'Sign up'...\033[0m")
                fill_and_signup_js = f"""
                (() => {{
                    const codeInput = document.querySelector('input[placeholder="Code"]') || document.querySelector('input[maxlength="6"]') || document.querySelector('input[type="tel"]');
                    if (codeInput) {{
                        codeInput.focus();
                        try {{
                            document.execCommand('selectAll', false, null);
                            document.execCommand('insertText', false, "{code}");
                        }} catch(e) {{}}
                        if (codeInput.value !== "{code}") {{
                            const valueSetter = Object.getOwnPropertyDescriptor(codeInput, 'value')?.set;
                            const prototypeSetter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(codeInput), 'value')?.set;
                            const setter = valueSetter || prototypeSetter;
                            if (setter) setter.call(codeInput, "{code}");
                            else codeInput.value = "{code}";
                        }}
                        codeInput.dispatchEvent(new InputEvent('input', {{ bubbles: true, inputType: 'insertText', data: "{code}" }}));
                        codeInput.dispatchEvent(new Event('change', {{ bubbles: true }}));
                    }}

                    setTimeout(() => {{
                        const buttons = Array.from(document.querySelectorAll('button, div[role="button"], span, div'));
                        const signupBtn = buttons.find(el => el.innerText && el.innerText.trim() === 'Sign up' && el.offsetParent !== null);
                        if (signupBtn) {{
                            ['pointerdown', 'mousedown', 'mouseup', 'click', 'pointerup'].forEach(type => {{
                                try {{
                                    signupBtn.dispatchEvent(new MouseEvent(type, {{ bubbles: true, cancelable: true, view: window }}));
                                }} catch(e) {{}}
                            }});
                            try {{ signupBtn.click(); }} catch(e) {{}}
                        }}
                    }}, 600);
                }})();
                """
                try:
                    await page.evaluate(fill_and_signup_js)
                    print("\033[92m[✓] [TEST MODE] Verification code filled and 'Sign up' button clicked successfully!\033[0m")
                except Exception:
                    pass
            else:
                print("\033[91m[!] [TEST MODE] Verification code not received via email.\033[0m")

            print("\033[93m[*] [TEST MODE] Browser is left OPEN indefinitely for inspection. Press Ctrl+C in terminal when done.\033[0m")
            while True:
                await asyncio.sleep(1)

        user_token_raw = None
        body_text = ""
        is_suspended = False
        suspension_reason = ""
        code_fetched = False
        login_verified = False

        # Auto-detect login or suspension state rapidly (poll every 350ms)
        keywords = ("suspended until", "account has been suspended", "violation of user policies")
        for attempt in range(1715):
            await asyncio.sleep(0.35)
            try:
                user_token_raw = await page.evaluate('localStorage.getItem("userToken")')
                current_url = await page.evaluate("location.href")
                body_text = await page.evaluate("document.body ? document.body.innerText : ''")
            except Exception:
                continue

            # Auto-check for verification code prompt if account_info is supplied
            if account_info and not code_fetched and attempt > 10:
                body_lower = body_text.lower() if isinstance(body_text, str) else ""
                if "code" in body_lower or "verification" in body_lower or "sent to" in body_lower:
                    print(f"\033[93m[*] Checking Microsoft inbox for verification code ({account_info['email']})...\033[0m")
                    code = get_latest_code(account_info)
                    if code:
                        print(f"\033[92m[✓] Fetched verification code: {code}\033[0m")
                        fill_code_js = f"""
                        (() => {{
                            const c = document.querySelector('input[placeholder*="code"], input[placeholder*="Code"], input[maxlength="6"]');
                            if (c) {{
                                c.value = "{code}";
                                c.dispatchEvent(new Event('input', {{ bubbles: true }}));
                                c.dispatchEvent(new Event('change', {{ bubbles: true }}));
                            }}
                        }})();
                        """
                        try:
                            await page.evaluate(fill_code_js)
                            code_fetched = True
                        except Exception:
                            pass

            if isinstance(body_text, str) and any(k in body_text.lower() for k in keywords):
                is_suspended = True
                break

            current_url_lower = current_url.lower() if isinstance(current_url, str) else ""
            on_auth_route = any(
                marker in current_url_lower
                for marker in ("/sign_in", "/sign_up", "/login", "/auth")
            )
            if user_token_raw and current_url_lower and not on_auth_route:
                login_verified = True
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
            print("\033[91m[!] No cookies were saved because the chat session is not usable.\033[0m")
            return False

        if not login_verified or not user_token_raw:
            print(
                "\033[91m[!] Login was not verified: the chat interface and userToken "
                "were not both detected. Existing cookies were left unchanged.\033[0m"
            )
            return False

        print("\033[92m[✓] Login detected successfully! Capturing token & cookies...\033[0m\n")

        raw_cookies = await browser.cookies.get_all(requests_cookie_format=False)
        cookies_dict = {c.name: c.value for c in raw_cookies}

        try:
            decoded_token = json.loads(user_token_raw)
        except (json.JSONDecodeError, TypeError):
            decoded_token = user_token_raw
        user_token = decoded_token.get("value", user_token_raw) if isinstance(decoded_token, dict) else decoded_token
        if not isinstance(user_token, str) or not user_token:
            print("\033[91m[!] Captured userToken was invalid. Existing cookies were left unchanged.\033[0m")
            return False
        cookies_dict["userToken"] = user_token

        try:
            user_agent = await page.evaluate("navigator.userAgent")
        except Exception:
            user_agent = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/132.0.0.0"

        _save_cookies(
            cookies_dict,
            user_agent,
            suspended=is_suspended,
            suspension_reason=suspension_reason,
            cookies_path=cookies_path,
        )
        print("\033[92mCookies and userToken saved successfully.\033[0m")
        return True
    finally:
        if browser is not None:
            try:
                browser.stop()
            except Exception:
                pass
        shutil.rmtree(clean_profile_dir, ignore_errors=True)


def refresh_via_manual_login(
    cookies_path: Path | None = None,
    account_info: dict[str, str] | None = None,
) -> bool:
    """Interactive cf_clearance + userToken refresh with auto-login detection
    and suppressed process warnings.
    """
    import warnings

    warnings.filterwarnings("ignore", category=ResourceWarning)
    warnings.filterwarnings("ignore", category=DeprecationWarning)
    return asyncio.run(_refresh_via_manual_login_async(cookies_path, account_info))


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
    parser.add_argument("--email", help="Email for auto-filling login form")
    parser.add_argument("--password", help="Password for auto-filling login form")
    parser.add_argument("--refresh-token", help="Microsoft OAuth refresh token for reading verification emails")
    parser.add_argument("--client-id", help="Microsoft OAuth client ID for reading verification emails")
    parser.add_argument("--proxy", help="SOCKS5 or HTTP proxy URL for browser and requests")
    parser.add_argument("--test-mode", action="store_true", help="Only populate form fields without clicking buttons or saving tokens")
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

    account_info = None
    if args.email or args.proxy or args.test_mode:
        account_info = {
            "email": args.email or "",
            "password": args.password or "",
            "refresh_token": args.refresh_token or "",
            "client_id": args.client_id or "",
            "proxy": args.proxy or "",
            "test_mode": args.test_mode,
        }

    if args.manual:
        if not refresh_via_manual_login(cookies_path, account_info):
            sys.exit(1)
        return

    if not refresh_via_bypass_server(cookies_path):
        sys.exit(1)


if __name__ == "__main__":
    main()
