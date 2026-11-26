"""
MCP OAuth 2.1 Authorization Server

Claude discovers this server via:
  GET /.well-known/oauth-protected-resource  →  authorization_servers: [MCP_SERVER_URL]
  GET /.well-known/oauth-authorization-server  →  authorization_endpoint, token_endpoint

Flow:
  1. Claude → GET /oauth/authorize?redirect_uri=https://claude.ai/...&state=X&code_challenge=Y
  2. This server stores Claude's params, redirects browser → Google OAuth
  3. Google → GET /oauth/google/callback?code=Z
  4. This server exchanges code with Google, stores access_token, issues opaque code
  5. This server → 302 → Claude's redirect_uri?code=opaque&state=X
  6. Claude → POST /oauth/token { code=opaque, code_verifier=... }
  7. This server returns { access_token, token_type: "Bearer" }
"""
from __future__ import annotations
import base64
import hashlib
import logging
import os
import secrets
import urllib.parse

import httpx
from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse

from package.app.managers.cache import oauth_state_set, oauth_state_pop, oauth_code_set, oauth_code_pop
from package.app.settings import settings
from sharedlib.http_client import GMAIL_CLIENT, pooled_request_client

logger = logging.getLogger(__name__)
router = APIRouter()

_GOOGLE_AUTH_URL  = "https://accounts.google.com/o/oauth2/v2/auth"
_GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"

_GMAIL_SCOPES = " ".join([
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/gmail.modify",
])

# All state stored in Redis — survives container restarts


def _google_callback_url() -> str:
    """Redirect URI for the MCP OAuth flow — registered in Google Console."""
    return settings.GMAIL_MCP_REDIRECT_URI or f"{settings.MCP_SERVER_URL}/oauth/google/callback"


# ── RFC 8414 Authorization Server Metadata ────────────────────────────────────

@router.get("/.well-known/oauth-authorization-server")
async def oauth_authorization_server_metadata():
    """
    RFC 8414 Authorization Server Metadata.
    Claude fetches this after discovering MCP_SERVER_URL from the protected resource doc.
    """
    base = settings.MCP_SERVER_URL
    return JSONResponse({
        "issuer":                 base,
        "authorization_endpoint": f"{base}/oauth/authorize",
        "token_endpoint":         f"{base}/oauth/token",
        "response_types_supported": ["code"],
        "grant_types_supported":    ["authorization_code"],
        "code_challenge_methods_supported": ["S256"],
        "scopes_supported": ["integrations:read", "integrations:write"],
        "token_endpoint_auth_methods_supported": ["none"],
    })


# ── /oauth/authorize — Claude redirects user here ────────────────────────────

@router.get("/oauth/authorize")
async def oauth_authorize(
    redirect_uri:          str = Query(...),
    state:                 str = Query(...),
    code_challenge:        str = Query(...),
    code_challenge_method: str = Query(default="S256"),
    response_type:         str = Query(default="code"),
    scope:                 str = Query(default=""),
    client_id:             str = Query(default=""),
):
    """
    Claude sends the user here. We:
    1. Store Claude's redirect_uri, state, code_challenge
    2. Generate our own PKCE pair for Google
    3. Redirect browser → Google OAuth
    """
    if not settings.GMAIL_CLIENT_ID:
        return JSONResponse({"error": "GMAIL_CLIENT_ID not configured"}, status_code=500)

    # Our internal state to correlate Google's callback back to Claude's request
    internal_state = secrets.token_urlsafe(24)

    # Our own PKCE verifier for Google (Google requires PKCE too)
    our_verifier  = base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode()
    our_challenge = base64.urlsafe_b64encode(
        hashlib.sha256(our_verifier.encode()).digest()
    ).rstrip(b"=").decode()

    await oauth_state_set(internal_state, {
        "claude_redirect_uri":   redirect_uri,
        "claude_state":          state,
        "claude_code_challenge": code_challenge,
        "our_verifier":          our_verifier,
    })

    params = {
        "client_id":             settings.GMAIL_CLIENT_ID,
        "redirect_uri":          _google_callback_url(),
        "response_type":         "code",
        "scope":                 _GMAIL_SCOPES,
        "access_type":           "offline",
        "prompt":                "consent",
        "state":                 internal_state,
        "code_challenge":        our_challenge,
        "code_challenge_method": "S256",
    }
    google_url = f"{_GOOGLE_AUTH_URL}?{urllib.parse.urlencode(params)}"
    logger.info("oauth_authorize → Google, internal_state=%s", internal_state)
    return RedirectResponse(google_url)


