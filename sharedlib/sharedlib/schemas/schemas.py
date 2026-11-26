import os
from pydantic import BaseModel, Field, field_validator, EmailStr
from typing import Optional
from sharedlib.db.models import DocumentStatus, UserRole

MAX_INPUT_LENGTH = int(os.getenv("MAX_INPUT_LENGTH", "4000"))
RAG_TOP_K = int(os.getenv("RAG_TOP_K", "3"))


class MessageSchema(BaseModel):
    role: str
    content: str

    @field_validator("role")
    @classmethod
    def role_must_be_valid(cls, v: str) -> str:
        if v not in ("user", "assistant", "system"):
            raise ValueError("role must be 'user', 'assistant', or 'system'")
        return v


class ChatRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=MAX_INPUT_LENGTH)
    user_id: Optional[str] = Field(default=None, max_length=64)

    @field_validator("message")
    @classmethod
    def strip_message(cls, v: str) -> str:
        return v.strip()


class ChatResponse(BaseModel):
    session_id: str
    role: str = "assistant"
    content: str


class HistoryResponse(BaseModel):
    session_id: str
    messages: list[MessageSchema]


class ErrorResponse(BaseModel):
    error: str
    detail: Optional[str] = None


class IngestRequest(BaseModel):
    text: str = Field(min_length=10)
    source: str = Field(min_length=1, max_length=255)


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=MAX_INPUT_LENGTH)
    top_k: int = Field(default=RAG_TOP_K, ge=1, le=10)


class SearchResult(BaseModel):
    chunk_id: str
    source: str
    content: str
    score: float
    page_number: Optional[int] = None
    doc_id: Optional[str] = None
    metadata: dict = Field(default_factory=dict)


class SearchResponse(BaseModel):
    query: str
    results: list[SearchResult]


class DocumentInfo(BaseModel):
    doc_id: str
    source: str
    chunk_count: int
    status: DocumentStatus
    file_type: Optional[str] = None
    mime_type: Optional[str] = None
    file_size: Optional[int] = None
    user_id: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class IngestResponse(BaseModel):
    doc_id: str
    source: str
    chunk_count: int
    status: DocumentStatus


# ── User / Auth schemas ───────────────────────────────────────────────────────

class RegisterRequest(BaseModel):
    email: EmailStr
    display_name: str = Field(min_length=2, max_length=100)
    password: str = Field(min_length=8, max_length=128)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class RefreshRequest(BaseModel):
    refresh_token: str


class UserProfile(BaseModel):
    user_id: str
    email: str
    display_name: str
    role: UserRole
    is_active: bool
    avatar_url: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class UpdateProfileRequest(BaseModel):
    display_name: Optional[str] = Field(default=None, min_length=2, max_length=100)
    avatar_url: Optional[str] = Field(default=None, max_length=500)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class UpdateRoleRequest(BaseModel):
    role: UserRole


# ── OAuth token schemas ───────────────────────────────────────────────────────

class OAuthTokenUpsert(BaseModel):
    """Used by the integrations service or OAuth callbacks to store a token."""
    provider: str = Field(min_length=1, max_length=50)
    access_token: Optional[str] = None
    refresh_token: Optional[str] = None
    expires_at: Optional[str] = None   # ISO-8601 string
    scopes: Optional[str] = None
    # Optional for trusted internal service calls; authenticated public routes derive it from JWT.
    tenant_id: Optional[str] = Field(default=None, max_length=64)


class OAuthTokenInfo(BaseModel):
    """Returned to callers — never exposes raw token values."""
    provider: str
    has_access_token: bool
    has_refresh_token: bool
    expires_at: Optional[str] = None
    scopes: Optional[str] = None
    updated_at: Optional[str] = None
