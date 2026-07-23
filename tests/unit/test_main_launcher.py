from __future__ import annotations

import json
from pathlib import Path

import pytest
import tomllib

import main as launcher


def test_install_opencode_profile_preserves_unrelated_config_and_is_idempotent(
    tmp_path: Path,
    monkeypatch,
) -> None:
    config_home = tmp_path / "config"
    config_dir = config_home / "opencode"
    config_dir.mkdir(parents=True)
    config_path = config_dir / "opencode.json"
    original = {
        "$schema": "https://opencode.ai/config.json",
        "model": "existing/model",
        "plugin": ["keep-plugin"],
        "provider": {
            "existing": {"npm": "@ai-sdk/openai", "models": {"keep": {"name": "Keep"}}},
            "proxyseek": {"name": "stale"},
        },
        "agent": {"reviewer": {"model": "existing/keep"}},
    }
    config_path.write_text(json.dumps(original, indent=2) + "\n", encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))

    first_path, first_backup = launcher._install_opencode_profile()
    first_text = config_path.read_text(encoding="utf-8")
    first_backups = list(config_dir.glob("opencode.json.proxyseek.backup-*"))
    second_path, second_backup = launcher._install_opencode_profile()
    second_text = config_path.read_text(encoding="utf-8")
    second_backups = list(config_dir.glob("opencode.json.proxyseek.backup-*"))

    assert first_path == second_path == config_path.resolve()
    assert first_backup is not None
    assert second_backup is None
    assert first_text == second_text
    assert first_backups == second_backups == [first_backup]
    assert json.loads(first_backup.read_text(encoding="utf-8")) == original

    configured = json.loads(first_text)
    assert configured["model"] == "proxyseek/gpt-5.5"
    assert configured["plugin"] == ["keep-plugin"]
    assert configured["agent"] == original["agent"]
    assert configured["provider"]["existing"] == original["provider"]["existing"]
    provider = configured["provider"]["proxyseek"]
    assert provider["npm"] == "@ai-sdk/openai-compatible"
    assert provider["name"] == "ProxySeek Local"
    assert provider["options"] == {
        "baseURL": "http://127.0.0.1:8000/v1",
        "apiKey": "local-proxyseek",
    }
    assert set(provider["models"]) == {"gpt-5.5", "gpt-5.6-sol"}


def test_install_opencode_profile_uses_home_fallback_and_creates_no_backup(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))

    config_path, backup_path = launcher._install_opencode_profile()

    assert config_path == (tmp_path / ".config" / "opencode" / "opencode.json").resolve()
    assert backup_path is None
    assert json.loads(config_path.read_text(encoding="utf-8"))["model"] == "proxyseek/gpt-5.5"


def test_option_three_is_openai_compatible_and_client_selector_accepts_both(monkeypatch) -> None:
    assert "OpenAI Compatible Response Server" in launcher.MENU

    monkeypatch.setattr("builtins.input", lambda _prompt: "1")
    assert launcher._choose_openai_client() == "codex"
    monkeypatch.setattr("builtins.input", lambda _prompt: "2")
    assert launcher._choose_openai_client() == "opencode"


