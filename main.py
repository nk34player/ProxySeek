"""Convenient launcher for proxyseek's chat and server tools.

Run ``python main.py`` from any Python installation.  The launcher finds or
creates the project's virtual environment (.venv), installs dependencies via
pip if needed, restarts itself with that interpreter, and then displays an
interactive menu.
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

try:
    import tomllib
except ImportError:
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ImportError:
        tomllib = None  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parent
SRC_DIR = str(ROOT / "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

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
                [str(project_python), str(Path(__file__).resolve()), *sys.argv[1:]],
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
    """Remove one launcher-owned block while preserving all user settings.

    Interrupted writes from older launcher versions can leave one marker
    without its partner. Remove that orphan marker and let the later migration
    steps remove the known managed keys/table instead of refusing to start.
    """
    begin = f"# BEGIN {label}"
    end = f"# END {label}"
    start = content.find(begin)
    finish = content.find(end)

    if (start == -1) != (finish == -1):
        orphan = begin if start != -1 else end
        orphan_line = re.compile(
            rf"(?m)^[ \t]*{re.escape(orphan)}[ \t]*(?:\r?\n|$)"
        )
        return orphan_line.sub("", content, count=1)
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


def _opencode_config_path() -> Path:
    configured = os.environ.get("XDG_CONFIG_HOME")
    config_home = Path(configured).expanduser() if configured else Path.home() / ".config"
    return (config_home / "opencode" / "opencode.json").resolve()


def _install_opencode_profile() -> tuple[Path, Path | None]:
    """Safely upsert only ProxySeek's provider and default model in OpenCode."""
    config_path = _opencode_config_path()
    if config_path.is_file():
        try:
            original_text = config_path.read_text(encoding="utf-8")
            config = json.loads(original_text)
        except (OSError, json.JSONDecodeError) as error:
            raise ValueError(f"Invalid OpenCode config in {config_path}: {error}") from error
        if not isinstance(config, dict):
            raise ValueError(f"Invalid OpenCode config in {config_path}: root must be an object.")
    else:
        original_text = ""
        config = {"$schema": "https://opencode.ai/config.json"}

    providers = config.get("provider")
    if providers is None:
        providers = {}
    if not isinstance(providers, dict):
        raise ValueError(f"Invalid OpenCode config in {config_path}: provider must be an object.")
    providers["proxyseek"] = {
        "npm": "@ai-sdk/openai-compatible",
        "name": "ProxySeek Local",
        "options": {
            "baseURL": "http://127.0.0.1:8000/v1",
            "apiKey": "local-proxyseek",
        },
        "models": {
            "gpt-5.5": {"name": "DeepSeek Chat", "reasoning": True},
            "gpt-5.6-sol": {"name": "DeepSeek Expert", "reasoning": True},
        },
    }
    config["provider"] = providers
    config["model"] = "proxyseek/gpt-5.5"
    updated_text = json.dumps(config, indent=2, ensure_ascii=False) + "\n"
    json.loads(updated_text)

    backup_path: Path | None = None
    if updated_text != original_text:
        if config_path.is_file():
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            backup_path = config_path.with_name(f"opencode.json.proxyseek.backup-{stamp}")
            shutil.copy2(config_path, backup_path)
        _write_text_if_changed(config_path, updated_text)
    return config_path, backup_path


def _activate_opencode_client() -> int:
    try:
        config_path, backup_path = _install_opencode_profile()
    except (OSError, ValueError) as error:
        print(f"Unable to install the OpenCode provider: {error}")
        return 1
    print("OpenCode provider 'proxyseek' is installed and active.")
    print(f"OpenCode config: {config_path}")
    if backup_path is not None:
        print(f"Config backup:  {backup_path}")
    print("Default model:  proxyseek/gpt-5.5")
    return 0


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
    if tomllib is not None:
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
    "openai": (
        "OpenAI-compatible Responses server",
        ["-m", "proxyseek.server.openai_compat.app"],
    ),
    "login": (
        "Refresh login cookies in a visible browser",
        ["-m", "proxyseek.cloudflare.cookie_refresher", "--manual"],
    ),
    "refresh": (
        "Refresh login cookies in a visible browser",
        ["-m", "proxyseek.cloudflare.cookie_refresher", "--manual"],
    ),
    "bypass": (
        "Standalone Cloudflare bypass server",
        ["-m", "proxyseek.cloudflare.bypass_server"],
    ),
}


