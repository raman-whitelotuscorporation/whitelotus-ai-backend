"""
schemas/common.py — Shared base schemas.
Mirrors Devops_testing common.py pattern exactly:
  - BaseModel with ConfigDict (strip_whitespace, extra=ignore, from_attributes)
  - PositiveField, FilePathField, PasswordField typed annotated fields
  - BaseResponseSchema(message, errors, special_code, warning)
  - ValidationErrorResponseSchema
"""
from __future__ import annotations
from typing import Annotated, Optional
from pydantic import (
    BaseModel as PydanticBaseModel,
    ConfigDict,
    AfterValidator,
    Field,
)
import datetime as dt
import re


# ── Field validators ──────────────────────────────────────────────────────────

def _validate_password(v: str) -> str:
    special = {
        "$", "@", "#", "%", "!", "?", ".", ",", "^", "&", "*",
        "(", ")", "-", "_", "+", "=", "{", "}", "[", "]", "<", ">",
    }
    if not isinstance(v, str):
        raise TypeError("string required")
    if len(v) < 8:
        raise ValueError("Password must be at least 8 characters")
    if not any(c.isdigit() for c in v):
        raise ValueError("Password must contain at least one number")
    if not any(c.isupper() for c in v):
        raise ValueError("Password must contain at least one uppercase letter")
    if not any(c.islower() for c in v):
        raise ValueError("Password must contain at least one lowercase letter")
    if not any(c in special for c in v):
        raise ValueError("Password must include a special character")
    return v


def _validate_file_path(v: str) -> str:
    """Validates paths like company-1/file.pdf or user-2/doc.txt"""
    pattern = re.compile(
        r"^(company-\d+|user-\d+)\\/[a-zA-Z0-9_.\\-]+\\.[a-zA-Z0-9]+$"
    )
    if not pattern.match(v):
        raise ValueError("Invalid file path format")
    return v


# ── Typed annotated fields (mirrors Devops_testing common.py) ─────────────────

PasswordField   = Annotated[str, AfterValidator(_validate_password)]
PositiveField   = Annotated[float, Field(gt=0)]
FilePathField   = Annotated[str, AfterValidator(_validate_file_path)]


# ── Base model ────────────────────────────────────────────────────────────────

class BaseModel(PydanticBaseModel):
    model_config = ConfigDict(
        str_strip_whitespace=True,
        extra="ignore",
        from_attributes=True,
        json_encoders={dt.datetime: lambda d: d.isoformat()},
    )


# ── Shared response schemas ───────────────────────────────────────────────────

class BaseResponseSchema(BaseModel):
    message: Optional[str] = None
    errors: Optional[dict] = None
    special_code: Optional[int] = None
    warning: Optional[str] = None


class ValidationErrorResponseSchema(BaseModel):
    message: str = "Validation error"
    errors: dict
