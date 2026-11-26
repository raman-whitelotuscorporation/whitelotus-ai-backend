from __future__ import annotations

import pytest
from sharedlib.security import assert_production_secrets, constant_time_secret_match

def test_internal_secret_comparison_fails_closed():
    assert constant_time_secret_match("abc", "abc")
    assert not constant_time_secret_match("abc", "abd")
    assert not constant_time_secret_match("", "")

def test_production_defaults_rejected_without_disclosing_values():
    with pytest.raises(RuntimeError) as exc:
        assert_production_secrets({"INTERNAL_SECRET": "change-me-internal-secret", "JWT_SECRET_KEY": "unique"}, app_env="production")
    assert "INTERNAL_SECRET" in str(exc.value)
    assert "change-me-internal-secret" not in str(exc.value)

def test_development_does_not_reject_sample_configuration():
    assert_production_secrets({"INTERNAL_SECRET": "change-me-internal-secret"}, app_env="development") is None


def test_production_rejects_short_and_placeholder_secrets_without_values():
    valid = {
        "INTERNAL_SECRET": "a" * 40,
        "JWT_SECRET_KEY": "b" * 40,
        "TOKEN_ENCRYPTION_KEY": "c" * 40,
    }
    for name in valid:
        invalid = dict(valid)
        invalid[name] = "x" * 31
        with pytest.raises(RuntimeError) as exc:
            assert_production_secrets(invalid, app_env="production")
        assert name in str(exc.value)
        assert "x" * 31 not in str(exc.value)
    for placeholder in ("change" + "x" * 40, "example" + "x" * 40, "test" + "x" * 40, "password" + "x" * 40):
        invalid = dict(valid, INTERNAL_SECRET=placeholder)
        with pytest.raises(RuntimeError) as exc:
            assert_production_secrets(invalid, app_env="production")
        assert "INTERNAL_SECRET" in str(exc.value)
        assert placeholder not in str(exc.value)
