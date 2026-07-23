"""Persistent Settings Manager for ProxySeek Launcher."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

# Formatting Constants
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

SETTINGS_FILE = Path(__file__).resolve().parent.parent.parent.parent / "data" / "settings.json"

DEFAULT_SETTINGS: dict[str, Any] = {
    "default_coding_agent": "codex",  # 'codex', 'opencode', 'chat', 'api'
    "limit_profile": "safe",  # 'safe', 'extreme', 'custom'
    "custom_context_window": 100000,
    "custom_auto_compact_token_limit": 60000,
    "custom_tool_output_limit": 8000,
}


def load_settings() -> dict[str, Any]:
    """Load settings from data/settings.json, merging missing defaults."""
    if not SETTINGS_FILE.is_file():
        return DEFAULT_SETTINGS.copy()

    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            merged = DEFAULT_SETTINGS.copy()
            merged.update(data)
            return merged
    except (OSError, json.JSONDecodeError):
        pass
    return DEFAULT_SETTINGS.copy()


def save_settings(settings: dict[str, Any]) -> None:
    """Save settings dictionary to data/settings.json."""
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")


def get_setting(key: str, default: Any = None) -> Any:
    """Get a single setting value."""
    settings = load_settings()
    return settings.get(key, default if default is not None else DEFAULT_SETTINGS.get(key))


def update_setting(key: str, value: Any) -> None:
    """Update and persist a single setting."""
    settings = load_settings()
    settings[key] = value
    save_settings(settings)


def configure_settings_menu() -> None:
    """Interactive Settings CLI menu for selecting default coding agent & configuring token limits."""
    while True:
        settings = load_settings()
        agent = settings.get("default_coding_agent", "codex").upper()
        profile = settings.get("limit_profile", "safe").upper()

        print(f"\n{BRIGHT_CYAN}{BOLD}===================================================={RESET}")
        print(f"{BRIGHT_CYAN}{BOLD}              ProxySeek Launcher Settings           {RESET}")
        print(f"{BRIGHT_CYAN}{BOLD}===================================================={RESET}\n")

        print(f" {BRIGHT_GREEN}{BOLD}1.{RESET} {BOLD}Default Coding Agent{RESET}    {DIM}(Current: {BRIGHT_GREEN}{agent}{RESET}{DIM}){RESET}")
        print(f" {BRIGHT_GREEN}{BOLD}2.{RESET} {BOLD}Token Limits Profile{RESET}    {DIM}(Current: {BRIGHT_GREEN}{profile}{RESET}{DIM}){RESET}")
        print(f" {BRIGHT_GREEN}{BOLD}3.{RESET} {BOLD}Custom Token Limits{RESET}     {DIM}(Configure context window & compaction){RESET}")
        print(f" {BRIGHT_GREEN}{BOLD}4.{RESET} {BOLD}View All Settings{RESET}")
        print(f" {BRIGHT_YELLOW}{BOLD}5.{RESET} {BOLD}Reset Settings to Defaults{RESET}")
        print(f" {BRIGHT_RED}{BOLD}0.{RESET} {BOLD}Back to Main Menu{RESET}\n")
        print(f"{BRIGHT_CYAN}----------------------------------------------------{RESET}")

        try:
            choice = input(f"{BRIGHT_CYAN}Choose an option [0-5]: {RESET}").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print(f"\n{BRIGHT_YELLOW}Settings closed.{RESET}")
            return

        if choice in {"0", "back", "b", "q", "exit"}:
            return
        elif choice == "1":
            print(f"\n{BRIGHT_CYAN}{BOLD}Select Default Coding Agent:{RESET}")
            print(f"  {BRIGHT_GREEN}1.{RESET} Codex (VS Code / CLI)")
            print(f"  {BRIGHT_GREEN}2.{RESET} OpenCode (CLI Agent)")
            print(f"  {BRIGHT_GREEN}3.{RESET} Interactive Chat (Terminal)")
            print(f"  {BRIGHT_GREEN}4.{RESET} Native HTTP API")
            c = input(f"\n{BRIGHT_CYAN}Choose agent [1-4]: {RESET}").strip()
            agents_map = {"1": "codex", "2": "opencode", "3": "chat", "4": "api"}
            selected = agents_map.get(c)
            if selected:
                update_setting("default_coding_agent", selected)
                print(f"\033[92m[✓] Default coding agent updated to: {selected.upper()}\033[0m")
            else:
                print(f"\033[91m[!] Invalid choice.\033[0m")
        elif choice == "2":
            print(f"\n{BRIGHT_CYAN}{BOLD}Select Token Limits Profile:{RESET}")
            print(f"  {BRIGHT_GREEN}1.{RESET} Safe (100k context / 60k compaction)")
            print(f"  {BRIGHT_GREEN}2.{RESET} Extreme (256k context / 140k compaction)")
            print(f"  {BRIGHT_GREEN}3.{RESET} Custom")
            c = input(f"\n{BRIGHT_CYAN}Choose profile [1-3]: {RESET}").strip()
            profiles_map = {"1": "safe", "2": "extreme", "3": "custom"}
            selected = profiles_map.get(c)
            if selected:
                update_setting("limit_profile", selected)
                print(f"\033[92m[✓] Token limits profile updated to: {selected.upper()}\033[0m")
            else:
                print(f"\033[91m[!] Invalid choice.\033[0m")
        elif choice == "3":
            print(f"\n{BRIGHT_CYAN}{BOLD}Configure Custom Token Limits:{RESET}")
            try:
                cw = input(f"Context Window Tokens (default: {settings.get('custom_context_window', 100000)}): ").strip()
                ac = input(f"Auto-Compact Token Limit (default: {settings.get('custom_auto_compact_token_limit', 60000)}): ").strip()
                to = input(f"Tool Output Limit (default: {settings.get('custom_tool_output_limit', 8000)}): ").strip()

                if cw:
                    update_setting("custom_context_window", int(cw))
                if ac:
                    update_setting("custom_auto_compact_token_limit", int(ac))
                if to:
                    update_setting("custom_tool_output_limit", int(to))
                update_setting("limit_profile", "custom")
                print(f"\033[92m[✓] Custom token limits saved & profile set to CUSTOM!\033[0m")
            except ValueError:
                print(f"\033[91m[!] Invalid token limit integer entered.\033[0m")
        elif choice == "4":
            print(f"\n{BRIGHT_CYAN}{BOLD}Current Settings Configuration:{RESET}")
            for k, v in settings.items():
                print(f"  {BOLD}{k:<35}{RESET} : {BRIGHT_GREEN}{v}{RESET}")
            try:
                input(f"\n{DIM}Press Enter to continue...{RESET}")
            except (EOFError, KeyboardInterrupt):
                pass
        elif choice == "5":
            save_settings(DEFAULT_SETTINGS)
            print(f"\033[92m[✓] Settings reset to default values!\033[0m")
