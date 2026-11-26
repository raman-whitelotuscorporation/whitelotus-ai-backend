# /api/chat/stream is handled by proxy.py (StreamingResponse via HTTP SSE to chat service).
# This file is kept for any future non-streaming chat routes.
from fastapi import APIRouter, Depends
from package.app.auth.auth_bearer import JWTBearer

chat_router = APIRouter(
    prefix="/chat",
    tags=["chat"],
    dependencies=[Depends(JWTBearer())],
)
