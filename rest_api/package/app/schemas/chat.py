"""
schemas/chat.py — Chat service request/response schemas.
"""
from __future__ import annotations
from pydantic import Field
from typing import Optional
from .common import BaseModel


class ChatRequestSchema(BaseModel):
    """
    Used by:
      POST /api/chat/stream
        → acall_service(method="chat_stream")
        → destination=EXCHANGE_CHAT, source=EXCHANGE_REST_API
        → ChatStreamHandler.process() in chat/handlers/chat_stream.py
    """
    session_id: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=4000)
    display_message: Optional[str] = Field(default=None, max_length=4000)

    model_config = {
        "json_schema_extra": {
            "examples": [{
                "session_id": "550e8400-e29b-41d4-a716-446655440000",
                "message": "What can you help me with?",
            }]
        }
    }


class ChatResponseSchema(BaseModel):
    """Response from ChatStreamHandler — full agent response text."""
    response: str
    session_id: str
