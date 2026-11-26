"""Undefined-name import guard for all agent modules."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
RUFF = shutil.which("ruff")


def test_all_agent_modules_have_no_undefined_names():
    if RUFF is None:
        pytest.skip("ruff is not installed; run ruff check --select F821 chat/package/app")
    result = subprocess.run(
        [RUFF, "check", "--select", "F821", "chat/package/app"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
