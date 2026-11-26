"""
schemas/__init__.py — Single import point for ALL schemas.
Mirrors reference: main.py and routers import everything from here.
"""
from .common import BaseResponseSchema, ValidationErrorResponseSchema

from .user import (
    RegisterRequestSchema,
    LoginRequestSchema,
    RefreshRequestSchema,
    TokenResponseSchema,
    UserResponseSchema,
    LoginResponseSchema,
    RegisterResponseSchema,
    UpdateProfileRequestSchema,
    ChangePasswordRequestSchema,
    UpdateRoleRequestSchema,
    PasswordResetConfirmSchema,
)

from .session import (
    SessionResponseSchema,
    SessionRenameSchema,
    MessageSchema,
    HistoryResponseSchema,
)

from .chat import ChatRequestSchema, ChatResponseSchema
from .memory import (UserMemoryWriteSchema, UserMemoryEnabledSchema, UserMemoryItemSchema, UserMemoryListSchema)

from .rag import (
    IngestRequestSchema,
    SearchRequestSchema,
    SearchResultSchema,
    SearchResponseSchema,
    DocumentInfoSchema,
    IngestResponseSchema,
)


__all__ = [
    # common
    "BaseResponseSchema",
    "ValidationErrorResponseSchema",
    # user / auth
    "RegisterRequestSchema",
    "LoginRequestSchema",
    "RefreshRequestSchema",
    "TokenResponseSchema",
    "UserResponseSchema",
    "LoginResponseSchema",
    "RegisterResponseSchema",
    "UpdateProfileRequestSchema",
    "ChangePasswordRequestSchema",
    "UpdateRoleRequestSchema",
    "PasswordResetConfirmSchema",
    # session
    "SessionResponseSchema",
    "SessionRenameSchema",
    "MessageSchema",
    "HistoryResponseSchema",
    "UserMemoryWriteSchema",
    "UserMemoryEnabledSchema",
    "UserMemoryItemSchema",
    "UserMemoryListSchema",
    # chat
    "ChatRequestSchema",
    "ChatResponseSchema",
    # rag
    "IngestRequestSchema",
    "SearchRequestSchema",
    "SearchResultSchema",
    "SearchResponseSchema",
    "DocumentInfoSchema",
    "IngestResponseSchema",
]