def test_install_codex_profile_activates_standard_config_and_is_idempotent(
    tmp_path: Path,
    monkeypatch,
) -> None:
    codex_home = tmp_path / ".codex"
    codex_home.mkdir()
    config_path = codex_home / "config.toml"
    original = """# Personal settings
model = "existing-model"
model_provider = "existing-provider"
model_auto_compact_token_limit = 123
model_auto_compact_token_limit_scope = "provider"
tool_output_token_limit = 456
approval_policy = "on-request"

[features]
web_search = true

[model_providers.deepseek-local]
name = "Old local provider"
base_url = "http://127.0.0.1:9999/v1"

[profiles.deepseek-local]
model = "old-model"

[profiles.keep-me]
model = "keep-model"
"""
    config_path.write_text(original, encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(codex_home))

    first = launcher._install_codex_profile()
    first_config = config_path.read_text(encoding="utf-8")
    first_backups = list(codex_home.glob("config.toml.deepseek-local.backup-*"))
    second = launcher._install_codex_profile()
    second_config = config_path.read_text(encoding="utf-8")
    second_backups = list(codex_home.glob("config.toml.deepseek-local.backup-*"))

    assert first[:3] == second[:3]
    assert first[3] is not None
    assert second[3] is None
    assert first_config == second_config
    assert first_backups == second_backups == [first[3]]
    assert first_backups[0].read_text(encoding="utf-8") == original
    assert first_config.count("[model_providers.deepseek-local]") == 1
    assert "[profiles.deepseek-local]" not in first_config
    assert first_config.index('model = "gpt-5.5"') < first_config.index("[features]")

    parsed = tomllib.loads(first_config)
    assert parsed["model"] == "gpt-5.5"
    assert parsed["model_provider"] == "deepseek-local"
    assert parsed["model_reasoning_effort"] == "medium"
    assert parsed["model_context_window"] == 100000
    assert parsed["model_auto_compact_token_limit"] == 60000
    assert parsed["model_auto_compact_token_limit_scope"] == "total"
    assert parsed["tool_output_token_limit"] == 8000
    assert first_config.count("model_auto_compact_token_limit =") == 1
    assert first_config.count("model_auto_compact_token_limit_scope =") == 1
    assert first_config.count("tool_output_token_limit =") == 1
    assert parsed["approval_policy"] == "on-request"
    assert parsed["features"]["web_search"] is True
    assert parsed["profiles"]["keep-me"]["model"] == "keep-model"
    provider = parsed["model_providers"]["deepseek-local"]
    assert provider["base_url"] == "http://127.0.0.1:8000/v1"
    assert provider["wire_api"] == "responses"
    assert provider["requires_openai_auth"] is False

    profile_path = codex_home / "deepseek-local.config.toml"
    catalog_path = codex_home / "deepseek-local.models.json"
    standalone = tomllib.loads(profile_path.read_text(encoding="utf-8"))
    assert standalone["model"] == "gpt-5.5"
    assert standalone["model_provider"] == "deepseek-local"
    assert standalone["model_auto_compact_token_limit"] == 60000
    assert standalone["model_auto_compact_token_limit_scope"] == "total"
    assert standalone["tool_output_token_limit"] == 8000
    assert standalone["model_providers"]["deepseek-local"]["wire_api"] == "responses"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    assert [model["slug"] for model in catalog["models"]] == [
        "gpt-5.5",
        "gpt-5.6-sol",
    ]
    assert json.loads((codex_home / "deepseek-local.state.json").read_text(encoding="utf-8")) == {
        "profile": "safe"
    }


def test_install_codex_profile_creates_new_config_without_backup(
    tmp_path: Path,
    monkeypatch,
) -> None:
    codex_home = tmp_path / ".codex"
    monkeypatch.setenv("CODEX_HOME", str(codex_home))

    config_path, _, _, backup_path = launcher._install_codex_profile()

    assert backup_path is None
    assert not list(codex_home.glob("config.toml.deepseek-local.backup-*"))
    parsed = tomllib.loads(config_path.read_text(encoding="utf-8"))
    assert parsed["model"] == "gpt-5.5"
    assert parsed["model_provider"] == "deepseek-local"


@pytest.mark.parametrize(
    "label",
    [
        launcher.CODEX_ROOT_LABEL,
        launcher.CODEX_PROVIDER_LABEL,
        launcher.CODEX_PROFILE_LABEL,
    ],
)
def test_install_repairs_incomplete_managed_markers(
    tmp_path: Path,
    monkeypatch,
    label: str,
) -> None:
    codex_home = tmp_path / ".codex"
    codex_home.mkdir()
    config_path = codex_home / "config.toml"
    original = f"# BEGIN {label}\n"
    config_path.write_text(original, encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(codex_home))

    _, _, _, backup_path = launcher._install_codex_profile()

    repaired = config_path.read_text(encoding="utf-8")
    parsed = tomllib.loads(repaired)
    assert parsed["model"] == "gpt-5.5"
    assert parsed["model_provider"] == "deepseek-local"
    assert repaired.count(f"# BEGIN {launcher.CODEX_ROOT_LABEL}") == 1
    assert repaired.count(f"# END {launcher.CODEX_ROOT_LABEL}") == 1
    assert repaired.count(f"# BEGIN {launcher.CODEX_PROVIDER_LABEL}") == 1
    assert repaired.count(f"# END {launcher.CODEX_PROVIDER_LABEL}") == 1
    assert f"# BEGIN {launcher.CODEX_PROFILE_LABEL}" not in repaired
    assert f"# END {launcher.CODEX_PROFILE_LABEL}" not in repaired
    assert backup_path is not None
    assert backup_path.read_text(encoding="utf-8") == original


def test_remove_toml_table_preserves_following_tables() -> None:
    content = """root = true

[profiles.deepseek-local]
model = "remove"

[profiles.keep]
model = "keep"
"""

    result = launcher._remove_toml_table(content, "profiles.deepseek-local")
    parsed = tomllib.loads(result)

    assert "deepseek-local" not in parsed["profiles"]
    assert parsed["profiles"]["keep"]["model"] == "keep"


