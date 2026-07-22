"""Convenient launcher for proxyseek's chat and server tools.

Run ``python main.py`` from any Python installation.  The launcher finds the
project's virtual environment, restarts itself with that interpreter, and
then displays an interactive menu.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import tomllib

ROOT = Path(__file__).resolve().parent
COOKIE_FILE = ROOT / "data" / "cookies.json"
ACCOUNTS_DIR = ROOT / "data" / "accounts"
CODEX_PROFILE_NAME = "deepseek-local"
CODEX_DEFAULT_LIMIT_PROFILE = "safe"
CODEX_LIMIT_PROFILES: dict[str, dict[str, int]] = {
    "safe": {
        "context_window": 100000,
        "auto_compact_token_limit": 60000,
        "effective_context_window_percent": 80,
        "tool_output_limit": 8000,
    },
    "extreme": {
        "context_window": 256000,
        "auto_compact_token_limit": 140000,
        "effective_context_window_percent": 90,
        "tool_output_limit": 20000,
    },
}
CODEX_ROOT_LABEL = "deepseek-local managed defaults"
CODEX_PROVIDER_LABEL = "deepseek-local managed provider"
CODEX_PROFILE_LABEL = "deepseek-local managed profile"
CODEX_ROOT_KEYS = (
    "model",
    "model_provider",
    "model_reasoning_effort",
    "model_context_window",
    "model_auto_compact_token_limit",
    "model_auto_compact_token_limit_scope",
    "tool_output_token_limit",
    "model_catalog_json",
)
_TOML_TABLE_PATTERN = re.compile(r"(?m)^[ \t]*\[\[?[^\r\n\]]+\]\]?[ \t]*(?:#.*)?(?:\r?\n|$)")

# ANSI Color & Style Formatting Constants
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


def _same_file(first: Path, second: Path) -> bool:
    try:
        return os.path.samefile(first, second)
    except (FileNotFoundError, OSError):
        return first.resolve() == second.resolve()


def _find_project_python() -> Path | None:
    """Find a usable local virtual-environment interpreter."""
    for name in (".venv", "venv", "env"):
        candidate = _venv_python(ROOT / name)
        if candidate.is_file():
            return candidate.resolve()
    return None


def _ensure_project_venv() -> None:
    """Relaunch under the local venv before importing project packages."""
    project_python = _find_project_python()
    current_python = Path(sys.executable).resolve()

    if project_python is not None:
        if _same_file(project_python, current_python):
            return
        print(
            f"Using detected virtual environment: {project_python.parent.parent}",
            flush=True,
        )
        try:
            completed = subprocess.run(
                [str(project_python), str(Path(__file__).resolve()), *sys.argv[1:]],
                cwd=ROOT,
                check=False,
            )
            raise SystemExit(completed.returncode)
        except KeyboardInterrupt:
            raise SystemExit(130) from None

    if sys.prefix != sys.base_prefix and importlib.util.find_spec("proxyseek") is not None:
        return

    raise SystemExit(f"No project virtual environment was found. Expected .venv, venv, or env inside {ROOT}.")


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


def _codex_home() -> Path:
    configured = os.environ.get("CODEX_HOME")
    path = Path(configured).expanduser() if configured else Path.home() / ".codex"
    return path.resolve()


def _codex_state_path(codex_home: Path) -> Path:
    return codex_home / f"{CODEX_PROFILE_NAME}.state.json"


def _normalize_codex_limit_profile(profile_name: str) -> str:
    normalized = profile_name.strip().lower()
    if normalized not in CODEX_LIMIT_PROFILES:
        choices = ", ".join(sorted(CODEX_LIMIT_PROFILES))
        raise ValueError(f"Unknown Codex limit profile {profile_name!r}; choose {choices}.")
    return normalized


def _load_codex_limit_profile(codex_home: Path) -> tuple[str, dict[str, int]]:
    state_path = _codex_state_path(codex_home)
    if not state_path.is_file():
        name = CODEX_DEFAULT_LIMIT_PROFILE
        return name, CODEX_LIMIT_PROFILES[name]

    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        raw_name = state["profile"]
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as error:
        raise ValueError(f"Invalid Codex profile state in {state_path}: {error}") from error
    if not isinstance(raw_name, str):
        raise ValueError(f"Invalid Codex profile state in {state_path}: profile must be text.")
    name = _normalize_codex_limit_profile(raw_name)
    return name, CODEX_LIMIT_PROFILES[name]


def _managed_block(label: str, body: str) -> str:
    return f"# BEGIN {label}\n{body.rstrip()}\n# END {label}"


def _upsert_managed_block(content: str, label: str, body: str) -> str:
    """Replace one launcher-owned TOML block without changing user settings."""
    begin = f"# BEGIN {label}"
    end = f"# END {label}"
    start = content.find(begin)
    finish = content.find(end)
    block = _managed_block(label, body)

    if (start == -1) != (finish == -1):
        raise ValueError(f"Codex config contains an incomplete {label!r} block.")
    if start != -1:
        finish += len(end)
        return f"{content[:start]}{block}{content[finish:]}"

    prefix = content.rstrip()
    return f"{prefix}\n\n{block}\n" if prefix else f"{block}\n"


def _remove_managed_block(content: str, label: str) -> str:
    """Remove one launcher-owned block while preserving all user settings."""
    begin = f"# BEGIN {label}"
    end = f"# END {label}"
    start = content.find(begin)
    finish = content.find(end)

    if (start == -1) != (finish == -1):
        raise ValueError(f"Codex config contains an incomplete {label!r} block.")
    if start == -1:
        return content

    finish += len(end)
    before = content[:start].rstrip()
    after = content[finish:].lstrip("\r\n")
    if before and after:
        return f"{before}\n\n{after}"
    if before:
        return f"{before}\n"
    return after


def _remove_toml_table(content: str, table_name: str) -> str:
    """Remove all exact instances of one launcher-owned TOML table."""
    header = re.compile(rf"(?m)^[ \t]*\[{re.escape(table_name)}\][ \t]*(?:#.*)?(?:\r?\n|$)")
    while match := header.search(content):
        next_table = _TOML_TABLE_PATTERN.search(content, match.end())
        finish = next_table.start() if next_table else len(content)
        before = content[: match.start()].rstrip()
        after = content[finish:].lstrip("\r\n")
        if before and after:
            content = f"{before}\n\n{after}"
        elif before:
            content = f"{before}\n"
        else:
            content = after
    return content


def _split_root_config(content: str) -> tuple[str, str]:
    """Remove launcher-owned root keys and split them from TOML tables."""
    first_table = _TOML_TABLE_PATTERN.search(content)
    if first_table:
        root = content[: first_table.start()]
        tables = content[first_table.start() :]
    else:
        root = content
        tables = ""

    key_names = "|".join(re.escape(key) for key in CODEX_ROOT_KEYS)
    assignments = re.compile(rf"(?m)^[ \t]*(?:{key_names})[ \t]*=.*(?:\r?\n|$)")
    return assignments.sub("", root).rstrip(), tables.lstrip("\r\n")


def _activate_codex_config(
    content: str,
    root_body: str,
    provider_body: str,
) -> str:
    """Activate DeepSeek in standard Codex config without replacing other settings."""
    for label in (CODEX_ROOT_LABEL, CODEX_PROVIDER_LABEL, CODEX_PROFILE_LABEL):
        content = _remove_managed_block(content, label)

    # Migrate both current launcher output and legacy Codex profile tables.
    content = _remove_toml_table(content, "model_providers.deepseek-local")
    content = _remove_toml_table(content, "profiles.deepseek-local")
    root, tables = _split_root_config(content)

    root_sections = [section for section in (root, _managed_block(CODEX_ROOT_LABEL, root_body)) if section]
    activated = "\n\n".join(root_sections)
    if tables:
        activated = f"{activated}\n\n{tables}" if activated else tables
    activated = _upsert_managed_block(
        activated,
        CODEX_PROVIDER_LABEL,
        provider_body,
    )
    return f"{activated.rstrip()}\n"


def _write_text_if_changed(path: Path, content: str) -> None:
    if path.is_file() and path.read_text(encoding="utf-8") == content:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(content, encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _codex_model(
    slug: str,
    display_name: str,
    description: str,
    default_effort: str,
    priority: int,
    limits: dict[str, int],
) -> dict[str, Any]:
    levels = [
        {"effort": "low", "description": "Fast"},
        {"effort": "medium", "description": "Balanced"},
        {"effort": "high", "description": "Thorough"},
    ]
    return {
        "slug": slug,
        "display_name": display_name,
        "description": description,
        "default_reasoning_level": default_effort,
        "supported_reasoning_levels": levels,
        "shell_type": "shell_command",
        "visibility": "list",
        "supported_in_api": True,
        "priority": priority,
        "availability_nux": None,
        "upgrade": None,
        "base_instructions": "You are a coding agent working with a local runtime operator.",
        "model_messages": {
            "instructions_template": (
                "You are a coding agent working with a local runtime operator.\n\n{{ personality }}"
            ),
            "instructions_variables": {
                "personality_default": "",
                "personality_friendly": "Be friendly and collaborative.",
                "personality_pragmatic": "Be concise, pragmatic, and rigorous.",
            },
            "approvals": None,
        },
        "include_skills_usage_instructions": False,
        "supports_reasoning_summaries": False,
        "default_reasoning_summary": "none",
        "support_verbosity": True,
        "default_verbosity": "low",
        "apply_patch_tool_type": "freeform",
        "web_search_tool_type": "text_and_image",
        "truncation_policy": {"mode": "tokens", "limit": limits["tool_output_limit"]},
        "supports_parallel_tool_calls": False,
        "supports_image_detail_original": False,
        "context_window": limits["context_window"],
        "max_context_window": limits["context_window"],
        "auto_compact_token_limit": limits["auto_compact_token_limit"],
        "effective_context_window_percent": limits["effective_context_window_percent"],
        "experimental_supported_tools": [],
        "input_modalities": ["text", "image"],
        "supports_search_tool": False,
        "use_responses_lite": False,
        "model": slug,
        "displayName": display_name,
        "defaultReasoningEffort": default_effort,
        "supportedReasoningEfforts": [
            {"reasoningEffort": item["effort"], "description": item["description"]} for item in levels
        ],
    }


def _validate_codex_catalog(
    catalog: dict[str, Any],
    default_model: str,
    limits: dict[str, int],
) -> None:
    context_window = limits["context_window"]
    auto_compact = limits["auto_compact_token_limit"]
    effective_percent = limits["effective_context_window_percent"]
    tool_output_limit = limits["tool_output_limit"]
    if context_window <= 0 or not 0 < auto_compact < context_window:
        raise ValueError("Codex profile context and auto-compaction limits are invalid.")
    if not 0 < effective_percent <= 100 or tool_output_limit <= 0:
        raise ValueError("Codex profile effective-context or tool-output limit is invalid.")

    models = catalog.get("models")
    if not isinstance(models, list) or not models:
        raise ValueError("Codex model catalog must contain at least one model.")
    slugs = [model.get("slug") for model in models if isinstance(model, dict)]
    if len(slugs) != len(models) or any(not isinstance(slug, str) or not slug for slug in slugs):
        raise ValueError("Every Codex catalog model must have a stable slug.")
    if len(slugs) != len(set(slugs)):
        raise ValueError("Codex catalog model slugs must be unique.")
    if default_model not in slugs:
        raise ValueError("The configured default model is missing from the Codex catalog.")

    for model in models:
        expected = {
            "context_window": context_window,
            "max_context_window": context_window,
            "auto_compact_token_limit": auto_compact,
            "effective_context_window_percent": effective_percent,
        }
        if any(model.get(key) != value for key, value in expected.items()):
            raise ValueError(f"Codex limits are inconsistent for model {model['slug']}.")
        if model.get("truncation_policy") != {"mode": "tokens", "limit": tool_output_limit}:
            raise ValueError(f"Codex truncation limit is inconsistent for model {model['slug']}.")


def _install_codex_profile(profile_name: str | None = None) -> tuple[Path, Path, Path, Path | None]:
    """Create the CLI profile and safely activate it for Codex GUI clients."""
    codex_home = _codex_home()
    config_path = codex_home / "config.toml"
    profile_path = codex_home / f"{CODEX_PROFILE_NAME}.config.toml"
    catalog_path = codex_home / f"{CODEX_PROFILE_NAME}.models.json"
    state_path = _codex_state_path(codex_home)
    codex_home.mkdir(parents=True, exist_ok=True)

    if profile_name is None:
        selected_profile, limits = _load_codex_limit_profile(codex_home)
    else:
        selected_profile = _normalize_codex_limit_profile(profile_name)
        limits = CODEX_LIMIT_PROFILES[selected_profile]

    chat_model = _codex_model(
        "gpt-5.5",
        "DeepSeek Chat (Local)",
        "DeepSeek Chat through the local web bridge.",
        "medium",
        1,
        limits,
    )
    expert_model = _codex_model(
        "gpt-5.6-sol",
        "DeepSeek Expert (Local)",
        "DeepSeek Expert through the local web bridge.",
        "high",
        2,
        limits,
    )
    catalog_posix = catalog_path.as_posix()
    catalog = {
        "models": [chat_model, expert_model],
        "defaultModel": chat_model,
        "source": "deepseek-local-catalog",
        "model_catalog_json": catalog_posix,
    }
    _validate_codex_catalog(catalog, "gpt-5.5", limits)
    _write_text_if_changed(
        catalog_path,
        json.dumps(catalog, indent=2, ensure_ascii=False) + "\n",
    )

    catalog_toml = json.dumps(catalog_posix)
    provider_body = "\n".join(
        [
            "[model_providers.deepseek-local]",
            'name = "DeepSeek Local Bridge"',
            'base_url = "http://127.0.0.1:8000/v1"',
            'wire_api = "responses"',
            "requires_openai_auth = false",
        ]
    )
    root_body = "\n".join(
        [
            'model = "gpt-5.5"',
            'model_provider = "deepseek-local"',
            'model_reasoning_effort = "medium"',
            f"model_context_window = {limits['context_window']}",
            f"model_auto_compact_token_limit = {limits['auto_compact_token_limit']}",
            'model_auto_compact_token_limit_scope = "total"',
            f"tool_output_token_limit = {limits['tool_output_limit']}",
            f"model_catalog_json = {catalog_toml}",
        ]
    )
    runtime_config = f"{root_body}\n\n{provider_body}\n"
    standalone_profile = (
        f"# DeepSeek local CLI profile. Loaded on top of ~/.codex/config.toml.\n{runtime_config}"
    )
    _write_text_if_changed(profile_path, standalone_profile)

    config = config_path.read_text(encoding="utf-8") if config_path.is_file() else ""
    activated = _activate_codex_config(config, root_body, provider_body)
    # Validate the complete merged document before backing up or replacing it.
    tomllib.loads(activated)

    backup_path: Path | None = None
    if activated != config:
        if config_path.is_file():
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            backup_path = config_path.with_name(f"config.toml.{CODEX_PROFILE_NAME}.backup-{stamp}")
            shutil.copy2(config_path, backup_path)
        _write_text_if_changed(config_path, activated)

    _write_text_if_changed(
        state_path,
        json.dumps({"profile": selected_profile}, indent=2) + "\n",
    )

    return config_path, profile_path, catalog_path, backup_path


def _activate_codex_clients(profile_name: str | None = None) -> int:
    try:
        config_path, profile_path, catalog_path, backup_path = _install_codex_profile(profile_name)
        selected_profile, _ = _load_codex_limit_profile(_codex_home())
    except (OSError, ValueError) as error:
        print(f"Unable to install the Codex profile: {error}")
        return 1

    print(f"Codex provider '{CODEX_PROFILE_NAME}' is installed and active.")
    print(f"Limits profile: {selected_profile}")
    print(f"Active config: {config_path}")
    print(f"Profile file:  {profile_path}")
    print(f"Model catalog: {catalog_path}")
    print(f"Profile state: {_codex_state_path(_codex_home())}")
    if backup_path is not None:
        print(f"Config backup: {backup_path}")
    print(f"Codex CLI profile: codex --profile {CODEX_PROFILE_NAME}")
    print("Codex app/VS Code: restart or reload, then open a new task.")
    return 0


COMMANDS: dict[str, tuple[str, list[str]]] = {
    "chat": ("Interactive terminal chat", ["-m", "proxyseek.cli.chat"]),
    "api": ("Native HTTP API", ["-m", "proxyseek.server.app"]),
    "codex": (
        "Codex-compatible OpenAI Responses API",
        ["-m", "proxyseek.server.openai_compat.app"],
    ),
    "login": (
        "Refresh login cookies in a visible browser",
        ["-m", "proxyseek.cloudflare.cookie_refresher", "--manual"],
    ),
    "refresh": (
        "Routine Cloudflare cookie refresh",
        ["-m", "proxyseek.cloudflare.cookie_refresher"],
    ),
    "bypass": (
        "Standalone Cloudflare bypass server",
        ["-m", "proxyseek.cloudflare.bypass_server"],
    ),
}


def _run(name: str, codex_profile: str | None = None, account: str | None = None) -> int:
    label, configured_arguments = COMMANDS[name]
    arguments = list(configured_arguments)
    if name == "login" and account:
        arguments.extend(["--account", account])
    environment = os.environ.copy()

    if name == "codex":
        activation_result = _activate_codex_clients(codex_profile)
        if activation_result != 0:
            return activation_result

    if name in {"api", "codex"}:
        environment = _server_environment()

    print(f"\nStarting {label}...")
    if name == "api":
        port = environment.get("FASTAPI_SERVER_PORT", "8018")
        print(f"API:  http://127.0.0.1:{port}")
        print(f"Docs: http://127.0.0.1:{port}/docs")
    elif name == "codex":
        port = environment.get("CODEX_COMPAT_PORT", "8000")
        print(f"Codex Responses API: http://127.0.0.1:{port}/v1")
    elif name == "bypass":
        port = environment.get("SERVER_PORT", "8000")
        print(f"Bypass server: http://127.0.0.1:{port}")

    print("Press Ctrl+C to stop and return to the launcher.\n")
    try:
        completed = subprocess.run(
            [sys.executable, *arguments],
            cwd=ROOT,
            env=environment,
            check=False,
        )
        return completed.returncode
    except KeyboardInterrupt:
        print("\nStopped.")
        return 130


def _show_status() -> None:
    token_present = _token_from_cookies() is not None
    managed_count = len(_managed_account_paths())
    package_present = importlib.util.find_spec("proxyseek") is not None

    ok_tag = f"{BRIGHT_GREEN}installed{RESET}" if package_present else f"{BRIGHT_RED}not installed{RESET}"
    cookie_tag = f"{BRIGHT_GREEN}found{RESET}" if COOKIE_FILE.is_file() else f"{BRIGHT_RED}missing{RESET}"
    token_tag = f"{BRIGHT_GREEN}present{RESET}" if token_present else f"{BRIGHT_YELLOW}missing{RESET}"
    env_tag = f"{BRIGHT_GREEN}found{RESET}" if (ROOT / ".env").is_file() else f"{DIM}not found{RESET}"

    print(f"\n{BRIGHT_CYAN}{BOLD}ProxySeek v1.0.0 Status{RESET}")
    print(f"{CYAN}----------------------------------------------------{RESET}")
    print(f"{BOLD}Project:{RESET}       {ROOT}")
    print(f"{BOLD}Python:{RESET}        {sys.executable}")
    print(f"{BOLD}Virtual env:{RESET}   {sys.prefix}")
    print(f"{BOLD}Package:{RESET}       {ok_tag}")
    package_present = importlib.util.find_spec("proxyseek") is not None

    ok_tag = f"{BRIGHT_GREEN}installed{RESET}" if package_present else f"{BRIGHT_RED}not installed{RESET}"
    cookie_tag = f"{BRIGHT_GREEN}found{RESET}" if COOKIE_FILE.is_file() else f"{BRIGHT_RED}missing{RESET}"
    token_tag = f"{BRIGHT_GREEN}present{RESET}" if token_present else f"{BRIGHT_YELLOW}missing{RESET}"
    env_tag = f"{BRIGHT_GREEN}found{RESET}" if (ROOT / ".env").is_file() else f"{DIM}not found{RESET}"

    print(f"\n{BRIGHT_CYAN}{BOLD}ProxySeek v1.0.0 Status{RESET}")
    print(f"{CYAN}----------------------------------------------------{RESET}")
    print(f"{BOLD}Project:{RESET}       {ROOT}")
    print(f"{BOLD}Python:{RESET}        {sys.executable}")
    print(f"{BOLD}Virtual env:{RESET}   {sys.prefix}")
    print(f"{BOLD}Package:{RESET}       {ok_tag}")
    print(f"{BOLD}Cookies file:{RESET}  {cookie_tag}")
    print(f"{BOLD}Login token:{RESET}   {token_tag}")
    print(f"{BOLD}Managed accounts:{RESET} {managed_count}")
    print(f"{BOLD}Environment:{RESET}   {env_tag}")
    print(f"{CYAN}----------------------------------------------------{RESET}")


MENU = (
    f"\n{BRIGHT_CYAN}{BOLD}===================================================={RESET}\n"
    f"{BRIGHT_CYAN}{BOLD}  ProxySeek v1.0.0 — AI Proxy & Local Bridge Client {RESET}\n"
    f"{BRIGHT_CYAN}{BOLD}===================================================={RESET}\n\n"
    f"{BRIGHT_GREEN}{BOLD} 1.{RESET} {BOLD}Interactive Chat{RESET}           "
    f"{DIM}(Terminal CLI chat interface){RESET}\n"
    f"{BRIGHT_GREEN}{BOLD} 2.{RESET} {BOLD}Native HTTP API{RESET}            "
    f"{DIM}(FastAPI endpoint on port 8000){RESET}\n"
    f"{BRIGHT_GREEN}{BOLD} 3.{RESET} {BOLD}Codex Responses API{RESET}    "
    f"{DIM}(OpenAI Responses bridge for Codex/VS Code){RESET}\n"
    f"{BRIGHT_GREEN}{BOLD} 4.{RESET} {BOLD}Log In / Add Account{RESET}       "
    f"{DIM}(Auto-assigns fresh account profile){RESET}\n"
    f"{BRIGHT_GREEN}{BOLD} 5.{RESET} {BOLD}Cloudflare Cookie Refresh{RESET}  "
    f"{DIM}(Routine cf_clearance refresh){RESET}\n"
    f"{BRIGHT_GREEN}{BOLD} 6.{RESET} {BOLD}Standalone Bypass Server{RESET}   "
    f"{DIM}(Headless Cloudflare bypass daemon){RESET}\n"
    f"{BRIGHT_GREEN}{BOLD} 7.{RESET} {BOLD}Show Setup Status{RESET}         "
    f"{DIM}(Verify environment & dependencies){RESET}\n"
    f"{BRIGHT_GREEN}{BOLD} 8.{RESET} {BOLD}Account Manager / Status{RESET}  "
    f"{DIM}(View active, suspended, & logged out accounts){RESET}\n"
    f"{BRIGHT_RED}{BOLD} 0.{RESET} {BOLD}Exit{RESET}                      "
    f"{DIM}(Quit launcher){RESET}\n\n"
    f"{BRIGHT_CYAN}----------------------------------------------------{RESET}\n"
)


def _choose_codex_limit_profile() -> str | None:
    print(f"\n{BRIGHT_CYAN}{BOLD}Codex Limits Profile{RESET}")
    print(f"{BRIGHT_GREEN}{BOLD}1. Safe{RESET}    {DIM}(100,000 context / 60,000 auto-compaction){RESET}")
    print(f"{BRIGHT_GREEN}{BOLD}2. Extreme{RESET} {DIM}(256,000 context / 140,000 auto-compaction){RESET}")
    print(f"{DIM}Enter. Reapply last selected profile{RESET}")
    choice = input(f"{BRIGHT_CYAN}Choose a limits profile [1/2]: {RESET}").strip().lower()
    if choice in {"", "current", "last"}:
        return None
    if choice in {"1", "safe"}:
        return "safe"
    if choice in {"2", "extreme"}:
        return "extreme"
    raise ValueError(f"{BRIGHT_RED}Invalid limits profile choice.{RESET}")


def _interactive_menu() -> None:
    choices = {
        "1": "chat",
        "2": "api",
        "3": "codex",
        "4": "login",
        "5": "refresh",
        "6": "bypass",
    }

    _clear_screen()
    while True:
        print(MENU)
        try:
            choice = input(f"{BRIGHT_CYAN}{BOLD}Choose an option [0-8]: {RESET}").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print(f"\n{BRIGHT_CYAN}Goodbye.{RESET}")
            return

        if choice in {"0", "q", "quit", "exit"}:
            print(f"{BRIGHT_CYAN}Goodbye.{RESET}")
            return
        if choice == "7":
            _clear_screen()
            _show_status()
            try:
                input(f"\n{DIM}Press Enter to return to menu...{RESET}")
            except (EOFError, KeyboardInterrupt):
                pass
            _clear_screen()
            continue
        if choice == "8":
            _clear_screen()
            _show_accounts_status()
            try:
                input(f"\n{DIM}Press Enter to return to menu...{RESET}")
            except (EOFError, KeyboardInterrupt):
                pass
            _clear_screen()
            continue

        command = choices.get(choice)
        if command is None:
            print(f"{BRIGHT_RED}Invalid option. Choose 0 through 8.{RESET}")
            continue

        codex_profile = None
        account = None
        if command == "codex":
            try:
                codex_profile = _choose_codex_limit_profile()
            except (EOFError, KeyboardInterrupt):
                print(f"\n{BRIGHT_YELLOW}Cancelled.{RESET}")
                continue
            except ValueError as error:
                print(error)
                continue
        elif command == "login":
            if account is None:
                account = _auto_next_account_label()
                print(f"{BRIGHT_CYAN}Auto-assigned account profile: {BOLD}{account}{RESET}")

        _clear_screen()
        return_code = _run(command, codex_profile, account)
        if return_code not in {0, 130}:
            print(f"\n{BRIGHT_RED}{COMMANDS[command][0]} exited with code {return_code}.{RESET}")
        try:
            input(f"\n{DIM}Press Enter to return to menu...{RESET}")
        except (EOFError, KeyboardInterrupt):
            pass
        _clear_screen()


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run",
        choices=sorted(COMMANDS),
        help="launch one component directly instead of opening the menu",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="show setup status and exit",
    )
    parser.add_argument(
        "--codex-profile",
        choices=sorted(CODEX_LIMIT_PROFILES),
        help="apply Safe or Extreme Codex limits; starts the server when used with --run codex",
    )
    parser.add_argument(
        "--account",
        help="authorized account label to use with --run login",
    )
    return parser.parse_args()


def main() -> int:
    os.chdir(ROOT)
    _ensure_project_venv()
    args = _parse_args()

    if args.status:
        _show_status()
        return 0
    if args.codex_profile and args.run and args.run != "codex":
        print("--codex-profile can only be combined with --run codex.")
        return 2
    if args.codex_profile and not args.run:
        return _activate_codex_clients(args.codex_profile)
    if args.account and args.run != "login":
        print("--account can only be combined with --run login.")
        return 2
    if args.run:
        return _run(args.run, args.codex_profile, args.account)

    _interactive_menu()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        sys.exit(130)
