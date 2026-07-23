"""Virtual environment, account status, and environment status inspection for ProxySeek."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent.parent.parent
COOKIE_FILE = ROOT / "data" / "cookies.json"
ACCOUNTS_DIR = ROOT / "data" / "accounts"

# ANSI Formatting Constants
RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
CYAN = "\033[36m"
BRIGHT_CYAN = "\033[96m"
GREEN = "\033[32m"
BRIGHT_GREEN = "\033[92m"
YELLOW = "\033[33m"
BRIGHT_YELLOW = "\033[93m"
RED = "\033[31m"
BRIGHT_RED = "\033[91m"


def _clear_screen() -> None:
    """Clear terminal screen and enable ANSI formatting on Windows."""
    if os.name == "nt":
        os.system("")
        os.system("cls")
    else:
        os.system("clear")


def _venv_python(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def _is_in_venv(venv_dir: Path) -> bool:
    """Check if the current Python process is running inside the given virtual environment."""
    return Path(sys.prefix).resolve() == venv_dir.resolve()


def _find_project_python() -> Path | None:
    """Find a usable local virtual-environment interpreter."""
    for name in (".venv", "venv", "env"):
        candidate = _venv_python(ROOT / name)
        if candidate.is_file():
            return candidate
    return None


def _ensure_project_venv() -> None:
    """Ensure a project virtual environment (.venv) exists and relaunch under it."""
    project_python = _find_project_python()

    if project_python is None:
        venv_dir = ROOT / ".venv"
        print(f"Creating virtual environment in {venv_dir}...", flush=True)
        try:
            subprocess.run(
                [sys.executable, "-m", "venv", str(venv_dir)],
                cwd=ROOT,
                check=True,
            )
        except subprocess.CalledProcessError as err:
            raise SystemExit(f"Failed to create virtual environment in {venv_dir}: {err}") from err
        project_python = _venv_python(venv_dir)

    venv_dir = project_python.parent.parent.resolve()
    if not _is_in_venv(venv_dir):
        print(
            f"Using detected virtual environment: {venv_dir}",
            flush=True,
        )
        try:
            completed = subprocess.run(
                [str(project_python), str(ROOT / "main.py"), *sys.argv[1:]],
                cwd=ROOT,
                check=False,
            )
            raise SystemExit(completed.returncode)
        except KeyboardInterrupt:
            raise SystemExit(130) from None

    if importlib.util.find_spec("proxyseek") is None:
        print("Installing project packages in virtual environment...", flush=True)
        try:
            subprocess.run(
                [sys.executable, "-m", "pip", "install", "-e", "."],
                cwd=ROOT,
                check=True,
            )
            importlib.invalidate_caches()
        except subprocess.CalledProcessError as err:
            print(f"Warning: automatic pip install failed: {err}", file=sys.stderr)


def _token_from_cookies(path: Path = COOKIE_FILE) -> str | None:
    """Read the captured token without ever displaying its value."""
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


def _auto_next_account_label() -> str:
    ACCOUNTS_DIR.mkdir(parents=True, exist_ok=True)
    existing = {item.name for item in ACCOUNTS_DIR.iterdir() if item.is_dir()}
    index = 1
    while f"acc_{index}" in existing:
        index += 1
    return f"acc_{index}"


def _managed_account_paths() -> list[Path]:
    if not ACCOUNTS_DIR.is_dir():
        return []
    return [
        cookie_path
        for account_dir in sorted(ACCOUNTS_DIR.iterdir(), key=lambda path: path.name.lower())
        if account_dir.is_dir()
        and (cookie_path := account_dir / "cookies.json").is_file()
        and _token_from_cookies(cookie_path) is not None
    ]


def _inspect_account_file(label: str, path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {
            "label": label,
            "status": "LOGGED_OUT",
            "status_str": f"{BRIGHT_YELLOW}LOGGED OUT{RESET}",
            "cf_str": "No",
            "mtime_str": "N/A",
            "reason": "",
        }

    mtime = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {
            "label": label,
            "status": "LOGGED_OUT",
            "status_str": f"{BRIGHT_YELLOW}INVALID FILE{RESET}",
            "cf_str": "No",
            "mtime_str": mtime,
            "reason": "Corrupt cookies.json",
        }

    is_suspended = payload.get("suspended") is True
    reason = payload.get("suspension_reason", "")
    cookies = payload.get("cookies", {})
    user_token = cookies.get("userToken")
    has_cf = bool(cookies.get("cf_clearance"))

    cf_str = f"{BRIGHT_GREEN}Yes{RESET}" if has_cf else f"{DIM}No{RESET}"

    has_token = False
    if isinstance(user_token, str) and user_token:
        try:
            decoded = json.loads(user_token)
            has_token = bool(decoded.get("value") if isinstance(decoded, dict) else decoded)
        except json.JSONDecodeError:
            has_token = True

    if is_suspended:
        status = "SUSPENDED"
        status_str = f"{BRIGHT_RED}SUSPENDED{RESET}"
    elif has_token:
        status = "ACTIVE"
        status_str = f"{BRIGHT_GREEN}ACTIVE{RESET}"
    else:
        status = "LOGGED_OUT"
        status_str = f"{BRIGHT_YELLOW}LOGGED OUT{RESET}"

    return {
        "label": label,
        "status": status,
        "status_str": status_str,
        "cf_str": cf_str,
        "mtime_str": mtime,
        "reason": reason if is_suspended else "",
    }


def _show_accounts_status() -> None:
    ACCOUNTS_DIR.mkdir(parents=True, exist_ok=True)
    accounts_info = []

    account_dirs = sorted(
        [d for d in ACCOUNTS_DIR.iterdir() if d.is_dir()],
        key=lambda d: d.name.lower(),
    )

    for account_dir in account_dirs:
        cookie_file = account_dir / "cookies.json"
        accounts_info.append(_inspect_account_file(account_dir.name, cookie_file))

    if COOKIE_FILE.is_file():
        accounts_info.append(_inspect_account_file("default", COOKIE_FILE))

    print(f"\n{BRIGHT_CYAN}{BOLD}===================================================={RESET}")
    print(f"{BRIGHT_CYAN}{BOLD}         ProxySeek Multi-Account Overview          {RESET}")
    print(f"{BRIGHT_CYAN}{BOLD}===================================================={RESET}\n")

    if not accounts_info:
        print(f" {BRIGHT_YELLOW}No accounts found. Use option 4 to log in to an account.{RESET}\n")
        print(f"{BRIGHT_CYAN}----------------------------------------------------{RESET}")
        return

    active_cnt = 0
    suspended_cnt = 0
    logged_out_cnt = 0

    print(f" {BOLD}{'Account Label':<16} {'Status':<16} {'CF Cookie':<14} {'Last Updated'}{RESET}")
    print(f" {CYAN}------------------------------------------------------------{RESET}")

    for acc in accounts_info:
        label = acc["label"]
        status = acc["status"]
        status_str = acc["status_str"]
        cf_str = acc["cf_str"]
        mtime_str = acc["mtime_str"]
        reason = acc["reason"]

        if status == "ACTIVE":
            active_cnt += 1
        elif status == "SUSPENDED":
            suspended_cnt += 1
        else:
            logged_out_cnt += 1

        print(f" {BOLD}{label:<16}{RESET} {status_str:<25} {cf_str:<14} {DIM}{mtime_str}{RESET}")
        if reason:
            print(f"   {DIM}└─ Details: {reason}{RESET}")

    print(f"\n {CYAN}------------------------------------------------------------{RESET}")
    print(
        f" {BOLD}Summary:{RESET} Total: {len(accounts_info)} | "
        f"Active: {BRIGHT_GREEN}{active_cnt}{RESET} | "
        f"Suspended: {BRIGHT_RED}{suspended_cnt}{RESET} | "
        f"Logged Out: {BRIGHT_YELLOW}{logged_out_cnt}{RESET}"
    )
    print(f"{BRIGHT_CYAN}===================================================={RESET}")


def _server_environment() -> dict[str, str]:
    """Supply the captured login token to servers when .env does not."""
    environment = os.environ.copy()
    if not environment.get("DEEPSEEK_AUTH_TOKEN"):
        token = _token_from_cookies()
        if token:
            environment["DEEPSEEK_AUTH_TOKEN"] = token
            print("Authentication: loaded securely from data/cookies.json")
        elif managed_count := len(_managed_account_paths()):
            print(f"Authentication: found {managed_count} authorized managed account(s)")
        else:
            print(
                "Warning: no authentication token was found. Use menu option 4 before sending API requests."
            )
    return environment


def _show_status() -> None:
    venv = _find_project_python()

    print(f"\n{BRIGHT_CYAN}{BOLD}ProxySeek v1.0.0 Status{RESET}")
    print(f"{BRIGHT_CYAN}----------------------------------------------------{RESET}")
    print(f"Project:       {ROOT}")
    print(f"Python:        {sys.executable}")

    if venv:
        print(f"Virtual env:   {venv.parent.parent}")
    else:
        print(f"Virtual env:   {BRIGHT_YELLOW}not created (run launcher to setup){RESET}")

    if importlib.util.find_spec("proxyseek") is not None:
        print(f"Package:       {BRIGHT_GREEN}installed{RESET}")
    else:
        print(f"Package:       {BRIGHT_YELLOW}not installed in this environment{RESET}")

    if COOKIE_FILE.is_file():
        print(f"Cookies file:  {BRIGHT_GREEN}{COOKIE_FILE}{RESET}")
    else:
        print(f"Cookies file:  {DIM}missing{RESET}")

    token = _token_from_cookies()
    if token:
        print(f"Login token:   {BRIGHT_GREEN}captured{RESET}")
    else:
        print(f"Login token:   {DIM}missing{RESET}")

    managed_count = len(_managed_account_paths())
    print(f"Managed accounts: {BRIGHT_GREEN if managed_count else DIM}{managed_count}{RESET}")

    env_file = ROOT / ".env"
    if env_file.is_file():
        print(f"Environment:   {BRIGHT_GREEN}{env_file}{RESET}")
    else:
        print(f"Environment:   {DIM}not found{RESET}")

    print(f"{BRIGHT_CYAN}----------------------------------------------------{RESET}\n")
