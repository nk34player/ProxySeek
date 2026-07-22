"""Global pytest configuration and cleanup hooks."""

from __future__ import annotations

import shutil
from pathlib import Path


def pytest_sessionfinish(session, exitstatus) -> None:
    """Clean up bytecode cache directories after tests complete."""
    root = Path(session.config.rootdir)
    for cache_dir_name in ("__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"):
        for path in root.rglob(cache_dir_name):
            if path.is_dir() and ".venv" not in path.parts:
                shutil.rmtree(path, ignore_errors=True)