def _run(
    name: str,
    codex_profile: str | None = None,
    account: str | None = None,
    extra_args: list[str] | None = None,
    client: str | None = None,
) -> int:
    label, configured_arguments = COMMANDS[name]
    arguments = list(configured_arguments)
    if name in {"login", "refresh"} and account:
        arguments.extend(["--account", account])
    if extra_args:
        arguments.extend(extra_args)
    environment = os.environ.copy()

    if name == "codex":
        client = "codex"
    if name == "openai" and client is None:
        client = "codex"
    if client == "codex" and name in {"codex", "openai"}:
        activation_result = _activate_codex_clients(codex_profile)
        if activation_result != 0:
            return activation_result
    elif client == "opencode" and name == "openai":
        activation_result = _activate_opencode_client()
        if activation_result != 0:
            return activation_result

    if name in {"api", "codex", "openai"}:
        environment = _server_environment()

    print(f"\nStarting {label}...")
    if name == "api":
        port = environment.get("FASTAPI_SERVER_PORT", "8018")
        print(f"API:  http://127.0.0.1:{port}")
        print(f"Docs: http://127.0.0.1:{port}/docs")
    elif name in {"codex", "openai"}:
        port = environment.get("CODEX_COMPAT_PORT", "8000")
        print(f"OpenAI-compatible API: http://127.0.0.1:{port}/v1")
        print(f"Responses:              http://127.0.0.1:{port}/v1/responses")
        print(f"Chat Completions:        http://127.0.0.1:{port}/v1/chat/completions")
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
    importlib.invalidate_caches()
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
    f"{BRIGHT_GREEN}{BOLD} 3.{RESET} {BOLD}OpenAI Compatible Response Server{RESET} "
    f"{DIM}(Choose Codex or OpenCode){RESET}\n"
    f"{BRIGHT_GREEN}{BOLD} 4.{RESET} {BOLD}Log In / Add Account{RESET}       "
    f"{DIM}(Auto-assigns fresh account profile){RESET}\n"
    f"{BRIGHT_GREEN}{BOLD} 5.{RESET} {BOLD}Cookie Refresh + CF Bypass{RESET} "
    f"{DIM}(Refreshes saved sessions through a clean browser){RESET}\n"
    f"{BRIGHT_GREEN}{BOLD} 6.{RESET} {BOLD}Show Setup Status{RESET}         "
    f"{DIM}(Verify environment & dependencies){RESET}\n"
    f"{BRIGHT_GREEN}{BOLD} 7.{RESET} {BOLD}Account Manager / Status{RESET}  "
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


def _choose_openai_client() -> str:
    print(f"\n{BRIGHT_CYAN}{BOLD}Configure an OpenAI-compatible client{RESET}")
    print(f"{BRIGHT_GREEN}{BOLD}1. Codex{RESET}    {DIM}(Responses API){RESET}")
    print(f"{BRIGHT_GREEN}{BOLD}2. OpenCode{RESET} {DIM}(Chat Completions API){RESET}")
    choice = input(f"{BRIGHT_CYAN}Choose an app [1/2]: {RESET}").strip().lower()
    if choice in {"1", "codex"}:
        return "codex"
    if choice in {"2", "opencode", "open-code"}:
        return "opencode"
    raise ValueError(f"{BRIGHT_RED}Invalid app choice.{RESET}")


