"""Lightweight entrypoint launcher for ProxySeek client & bridge tools."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC_DIR = str(ROOT / "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

def _venv_python(venv_dir: Path) -> Path:
    if sys.platform == "win32":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def _is_in_venv(venv_dir: Path) -> bool:
    return Path(sys.prefix).resolve() == venv_dir.resolve()


def _find_project_python() -> Path | None:
    for name in (".venv", "venv", "env"):
        candidate = _venv_python(ROOT / name)
        if candidate.is_file():
            return candidate
    return None


def _ensure_project_venv() -> None:
    project_python = _find_project_python()
    if project_python is None:
        venv_dir = ROOT / ".venv"
        print(f"Creating virtual environment in {venv_dir}...", flush=True)
        import subprocess

        try:
            subprocess.run([sys.executable, "-m", "venv", str(venv_dir)], cwd=ROOT, check=True)
        except subprocess.CalledProcessError as err:
            raise SystemExit(f"Failed to create virtual environment in {venv_dir}: {err}") from err
        project_python = _venv_python(venv_dir)

    venv_dir = project_python.parent.parent.resolve()
    if not _is_in_venv(venv_dir):
        print(f"Using detected virtual environment: {venv_dir}", flush=True)
        import subprocess

        try:
            completed = subprocess.run(
                [str(project_python), str(ROOT / "main.py"), *sys.argv[1:]],
                cwd=ROOT,
                check=False,
            )
            raise SystemExit(completed.returncode)
        except KeyboardInterrupt:
            raise SystemExit(130) from None


_ensure_project_venv()

from proxyseek.launcher import (
    ACCOUNTS_DIR,
    CODEX_DEFAULT_LIMIT_PROFILE,
    CODEX_LIMIT_PROFILES,
    CODEX_PROFILE_LABEL,
    CODEX_PROFILE_NAME,
    CODEX_PROVIDER_LABEL,
    CODEX_ROOT_KEYS,
    CODEX_ROOT_LABEL,
    COMMANDS,
    COOKIE_FILE,
    MENU,
    _activate_codex_config,
    _activate_opencode_client,
    _auto_next_account_label,
    _choose_codex_limit_profile,
    _choose_openai_client,
    _clear_screen,
    _codex_home,
    _codex_model,
    _codex_state_path,
    _find_project_python,
    _inspect_account_file,
    _install_codex_profile,
    _install_opencode_profile,
    _interactive_menu,
    _is_in_venv,
    _managed_account_paths,
    _managed_block,
    _normalize_codex_limit_profile,
    _opencode_config_path,
    _remove_managed_block,
    _remove_toml_table,
    _run,
    _server_environment,
    _show_accounts_status,
    _show_status,
    _split_root_config,
    _token_from_cookies,
    _validate_codex_catalog,
    _write_text_if_changed,
)


def main() -> None:
    _ensure_project_venv()

    parser = argparse.ArgumentParser(description="Launcher for proxyseek's AI proxy tools.")
    parser.add_argument("--status", action="store_true", help="Show environment status and exit")
    parser.add_argument("--install-codex", nargs="?", const="safe", metavar="PROFILE", help="Install/activate DeepSeek in Codex")
    parser.add_argument("--install-opencode", action="store_true", help="Install/activate DeepSeek in OpenCode")
    parser.add_argument("command", nargs="?", choices=["chat", "api", "openai", "login", "refresh", "bypass"])
    args = parser.parse_args()

    if args.status:
        _show_status()
        return

    if args.install_codex:
        _install_codex_profile(args.install_codex)
        return

    if args.install_opencode:
        _activate_opencode_client()
        return

    if args.command:
        _run(args.command)
        return

    _interactive_menu()


if __name__ == "__main__":
    main()