# ── /oauth/google/callback — Google redirects back here ──────────────────────

@router.get("/oauth/google/callback")
async def oauth_google_callback(
    code:  str = Query(default=""),
    state: str = Query(default=""),
    error: str = Query(default=""),
):
    """
    Google redirects here after user consents.
    We exchange the code for tokens, then redirect back to Claude.
    """
    pending = await oauth_state_pop(state)
    if not pending:
        logger.warning("oauth_google_callback: unknown state=%s", state)
        return JSONResponse({"error": "invalid_state"}, status_code=400)

    claude_redirect_uri   = pending["claude_redirect_uri"]
    claude_state          = pending["claude_state"]
    claude_code_challenge = pending["claude_code_challenge"]
    our_verifier          = pending["our_verifier"]

    if error:
        err_qs = urllib.parse.urlencode({"error": error, "state": claude_state})
        return RedirectResponse(f"{claude_redirect_uri}?{err_qs}")

    # Exchange code with Google
    payload: dict = {
        "code":          code,
        "client_id":     settings.GMAIL_CLIENT_ID,
        "redirect_uri":  _google_callback_url(),
        "grant_type":    "authorization_code",
        "code_verifier": our_verifier,
    }
    if settings.GMAIL_CLIENT_SECRET:
        payload["client_secret"] = settings.GMAIL_CLIENT_SECRET

    async with pooled_request_client(GMAIL_CLIENT, timeout=15.0) as c:
        r = await c.post(_GOOGLE_TOKEN_URL, data=payload)

    if r.status_code != 200:
        logger.warning("Google token exchange failed: %s", r.text)
        err_qs = urllib.parse.urlencode({"error": "token_exchange_failed", "state": claude_state})
        return RedirectResponse(f"{claude_redirect_uri}?{err_qs}")

    tokens       = r.json()
    access_token = tokens.get("access_token", "")

    # Issue an opaque code that Claude will exchange at /oauth/token
    opaque_code = secrets.token_urlsafe(32)
    await oauth_code_set(opaque_code, access_token)

    logger.info("oauth_google_callback: issued opaque_code for claude_state=%s", claude_state)

    qs = urllib.parse.urlencode({"code": opaque_code, "state": claude_state})
    return RedirectResponse(f"{claude_redirect_uri}?{qs}")


# ── /oauth/token — Claude exchanges opaque code for access_token ──────────────

@router.post("/oauth/token")
async def oauth_token(request: Request):
    """
    Claude POSTs here with the opaque code.
    We return the Google access_token as a Bearer token.
    Claude will then send it as Authorization: Bearer <token> on every MCP call.
    """
    # Accept both form-encoded and JSON bodies
    content_type = request.headers.get("content-type", "")
    if "application/json" in content_type:
        body = await request.json()
    else:
        form = await request.form()
        body = dict(form)

    grant_type = body.get("grant_type", "")
    code       = body.get("code", "")

    if grant_type != "authorization_code":
        return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)

    access_token = await oauth_code_pop(code)
    if not access_token:
        logger.warning("oauth_token: unknown or already-used code")
        return JSONResponse({"error": "invalid_grant"}, status_code=400)

    logger.info("oauth_token: issued access_token to Claude")
    return JSONResponse({
        "access_token": access_token,
        "token_type":   "Bearer",
        "expires_in":   3600,
        "scope":        "integrations:read integrations:write",
    })