def _interactive_menu() -> None:
    choices = {
        "1": "chat",
        "2": "api",
        "3": "openai",
        "4": "login",
        "5": "refresh",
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
        if choice == "6":
            _clear_screen()
            _show_status()
            try:
                input(f"\n{DIM}Press Enter to return to menu...{RESET}")
            except (EOFError, KeyboardInterrupt):
                pass
            _clear_screen()
            continue
        if choice == "7":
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
            managed_profiles = sorted(
                (
                    path.name
                    for path in ACCOUNTS_DIR.iterdir()
                    if path.is_dir() and (path / "cookies.json").is_file()
                ),
                key=str.lower,
            ) if ACCOUNTS_DIR.is_dir() else []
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
            print(f"  {BRIGHT_YELLOW}3.{RESET} [TEST] Form Fill Test (Opens sign-up page & populates email/password)")
            print(f"  {BRIGHT_CYAN}4.{RESET} [TEST] Continuous Email Listener & Connection Tester (Listens & tests inbox on working accounts)")
            mode = input(f"\n{BRIGHT_CYAN}Choose mode [1-4] (default 1): {RESET}").strip()
            if mode == "4":
                from proxyseek.cloudflare.ms_auth import (
                    list_recent_emails,
                    parse_microsoft_accounts,
                    wait_for_verification_code,
                )
                accounts_file = ROOT / "data" / "email_accounts.txt"
                if not accounts_file.is_file():
                    print(f"\n{BRIGHT_RED}[!] data/email_accounts.txt file not found!{RESET}")
                    continue
                try:
                    loaded = parse_microsoft_accounts(accounts_file)
                except Exception as err:
                    print(f"{BRIGHT_RED}[!] Error reading data/email_accounts.txt: {err}{RESET}")
                    continue

                if not loaded:
                    print(f"\n{BRIGHT_RED}[!] No valid accounts found in data/email_accounts.txt{RESET}")
                    continue

                assigned_proxies = [acc.get("proxy", "") for acc in loaded]
                if any(not proxy for proxy in assigned_proxies):
                    print(
                        f"\n{BRIGHT_RED}[!] Mode 4 requires one proxy per account. "
                        f"No usable proxy file was found.{RESET}"
                    )
                    continue
                if len(set(assigned_proxies)) != len(assigned_proxies):
                    print(
                        f"\n{BRIGHT_RED}[!] Mode 4 requires {len(loaded)} different proxies, "
                        f"but only {len(set(assigned_proxies))} unique proxies were assigned.{RESET}"
                    )
                    continue

                print(f"\n{BRIGHT_GREEN}[✓] Loaded {len(loaded)} account(s) from data/email_accounts.txt{RESET}")
                print(
                    f"{BRIGHT_GREEN}[✓] Assigned {len(assigned_proxies)} different proxies "
                    f"(one proxy per account; direct fallback disabled).{RESET}"
                )
                print(f"{BRIGHT_CYAN}[*] Starting Continuous Email Connection & Inbox Listener Test...{RESET}\n")

                status_rows: list[tuple[str, str, str]] = []
                try:
                    for idx, acc in enumerate(loaded, 1):
                        email_str = acc.get("email", "")
                        proxy = acc.get("proxy", "")
                        proxy_scheme = proxy.split("://", 1)[0].upper() if "://" in proxy else "SOCKS5"
                        proxy_label = f"{proxy_scheme} proxy #{idx}"
                        print(f"{BRIGHT_CYAN}{'='*70}{RESET}")
                        print(
                            f"{BRIGHT_GREEN}[Account #{idx}/{len(loaded)}] Testing Email Connection: "
                            f"{BOLD}{email_str}{RESET} via {proxy_label}"
                        )
                        print(f"{BRIGHT_CYAN}{'='*70}{RESET}")

                        recent = list_recent_emails(acc, limit=5)
                        if recent is not None:
                            status_rows.append((email_str, "ACTIVE", proxy_label))
                            print(
                                f"{BRIGHT_GREEN}[✓] Successfully connected via Graph API to inbox "
                                f"for {email_str}! Listening for incoming emails...{RESET}"
                            )
                            wait_for_verification_code(acc, timeout_seconds=60, poll_interval=10)
                        else:
                            status_rows.append((email_str, "FAILED", proxy_label))
                            print(
                                f"{BRIGHT_YELLOW}[!] Graph API connection failed for {email_str}. "
                                f"Trying next account...{RESET}"
                            )
                except KeyboardInterrupt:
                    print(f"\n{BRIGHT_YELLOW}[!] Test interrupted; showing completed results.{RESET}")

                active_count = sum(status == "ACTIVE" for _, status, _ in status_rows)
                failed_count = sum(status == "FAILED" for _, status, _ in status_rows)
                untested_count = len(loaded) - len(status_rows)
                print(f"\n{BRIGHT_CYAN}{'='*70}{RESET}")
                print(f"{BOLD}Microsoft Graph Account Status Summary{RESET}")
                print(f"{BRIGHT_CYAN}{'='*70}{RESET}")
                for idx, (email_str, status, proxy_label) in enumerate(status_rows, 1):
                    color = BRIGHT_GREEN if status == "ACTIVE" else BRIGHT_RED
                    print(f"{idx:>3}. {email_str:<40} {color}{status:<6}{RESET}  {proxy_label}")
                print(f"{BRIGHT_CYAN}{'-'*70}{RESET}")
                print(
                    f"{BRIGHT_GREEN}ACTIVE: {active_count}{RESET} | "
                    f"{BRIGHT_RED}FAILED: {failed_count}{RESET} | "
                    f"{BRIGHT_YELLOW}UNTESTED: {untested_count}{RESET}"
                )

                try:
                    input(f"\n{DIM}Email connection test completed. Press Enter to return to menu...{RESET}")
                except (EOFError, KeyboardInterrupt):
                    pass
                _clear_screen()
                continue
            elif mode == "3":
                from proxyseek.cloudflare.ms_auth import parse_microsoft_accounts, list_recent_emails
                test_email = ""
                test_pass = ""
                test_proxy = ""

                accounts_file = ROOT / "data" / "email_accounts.txt"
                if accounts_file.is_file():
                    try:
                        loaded = parse_microsoft_accounts(accounts_file)
                        if loaded and loaded[0].get("email") and loaded[0].get("password"):
                            first_acc = loaded[0]
                            test_email = first_acc["email"]
                            test_pass = first_acc["password"]
                            test_proxy = first_acc.get("proxy", "")
                            proxy_info = f" (Proxy: {test_proxy})" if test_proxy else ""
                            print(f"\n{BRIGHT_GREEN}[✓] Auto-loaded 1st account from data/email_accounts.txt: {BOLD}{test_email}{RESET}{proxy_info}")
                            print(f"{BRIGHT_CYAN}[*] Connecting to Graph API & fetching recent inbox messages for {test_email}...{RESET}")
                            list_recent_emails(first_acc, limit=5)
                    except Exception as err:
                        print(f"{BRIGHT_YELLOW}[!] Notice: {err}{RESET}")

                if not test_email:
                    print(f"\n{BRIGHT_YELLOW}[!] data/email_accounts.txt not found or empty. Reverting to manual inputs/defaults.{RESET}")
                    test_email = input(f"{BRIGHT_CYAN}Enter test email (default: testuser@outlook.com): {RESET}").strip() or "testuser@outlook.com"
                    test_pass = input(f"{BRIGHT_CYAN}Enter test password (default: TestPass123!): {RESET}").strip() or "TestPass123!"
                    test_proxy = input(f"{BRIGHT_CYAN}Enter test proxy (optional, press Enter to skip): {RESET}").strip()

                print(f"\n{BRIGHT_YELLOW}[*] Launching browser to test sign-up form fill automation...{RESET}")
                extra_args = ["--email", test_email, "--password", test_pass, "--test-mode"]
                if test_proxy:
                    extra_args.extend(["--proxy", test_proxy])
                _run("login", account="test_profile", extra_args=extra_args)
                try:
                    input(f"\n{DIM}Form fill test finished. Press Enter to return to menu...{RESET}")
                except (EOFError, KeyboardInterrupt):
                    pass
                _clear_screen()
                continue
            elif mode == "2":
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
                for idx, acc in enumerate(accounts_list, 1):
                    account_label = _auto_next_account_label()
                    proxy_msg = f" (Proxy: {acc['proxy']})" if acc.get("proxy") else ""
                    print(f"{BRIGHT_CYAN}[+] Processing Account {idx}/{len(accounts_list)}: {BOLD}{acc['email']}{RESET}{proxy_msg} -> Profile: {BOLD}{account_label}{RESET}")
                    extra_args = ["--email", acc["email"], "--password", acc["password"]]
                    if acc.get("refresh_token"):
                        extra_args.extend(["--refresh-token", acc["refresh_token"]])
                    if acc.get("client_id"):
                        extra_args.extend(["--client-id", acc["client_id"]])
                    if acc.get("proxy"):
                        extra_args.extend(["--proxy", acc["proxy"]])

                    _run("login", account=account_label, extra_args=extra_args)

                try:
                    input(f"\n{DIM}Bulk provisioning completed. Press Enter to return to menu...{RESET}")
                except (EOFError, KeyboardInterrupt):
                    pass
                _clear_screen()
                continue
            else:
                account = _auto_next_account_label()
                print(f"{BRIGHT_CYAN}Auto-assigned account profile: {BOLD}{account}{RESET}")

        _clear_screen()
        return_code = _run(command, codex_profile, account, extra_args, client=selected_client)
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
        help="apply Safe or Extreme Codex limits with --run codex or --run openai --client codex",
    )
    parser.add_argument(
        "--client",
        choices=("codex", "opencode"),
        help="client to configure when used with --run openai",
    )
    parser.add_argument(
        "--account",
        help="managed account label to use with --run login or --run refresh",
    )
    return parser.parse_args()


def main() -> int:
    os.chdir(ROOT)
    _ensure_project_venv()
    args = _parse_args()

    if args.status:
        _show_status()
        return 0
    if args.codex_profile and args.run and args.run not in {"codex", "openai"}:
        print("--codex-profile can only be combined with --run codex or --run openai.")
        return 2
    if args.codex_profile and not args.run:
        return _activate_codex_clients(args.codex_profile)
    if args.account and args.run not in {"login", "refresh"}:
        print("--account can only be combined with --run login or --run refresh.")
        return 2
    if args.client and args.run != "openai":
        print("--client can only be combined with --run openai.")
        return 2
    if args.client == "opencode" and args.codex_profile:
        print("--codex-profile is not used when --client opencode is selected.")
        return 2
    if args.run:
        return _run(args.run, args.codex_profile, args.account, client=args.client)

    _interactive_menu()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        sys.exit(130)
