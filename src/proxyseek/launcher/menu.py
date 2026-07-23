"""Interactive Launcher Menu for ProxySeek Client & Bridge."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from proxyseek.launcher.profiles import (
    _activate_opencode_client,
    _choose_codex_limit_profile,
    _choose_openai_client,
    _install_codex_profile,
)
from proxyseek.launcher.settings import (
    configure_settings_menu,
    get_setting,
)
from proxyseek.launcher.status import (
    ACCOUNTS_DIR,
    _auto_next_account_label,
    _clear_screen,
    _server_environment,
    _show_accounts_status,
    _show_status,
)

ROOT = Path(__file__).resolve().parent.parent.parent.parent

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

COMMANDS = {
    "chat": [sys.executable, "-m", "proxyseek.cli.chat"],
    "api": [sys.executable, "src/proxyseek/server/api.py"],
    "openai": [sys.executable, "src/proxyseek/server/openai_compat.py"],
    "login": [sys.executable, "src/proxyseek/cloudflare/cookie_refresher.py"],
    "refresh": [sys.executable, "--manual", "src/proxyseek/cloudflare/cookie_refresher.py"],
    "bypass": [sys.executable, "--server", "src/proxyseek/cloudflare/cookie_refresher.py"],
}

MENU = (
    f"\n{BRIGHT_CYAN}{BOLD}===================================================={RESET}\n"
    f"{BRIGHT_CYAN}{BOLD}  ProxySeek v1.0.0 — AI Proxy & Local Bridge Client {RESET}\n"
    f"{BRIGHT_CYAN}{BOLD}===================================================={RESET}\n\n"
    f"{BRIGHT_GREEN}{BOLD} 1.{RESET} {BOLD}Interactive Chat{RESET}           "
    f"{DIM}(Terminal CLI chat interface){RESET}\n"
    f"{BRIGHT_GREEN}{BOLD} 2.{RESET} {BOLD}OpenAI Compatible Server{RESET}   "
    f"{DIM}(Choose Codex or OpenCode){RESET}\n"
    f"{BRIGHT_GREEN}{BOLD} 3.{RESET} {BOLD}Log In / Add Account{RESET}       "
    f"{DIM}(Auto-assigns fresh account profile){RESET}\n"
    f"{BRIGHT_GREEN}{BOLD} 4.{RESET} {BOLD}Cookie Refresh + CF Bypass{RESET} "
    f"{DIM}(Refreshes saved sessions through a clean browser){RESET}\n"
    f"{BRIGHT_GREEN}{BOLD} 5.{RESET} {BOLD}Show Setup Status{RESET}         "
    f"{DIM}(Verify environment & dependencies){RESET}\n"
    f"{BRIGHT_GREEN}{BOLD} 6.{RESET} {BOLD}Account Manager / Status{RESET}  "
    f"{DIM}(View active, suspended, & logged out accounts){RESET}\n"
    f"{BRIGHT_GREEN}{BOLD} 7.{RESET} {BOLD}Settings{RESET}                  "
    f"{DIM}(Default agent, token limits & preferences){RESET}\n"
    f"{BRIGHT_RED}{BOLD} 0.{RESET} {BOLD}Exit{RESET}                      "
    f"{DIM}(Quit launcher){RESET}\n\n"
    f"{BRIGHT_CYAN}----------------------------------------------------{RESET}\n"
)


def _run(command: str, account: str | None = None, extra_args: list[str] | None = None) -> None:
    environment = _server_environment()

    executable_map = {
        "chat": ["python", "-m", "proxyseek.cli.chat"],
        "api": ["uvicorn", "proxyseek.server.api:app", "--host", "127.0.0.1", "--port", "8000"],
        "openai": ["uvicorn", "proxyseek.server.openai_compat:app", "--host", "127.0.0.1", "--port", "8000"],
        "login": ["python", "-m", "proxyseek.cloudflare.cookie_refresher"],
        "refresh": ["python", "-m", "proxyseek.cloudflare.cookie_refresher"],
        "bypass": ["python", "-m", "proxyseek.cloudflare.cookie_refresher", "--server"],
    }

    cmd = executable_map.get(command)
    if not cmd:
        print(f"Unknown command: {command}")
        return

    if account:
        cmd.extend(["--account", account])
    if extra_args:
        cmd.extend(extra_args)

    if cmd[0] in ("python", "uvicorn"):
        cmd[0] = sys.executable

    print(f"\n{BRIGHT_CYAN}Starting {command}...{RESET}\n")
    try:
        subprocess.run(cmd, env=environment, check=False)
    except KeyboardInterrupt:
        print(f"\n{BRIGHT_YELLOW}Stopped {command}.{RESET}")


def _interactive_menu() -> None:
    choices = {
        "1": "chat",
        "2": "openai",
        "3": "login",
        "4": "refresh",
    }

    _clear_screen()
    while True:
        print(MENU)
        try:
            choice = input(f"{BRIGHT_CYAN}{BOLD}Choose an option [0-7]: {RESET}").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print(f"\n{BRIGHT_CYAN}Goodbye.{RESET}")
            return

        if choice in {"0", "q", "quit", "exit"}:
            print(f"{BRIGHT_CYAN}Goodbye.{RESET}")
            return
        if choice == "5":
            _clear_screen()
            _show_status()
            try:
                input(f"\n{DIM}Press Enter to return to menu...{RESET}")
            except (EOFError, KeyboardInterrupt):
                pass
            _clear_screen()
            continue
        if choice == "6":
            _clear_screen()
            _show_accounts_status()
            try:
                input(f"\n{DIM}Press Enter to return to menu...{RESET}")
            except (EOFError, KeyboardInterrupt):
                pass
            _clear_screen()
            continue
        if choice == "7":
            _clear_screen()
            configure_settings_menu()
            _clear_screen()
            continue

        command = choices.get(choice)
        if command is None:
            print(f"{BRIGHT_RED}Invalid option. Choose 0 through 7.{RESET}")
            continue

        codex_profile = None
        selected_client = None
        account = None
        extra_args = None

        if command == "openai":
            try:
                selected_client = _choose_openai_client()
                if selected_client == "codex":
                    codex_profile = _choose_codex_limit_profile()
            except (EOFError, KeyboardInterrupt):
                print(f"\n{BRIGHT_YELLOW}Cancelled.{RESET}")
                continue
            except ValueError as error:
                print(error)
                continue
        elif command == "refresh":
            managed_profiles = (
                sorted(
                    (
                        path.name
                        for path in ACCOUNTS_DIR.iterdir()
                        if path.is_dir() and (path / "cookies.json").is_file()
                    ),
                    key=str.lower,
                )
                if ACCOUNTS_DIR.is_dir()
                else []
            )
            if not managed_profiles:
                account = _auto_next_account_label()
                print(
                    f"{BRIGHT_YELLOW}No saved accounts exist yet. Opening DeepSeek "
                    f"sign-in for new profile {BOLD}{account}{RESET}"
                )
            else:
                print(f"\n{BRIGHT_CYAN}{BOLD}Select the saved account to refresh:{RESET}")
                for index, profile in enumerate(managed_profiles, 1):
                    print(f"  {index}. {profile}")
                try:
                    profile_index = int(input(f"{BRIGHT_CYAN}Saved account [1-{len(managed_profiles)}]: {RESET}").strip()) - 1
                except (EOFError, KeyboardInterrupt, ValueError):
                    print(f"{BRIGHT_YELLOW}Refresh cancelled.{RESET}")
                    continue
                if not 0 <= profile_index < len(managed_profiles):
                    print(f"{BRIGHT_RED}Invalid saved account selection.{RESET}")
                    continue

                account = managed_profiles[profile_index]
                print(f"{BRIGHT_CYAN}Refreshing saved account: {BOLD}{account}{RESET}")
        elif command == "login":
            print(f"\n{BRIGHT_CYAN}{BOLD}Select Account Addition Mode:{RESET}")
            print(f"  {BRIGHT_GREEN}1.{RESET} Single / Manual Browser Login")
            print(f"  {BRIGHT_GREEN}2.{RESET} Bulk Import from Microsoft Accounts (.txt)")
            mode = input(f"\n{BRIGHT_CYAN}Choose mode [1-2] (default 1): {RESET}").strip()
            if mode == "2":
                file_path = input(f"{BRIGHT_CYAN}Enter path to accounts file (default: data/email_accounts.txt): {RESET}").strip()
                if not file_path:
                    file_path = str(ROOT / "data" / "email_accounts.txt")

                proxy_file = input(f"{BRIGHT_CYAN}Enter path to proxies file (press Enter to auto-check proxies.txt/socks5.txt): {RESET}").strip()
                try:
                    from proxyseek.cloudflare.ms_auth import parse_microsoft_accounts
                    accounts_list = parse_microsoft_accounts(file_path, proxy_filepath=proxy_file if proxy_file else None)
                except Exception as err:
                    print(f"{BRIGHT_RED}Failed to read account file: {err}{RESET}")
                    continue

                if not accounts_list:
                    print(f"{BRIGHT_YELLOW}No valid accounts found in file.{RESET}")
                    continue

                print(f"\n{BRIGHT_GREEN}[✓] Loaded {len(accounts_list)} account(s) for bulk processing.{RESET}\n")
                for index, acc in enumerate(accounts_list, 1):
                    email = acc["email"]
                    pwd = acc["password"]
                    proxy = acc.get("proxy", "")
                    label = f"acc_{index}"

                    print(f"{BRIGHT_CYAN}----------------------------------------------------{RESET}")
                    print(f"{BRIGHT_GREEN}[{index}/{len(accounts_list)}] Logging in: {BOLD}{email}{RESET} (Profile: {label})")
                    if proxy:
                        print(f"  Proxy: {proxy}")

                    extra_args = ["--email", email, "--password", pwd]
                    if proxy:
                        extra_args.extend(["--proxy", proxy])

                    _run("login", account=label, extra_args=extra_args)
                    print(f"{BRIGHT_GREEN}[✓] Finished account {label} ({email}){RESET}\n")

                try:
                    input(f"\n{DIM}Bulk import completed. Press Enter to return to menu...{RESET}")
                except (EOFError, KeyboardInterrupt):
                    pass
                _clear_screen()
                continue

            account = _auto_next_account_label()
            print(f"{BRIGHT_CYAN}Assigning fresh account profile: {BOLD}{account}{RESET}")

        if command == "openai":
            if selected_client == "codex":
                try:
                    config_path, catalog_path, state_path, _ = _install_codex_profile(codex_profile)
                except (OSError, ValueError) as error:
                    print(f"Unable to install the Codex profile: {error}")
                    continue
                print(f"Codex profile '{CODEX_PROFILE_NAME}' is installed and active.")
                print(f"Codex config:  {config_path}")
                print(f"Model catalog: {catalog_path}")
                print(f"Profile state: {state_path}")
            elif selected_client == "opencode":
                if _activate_opencode_client() != 0:
                    continue

        _run(command, account=account, extra_args=extra_args)
        try:
            input(f"\n{DIM}Press Enter to return to menu...{RESET}")
        except (EOFError, KeyboardInterrupt):
            pass
        _clear_screen()
