from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from package.app.agent.planner_provider_policy import is_structured_output_unsupported


def test_explicit_not_implemented_allows_json_fallback():
    assert is_structured_output_unsupported(NotImplementedError("not implemented"))


def test_explicit_bad_request_for_response_format_allows_json_fallback():
    exc = RuntimeError("provider rejected request")
    exc.status_code = 400
    exc.response = SimpleNamespace(
        status_code=400,
        text="response_format json_schema is not supported by this endpoint",
    )
    assert is_structured_output_unsupported(exc)


def test_timeout_never_allows_json_fallback():
    assert not is_structured_output_unsupported(asyncio.TimeoutError())


def test_server_errors_never_allow_json_fallback():
    exc = RuntimeError("response_format is not supported")
    exc.status_code = 503
    exc.response = SimpleNamespace(status_code=503, text="response_format is not supported")
    assert not is_structured_output_unsupported(exc)


def test_auth_errors_and_generic_errors_never_allow_fallback():
    auth = RuntimeError("invalid API key")
    auth.status_code = 401
    assert not is_structured_output_unsupported(auth)
    assert not is_structured_output_unsupported(RuntimeError("connection failed"))


def test_planner_timeout_defaults_to_llm_timeout_when_not_explicitly_set():
    repo_root = Path(__file__).resolve().parents[2]
    env = os.environ.copy()
    env["PYTHONPATH"] = str(repo_root / "chat") + os.pathsep + env.get("PYTHONPATH", "")
    env["LLM_TIMEOUT"] = "83"
    env.pop("PLANNER_TIMEOUT", None)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from package.app.settings import settings; "
            "print(f'{settings.PLANNER_TIMEOUT}:{settings.LLM_TIMEOUT}')",
        ],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.stdout.strip() == "83.0:83.0"


def test_planner_source_does_not_fallback_after_unclassified_provider_error():
    repo_root = Path(__file__).resolve().parents[2]
    source = (repo_root / "chat/package/app/agent/planner.py").read_text()
    assert "if not is_structured_output_unsupported(structured_exc):\n                    raise" in source
    assert "logger.error(\"semantic planner timed out timeout_seconds=%s\", timeout_s)\n            raise" in source
