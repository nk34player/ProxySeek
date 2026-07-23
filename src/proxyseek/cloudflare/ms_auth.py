"""Microsoft Account & Proxy Helper for OAuth refresh tokens & Microsoft Graph API (Exclusively Graph API)."""

from __future__ import annotations

import email.utils
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import requests


GRAPH_MESSAGES_URL = "https://graph.microsoft.com/v1.0/me/messages"


def _response_json(response: Any) -> dict[str, Any]:
    """Return a JSON object while preserving the response's HTTP status."""
    try:
        payload = response.json()
    except (TypeError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _api_error(response: Any, payload: dict[str, Any]) -> str:
    """Format a Microsoft API error without exposing request credentials."""
    error = payload.get("error")
    if isinstance(error, dict):
        code = str(error.get("code") or "unknown_error")
        description = str(error.get("message") or "No error description returned")
    else:
        code = str(error or "unknown_error")
        description = str(
            payload.get("error_description")
            or payload.get("message")
            or "No error description returned"
        )
    return f"HTTP {response.status_code} {code}: {description}"


def _proxy_options(proxy: str, fallback_proxies: list[str] | None = None) -> list[dict[str, str] | None]:
    """Use assigned proxies exclusively. Never fall back to direct IP when a proxy is configured."""
    if proxy:
        options: list[dict[str, str] | None] = [{"http": proxy, "https": proxy}]
        if fallback_proxies:
            for alt in fallback_proxies:
                if alt and alt != proxy:
                    dict_alt = {"http": alt, "https": alt}
                    if dict_alt not in options:
                        options.append(dict_alt)
        return options
    return [None]


def parse_email_timestamp(date_str: str) -> float:
    """Parse email received date string (ISO or RFC2822) into a UTC unix timestamp float."""
    if not date_str:
        return 0.0
    try:
        dt = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
        return dt.timestamp()
    except Exception:
        pass

    try:
        dt = email.utils.parsedate_to_datetime(date_str)
        if dt:
            return dt.timestamp()
    except Exception:
        pass
    return 0.0


def load_proxies(filepath: Path | str) -> list[str]:
    """Parse proxies from proxies.txt or socks5.txt in formats:
    ip:port
    ip:port:user:pass
    http://ip:port
    socks5://user:pass@ip:port
    """
    path = Path(filepath)
    if not path.is_file():
        return []

    proxies: list[str] = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            supported_schemes = (
                "http://",
                "https://",
                "socks4://",
                "socks4a://",
                "socks5://",
                "socks5h://",
            )
            if not line.lower().startswith(supported_schemes):
                parts = line.split(":")
                if len(parts) == 4:
                    line = f"socks5://{parts[2]}:{parts[3]}@{parts[0]}:{parts[1]}"
                elif len(parts) == 2:
                    line = f"socks5://{parts[0]}:{parts[1]}"
                else:
                    line = f"socks5://{line}"
            if line not in proxies:
                proxies.append(line)
    return proxies


def parse_microsoft_accounts(filepath: Path | str | None = None, proxy_filepath: Path | str | None = None) -> list[dict[str, str]]:
    """Universal parser for Microsoft accounts supporting colon (:), pipe (|), and mixed delimiters:
    Email|Password|RefreshToken|ClientID
    Email:Password:RefreshToken:ClientID
    Email:Password:Prefix|RefreshToken|ClientID
    [+] Email : Password : RefreshToken : ClientID
    """
    root_dir = Path(__file__).resolve().parent.parent.parent.parent
    data_dir = root_dir / "data"

    if not filepath:
        path = data_dir / "email_accounts.txt"
    else:
        path = Path(filepath)

    if not path.is_file() and (data_dir / "email_accounts.txt").is_file():
        path = data_dir / "email_accounts.txt"

    if not path.is_file():
        raise FileNotFoundError(f"Account file not found: {path}")

    proxies: list[str] = []
    if proxy_filepath:
        proxies = load_proxies(proxy_filepath)
    else:
        for candidate_dir in (data_dir, path.parent, root_dir):
            for default_name in ("proxies.txt", "proxy.txt", "socks5.txt"):
                found = load_proxies(candidate_dir / default_name)
                if found:
                    proxies = found
                    break
            if proxies:
                break

    accounts: list[dict[str, str]] = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            clean_line = line.replace("[+]", "").strip()

            parts = [p.strip() for p in re.split(r"[:|]", clean_line) if p.strip()]
            if not parts:
                continue

            email_val = ""
            for p in parts:
                if "@" in p and "." in p:
                    email_val = p
                    break
            if not email_val and parts:
                email_val = parts[0]

            email_idx = parts.index(email_val) if email_val in parts else 0
            pass_val = parts[email_idx + 1] if len(parts) > email_idx + 1 else ""

            client_id = ""
            for p in parts:
                if len(p) == 36 and p.count("-") == 4:
                    client_id = p
                    break

            refresh_token = ""
            for p in parts:
                if p.startswith("M.") or (len(p) > 50 and p != email_val):
                    refresh_token = p
                    break

            if not client_id and len(parts) >= 4:
                client_id = parts[-1]
            if not refresh_token and len(parts) >= 3:
                refresh_token = parts[2]

            accounts.append({
                "email": email_val,
                "password": pass_val,
                "refresh_token": refresh_token,
                "client_id": client_id,
                "proxy": "",
            })

    if proxies and accounts:
        for idx, acc in enumerate(accounts):
            acc["proxy"] = proxies[idx % len(proxies)]

    return accounts


def get_oauth_access_token(refresh_token: str, client_id: str, proxy: str = "") -> str | None:
    """Exchange a refresh token and report the actual Microsoft rejection reason."""
    if not refresh_token or not client_id:
        print("\033[91m[!] [GRAPH API] Missing refresh token or Microsoft client ID.\033[0m")
        return None

    base_payload = {
        "client_id": client_id,
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
    }
    graph_payload = {
        **base_payload,
        "scope": "https://graph.microsoft.com/Mail.Read offline_access",
    }
    attempts = [
        (
            "consumers v2 (original scopes)",
            "https://login.microsoftonline.com/consumers/oauth2/v2.0/token",
            base_payload,
        ),
        (
            "common v2 (original scopes)",
            "https://login.microsoftonline.com/common/oauth2/v2.0/token",
            base_payload,
        ),
        (
            "consumers v2 (Graph Mail.Read)",
            "https://login.microsoftonline.com/consumers/oauth2/v2.0/token",
            graph_payload,
        ),
        (
            "common v2 (Graph Mail.Read)",
            "https://login.microsoftonline.com/common/oauth2/v2.0/token",
            graph_payload,
        ),
        (
            "legacy Microsoft account endpoint",
            "https://login.live.com/oauth20_token.srf",
            {
                **base_payload,
                "redirect_uri": "https://login.live.com/oauth20_desktop.srf",
            },
        ),
    ]

    failures: list[str] = []
    for req_proxies in _proxy_options(proxy):
        route = "proxy" if req_proxies else "direct"
        for label, url, payload in attempts:
            try:
                response = requests.post(url, data=payload, proxies=req_proxies, timeout=8)
                result = _response_json(response)
            except requests.RequestException as error:
                failures.append(f"{route}, {label}: network {type(error).__name__}: {error}")
                continue

            access_token = result.get("access_token")
            if response.status_code < 400 and isinstance(access_token, str) and access_token:
                return access_token
            failures.append(f"{route}, {label}: {_api_error(response, result)}")

    print("\033[91m[!] [GRAPH API] Microsoft OAuth rejected the refresh token:\033[0m")
    for failure in dict.fromkeys(failures):
        print(f"    - {failure}")
    return None


def fetch_verification_code_via_oauth(refresh_token: str, client_id: str, proxy: str = "", min_timestamp: float = 0.0) -> str | None:
    """Fetch recent DeepSeek email verification code exclusively via Microsoft Graph API."""
    access_token = get_oauth_access_token(refresh_token, client_id, proxy=proxy)
    if not access_token:
        print("\033[91m[!] [GRAPH API] Could not obtain OAuth access token.\033[0m")
        return None

    headers = {"Authorization": f"Bearer {access_token}"}
    for req_proxies in _proxy_options(proxy):
        try:
            response = requests.get(
                GRAPH_MESSAGES_URL,
                headers=headers,
                params={"$orderby": "receivedDateTime desc", "$top": 5},
                proxies=req_proxies,
                timeout=8,
            )
            result = _response_json(response)
            if response.status_code != 200:
                print(
                    "\033[93m[!] [GRAPH API] Inbox request rejected: "
                    f"{_api_error(response, result)}\033[0m"
                )
                continue
            messages = result.get("value", [])
            for msg in messages:
                recv_date = msg.get("receivedDateTime", "")
                msg_ts = parse_email_timestamp(recv_date)

                if min_timestamp > 0 and msg_ts < (min_timestamp - 15.0):
                    continue

                subject = str(msg.get("subject", "")).lower()
                body = msg.get("body", {}).get("content", "")
                if "deepseek" in subject or "deepseek" in body.lower() or "verify your account" in body.lower():
                    m = re.search(r"(?:code below|verify|code)[\s\S]{0,300}?\b(\d{6})\b", body, re.IGNORECASE)
                    code_found = m.group(1) if m else None
                    if not code_found:
                        m2 = re.search(r"\b\d{6}\b", body)
                        code_found = m2.group(0) if m2 else None

                    if code_found:
                        print(f"\033[92m[✓] [GRAPH API] Found NEW OTP Code {code_found} (Received: {recv_date})\033[0m")
                        return code_found
        except Exception as e:
            print(f"\033[93m[!] [GRAPH API] Request error: {e}\033[0m")
    return None


def list_recent_emails(account: dict[str, str], limit: int = 5) -> list[dict[str, str]] | None:
    """Fetch and return details of recent emails exclusively via Microsoft Graph API.
    Returns:
      list: list of email dicts (can be [] if 0 messages in inbox) if Graph API connects successfully (HTTP 200).
      None: if OAuth token acquisition or Graph API request fails.
    """
    proxy = account.get("proxy", "")

    if account.get("refresh_token") and account.get("client_id"):
        access_token = get_oauth_access_token(account["refresh_token"], account["client_id"], proxy=proxy)
        if access_token:
            for req_proxies in _proxy_options(proxy):
                try:
                    headers = {"Authorization": f"Bearer {access_token}"}
                    res = requests.get(
                        GRAPH_MESSAGES_URL,
                        headers=headers,
                        params={"$orderby": "receivedDateTime desc", "$top": limit},
                        proxies=req_proxies,
                        timeout=8,
                    )
                    m_data = _response_json(res)
                    if res.status_code == 200:
                        emails_found = []
                        for msg in m_data.get("value", []):
                            emails_found.append({
                                "subject": msg.get("subject", "(No Subject)"),
                                "sender": msg.get("from", {}).get("emailAddress", {}).get("address", "Unknown"),
                                "preview": msg.get("bodyPreview", "")[:120],
                                "received": msg.get("receivedDateTime", ""),
                            })
                        print(f"\033[92m[✓] [GRAPH API] Connected to inbox ({len(emails_found)} messages found):\033[0m")
                        for idx, em in enumerate(emails_found, 1):
                            print(f"    {idx}. Sender: {em['sender']} | Time: {em['received']} | Subject: {em['subject']}")
                        return emails_found
                    print(
                        "\033[91m[!] [GRAPH API] Inbox request rejected: "
                        f"{_api_error(res, m_data)}\033[0m"
                    )
                except Exception as e:
                    print(f"\033[93m[!] [GRAPH API] Request error: {e}\033[0m")

    print(f"\033[91m[!] [GRAPH API] Failed to connect to inbox for {account.get('email')}.\033[0m")
    return None


def get_latest_code(account: dict[str, str], min_timestamp: float = 0.0) -> str | None:
    """Retrieve latest 6-digit code received after min_timestamp exclusively via Microsoft Graph API."""
    proxy = account.get("proxy", "")
    if account.get("refresh_token") and account.get("client_id"):
        return fetch_verification_code_via_oauth(account["refresh_token"], account["client_id"], proxy=proxy, min_timestamp=min_timestamp)
    return None


def wait_for_verification_code(account: dict[str, str], timeout_seconds: int = 120, poll_interval: int = 10, min_timestamp: float = 0.0) -> str | None:
    """Continuously poll the account's inbox via Microsoft Graph API every poll_interval seconds waiting for the DeepSeek code."""
    print(f"\033[96m[*] [GRAPH API] Listening every {poll_interval}s for DeepSeek verification email ({account['email']})...\033[0m")

    start_time = time.time()
    poll_count = 0

    while time.time() - start_time < timeout_seconds:
        poll_count += 1
        elapsed = int(time.time() - start_time)
        print(f"\033[94m[*] [GRAPH API POLL #{poll_count} ({elapsed}s elapsed)] Querying Graph API for {account['email']}...\033[0m")

        list_recent_emails(account, limit=3)

        try:
            code = get_latest_code(account, min_timestamp=min_timestamp)
            if code:
                print(f"\033[92m[✓] DeepSeek OTP Code Received via Graph API: {code}\033[0m")
                return code
            time.sleep(poll_interval)
        except (KeyboardInterrupt, SystemExit):
            break
        except Exception as e:
            print(f"\033[93m[!] Graph API polling error: {e}\033[0m")
            time.sleep(poll_interval)
    return None