@pytest.mark.parametrize(
    ("profile_name", "context_window", "auto_compact", "effective_percent", "tool_limit"),
    [
        ("safe", 100000, 60000, 80, 8000),
        ("extreme", 256000, 140000, 90, 20000),
    ],
)
def test_codex_limit_profile_is_consistent_across_config_and_catalog(
    tmp_path: Path,
    monkeypatch,
    profile_name: str,
    context_window: int,
    auto_compact: int,
    effective_percent: int,
    tool_limit: int,
) -> None:
    codex_home = tmp_path / ".codex"
    monkeypatch.setenv("CODEX_HOME", str(codex_home))

    config_path, profile_path, catalog_path, _ = launcher._install_codex_profile(profile_name)

    assert catalog_path.is_absolute()
    active = tomllib.loads(config_path.read_text(encoding="utf-8"))
    standalone = tomllib.loads(profile_path.read_text(encoding="utf-8"))
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    state = json.loads((codex_home / "deepseek-local.state.json").read_text(encoding="utf-8"))

    assert active["model_context_window"] == context_window
    assert standalone["model_context_window"] == context_window
    assert active["model_auto_compact_token_limit"] == auto_compact
    assert standalone["model_auto_compact_token_limit"] == auto_compact
    assert active["model_auto_compact_token_limit_scope"] == "total"
    assert standalone["model_auto_compact_token_limit_scope"] == "total"
    assert active["tool_output_token_limit"] == tool_limit
    assert standalone["tool_output_token_limit"] == tool_limit
    assert Path(active["model_catalog_json"]) == catalog_path
    assert Path(standalone["model_catalog_json"]) == catalog_path
    assert state == {"profile": profile_name}

    slugs = [model["slug"] for model in catalog["models"]]
    assert len(slugs) == len(set(slugs))
    assert active["model"] in slugs
    assert standalone["model"] in slugs
    assert catalog["defaultModel"]["slug"] == active["model"]
    for model in catalog["models"]:
        assert model["context_window"] == context_window
        assert model["max_context_window"] == context_window
        assert model["auto_compact_token_limit"] == auto_compact
        assert model["effective_context_window_percent"] == effective_percent
        assert model["truncation_policy"] == {"mode": "tokens", "limit": tool_limit}


def test_persisted_codex_profile_is_reapplied_and_switching_is_idempotent(
    tmp_path: Path,
    monkeypatch,
) -> None:
    codex_home = tmp_path / ".codex"
    monkeypatch.setenv("CODEX_HOME", str(codex_home))

    launcher._install_codex_profile("safe")
    launcher._install_codex_profile("extreme")
    backups_after_switch = list(codex_home.glob("config.toml.deepseek-local.backup-*"))
    reapplied = launcher._install_codex_profile()
    backups_after_reapply = list(codex_home.glob("config.toml.deepseek-local.backup-*"))

    assert reapplied[3] is None
    assert len(backups_after_switch) == 1
    assert backups_after_reapply == backups_after_switch
    parsed = tomllib.loads((codex_home / "config.toml").read_text(encoding="utf-8"))
    catalog = json.loads((codex_home / "deepseek-local.models.json").read_text(encoding="utf-8"))
    assert parsed["model_context_window"] == 256000
    assert parsed["model_auto_compact_token_limit"] == 140000
    assert parsed["model_auto_compact_token_limit_scope"] == "total"
    assert parsed["tool_output_token_limit"] == 20000
    assert {model["context_window"] for model in catalog["models"]} == {256000}
    assert (codex_home / "config.toml").read_text(encoding="utf-8").count(
        "[model_providers.deepseek-local]"
    ) == 1

    launcher._install_codex_profile("safe")
    assert len(list(codex_home.glob("config.toml.deepseek-local.backup-*"))) == 2
    parsed = tomllib.loads((codex_home / "config.toml").read_text(encoding="utf-8"))
    catalog = json.loads((codex_home / "deepseek-local.models.json").read_text(encoding="utf-8"))
    assert parsed["model_context_window"] == 100000
    assert parsed["model_auto_compact_token_limit"] == 60000
    assert parsed["model_auto_compact_token_limit_scope"] == "total"
    assert parsed["tool_output_token_limit"] == 8000
    assert {model["context_window"] for model in catalog["models"]} == {100000}


def test_corrupt_codex_profile_state_is_rejected_without_overwriting_it(
    tmp_path: Path,
    monkeypatch,
) -> None:
    codex_home = tmp_path / ".codex"
    codex_home.mkdir()
    state_path = codex_home / "deepseek-local.state.json"
    state_path.write_text("not json", encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(codex_home))

    with pytest.raises(ValueError, match="Invalid Codex profile state"):
        launcher._install_codex_profile()

    assert state_path.read_text(encoding="utf-8") == "not json"
    assert not (codex_home / "config.toml").exists()
