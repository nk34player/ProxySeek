"""Codex & OpenCode Profile Configuration Manager for ProxySeek."""

from __future__ import annotations

import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from proxyseek.launcher.settings import get_setting

try:
    import tomllib
except ImportError:
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ImportError:
        tomllib = None  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parent.parent.parent.parent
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

# ANSI Color Constants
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


def _codex_home() -> Path:
    configured = os.environ.get("CODEX_HOME")
    path = Path(configured).expanduser() if configured else Path.home() / ".codex"
    return path.resolve()


def _codex_state_path(codex_home: Path) -> Path:
    return codex_home / f"{CODEX_PROFILE_NAME}.state.json"


def _normalize_codex_limit_profile(profile_name: str) -> str:
    normalized = profile_name.strip().lower()
    if normalized not in CODEX_LIMIT_PROFILES and normalized != "custom":
        choices = ", ".join(sorted(CODEX_LIMIT_PROFILES))
        raise ValueError(f"Unknown Codex limit profile {profile_name!r}; choose {choices} or custom.")
    return normalized


def _load_codex_limit_profile(codex_home: Path) -> tuple[str, dict[str, int]]:
    state_path = _codex_state_path(codex_home)
    if not state_path.is_file():
        name = get_setting("limit_profile", CODEX_DEFAULT_LIMIT_PROFILE)
        if name == "custom":
            return "custom", {
                "context_window": get_setting("custom_context_window", 100000),
                "auto_compact_token_limit": get_setting("custom_auto_compact_token_limit", 60000),
                "effective_context_window_percent": 80,
                "tool_output_limit": get_setting("custom_tool_output_limit", 8000),
            }
        return name, CODEX_LIMIT_PROFILES.get(name, CODEX_LIMIT_PROFILES["safe"])

    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        raw_name = state["profile"]
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as error:
        raise ValueError(f"Invalid Codex profile state in {state_path}: {error}") from error
    if not isinstance(raw_name, str):
        raise ValueError(f"Invalid Codex profile state in {state_path}: profile must be text.")
    name = _normalize_codex_limit_profile(raw_name)
    if name == "custom":
        return "custom", {
            "context_window": get_setting("custom_context_window", 100000),
            "auto_compact_token_limit": get_setting("custom_auto_compact_token_limit", 60000),
            "effective_context_window_percent": 80,
            "tool_output_limit": get_setting("custom_tool_output_limit", 8000),
        }
    return name, CODEX_LIMIT_PROFILES.get(name, CODEX_LIMIT_PROFILES["safe"])


def _managed_block(label: str, body: str) -> str:
    return f"# BEGIN {label}\n{body.rstrip()}\n# END {label}"


def _upsert_managed_block(content: str, label: str, body: str) -> str:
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
    begin = f"# BEGIN {label}"
    end = f"# END {label}"
    start = content.find(begin)
    finish = content.find(end)

    if (start == -1) != (finish == -1):
        orphan = begin if start != -1 else end
        orphan_line = re.compile(rf"(?m)^[ \t]*{re.escape(orphan)}[ \t]*(?:\r?\n|$)")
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


def _activate_codex_config(content: str, root_body: str, provider_body: str) -> str:
    for label in (CODEX_ROOT_LABEL, CODEX_PROVIDER_LABEL, CODEX_PROFILE_LABEL):
        content = _remove_managed_block(content, label)

    content = _remove_toml_table(content, "model_providers.deepseek-local")
    content = _remove_toml_table(content, "profiles.deepseek-local")
    root, tables = _split_root_config(content)

    root_sections = [section for section in (root, _managed_block(CODEX_ROOT_LABEL, root_body)) if section]
    activated = "\n\n".join(root_sections)
    if tables:
        activated = f"{activated}\n\n{tables}" if activated else tables
    activated = _upsert_managed_block(activated, CODEX_PROVIDER_LABEL, provider_body)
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


def _codex_model(slug: str, display_name: str, description: str, default_effort: str, priority: int, limits: dict[str, int]) -> dict[str, Any]:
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
            "instructions_template": "You are a coding agent working with a local runtime operator.\n\n{{ personality }}",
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


def _validate_codex_catalog(catalog: dict[str, Any], default_model: str, limits: dict[str, int]) -> None:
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


def _install_codex_profile(profile_name: str | None = None) -> tuple[Path, Path, Path, Path | None]:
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

    catalog = {
        "default_model": "gpt-5.5",
        "defaultModel": {"slug": "gpt-5.5"},
        "models": [
            _codex_model("gpt-5.5", "DeepSeek Chat", "Balanced general assistant", "medium", 1, limits),
            _codex_model("gpt-5.6-sol", "DeepSeek Expert", "Maximum effort reasoning model", "high", 2, limits),
        ]
    }
    _validate_codex_catalog(catalog, "gpt-5.5", limits)

    catalog_text = json.dumps(catalog, indent=2) + "\n"
    _write_text_if_changed(catalog_path, catalog_text)

    root_body = (
        'model = "gpt-5.5"\n'
        'model_provider = "deepseek-local"\n'
        'model_reasoning_effort = "medium"\n'
        f'model_context_window = {limits["context_window"]}\n'
        f'model_auto_compact_token_limit = {limits["auto_compact_token_limit"]}\n'
        'model_auto_compact_token_limit_scope = "total"\n'
        f'tool_output_token_limit = {limits["tool_output_limit"]}\n'
        f'model_catalog_json = "{catalog_path.as_posix()}"'
    )
    provider_body = (
        "[model_providers.deepseek-local]\n"
        'name = "ProxySeek Local"\n'
        'base_url = "http://127.0.0.1:8000/v1"\n'
        'wire_api = "responses"\n'
        'wire_specification = "responses"\n'
        'api_key = "local-proxyseek"\n'
        'requires_api_key = false\n'
        'requires_openai_auth = false'
    )
    profile_body = (
        "[profiles.deepseek-local]\n"
        'name = "ProxySeek Local"\n'
        'model_provider = "deepseek-local"\n'
        'model = "gpt-5.5"\n'
        'model_reasoning_effort = "medium"\n'
        f'model_context_window = {limits["context_window"]}\n'
        f'model_auto_compact_token_limit = {limits["auto_compact_token_limit"]}\n'
        'model_auto_compact_token_limit_scope = "total"\n'
        f'tool_output_token_limit = {limits["tool_output_limit"]}\n'
        f'model_catalog_json = "{catalog_path.as_posix()}"'
    )

    profile_config = f"{root_body}\n\n{provider_body}\n\n{profile_body}\n"
    _write_text_if_changed(profile_path, profile_config)

    original_config = config_path.read_text(encoding="utf-8") if config_path.is_file() else ""
    updated_config = _activate_codex_config(original_config, root_body, provider_body)

    backup_path: Path | None = None
    if updated_config != original_config:
        if config_path.is_file():
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            backup_path = config_path.with_name(f"config.toml.deepseek-local.backup-{stamp}")
            shutil.copy2(config_path, backup_path)
        _write_text_if_changed(config_path, updated_config)

    _write_text_if_changed(state_path, json.dumps({"profile": selected_profile}, indent=2) + "\n")

    return config_path, profile_path, catalog_path, backup_path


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
