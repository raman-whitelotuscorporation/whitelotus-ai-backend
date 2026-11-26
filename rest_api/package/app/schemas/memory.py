"""Saved-memory request and response schemas."""
from __future__ import annotations
from datetime import datetime
from typing import Literal
from pydantic import Field
from .common import BaseModel

MemoryCategory = Literal["preference", "profile", "project", "other"]


class UserMemoryWriteSchema(BaseModel):
    text: str = Field(min_length=1, max_length=200)
    category: MemoryCategory


class UserMemoryEnabledSchema(BaseModel):
    enabled: bool


class UserMemoryItemSchema(BaseModel):
    id: int
    text: str
    category: MemoryCategory
    source: Literal["auto", "user"]
    created_at: datetime | None = None
    updated_at: datetime | None = None


class UserMemoryListSchema(BaseModel):
    memory_enabled: bool = True
    memories: list[UserMemoryItemSchema] = Field(default_factory=list)
