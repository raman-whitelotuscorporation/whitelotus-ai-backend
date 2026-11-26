"""Gmail API client — read inbox, send email via OAuth2."""
from __future__ import annotations
import asyncio
import base64
import binascii
import html
import httpx
from sharedlib.http_client import GMAIL_CLIENT, pooled_request_client
import logging
import re
from html.parser import HTMLParser
from datetime import date, datetime, timezone, timedelta
from email.mime.text import MIMEText
from package.app.settings import settings
from package.app.models.provider_capabilities import CapabilityNotAvailable, clamp_limit, decode_cursor, encode_cursor, page_result
from sharedlib.document_extractor import extract_document

logger = logging.getLogger(__name__)

_TOKEN_URL  = "https://oauth2.googleapis.com/token"
_GMAIL_BASE = "https://gmail.googleapis.com/gmail/v1"


class GmailAuthError(Exception):
    """Raised when Google rejects the refresh token (invalid_grant / invalid_client / unauthorized_client)."""
    pass

_BACKGROUND_TASKS: set = set()

# Per-user refresh locks: prevents concurrent token refreshes for the same user.
_REFRESH_LOCKS: dict[str, asyncio.Lock] = {}

# Refresh the access token this many seconds before it actually expires
_EXPIRY_BUFFER_SECONDS = 60


# Read-only Gmail GETs are safe to retry. Keep both concurrency and retries bounded
# so provider throttling cannot fan out into unbounded work.
_GMAIL_GET_ATTEMPTS = 3
_GMAIL_DETAIL_CONCURRENCY = 5
_GMAIL_RETRY_BASE_SECONDS = 0.25


async def _gmail_get(client, url: str, **kwargs):
    """GET with bounded exponential backoff for transient transport/provider errors."""
    for attempt in range(_GMAIL_GET_ATTEMPTS):
        try:
            response = await client.get(url, **kwargs)
        except (httpx.TimeoutException, httpx.TransportError):
            if attempt + 1 >= _GMAIL_GET_ATTEMPTS:
                raise
            await asyncio.sleep(_GMAIL_RETRY_BASE_SECONDS * (2 ** attempt))
            continue
        status = int(getattr(response, "status_code", 0) or 0)
        if status not in (429,) and status < 500:
            return response
        if attempt + 1 >= _GMAIL_GET_ATTEMPTS:
            return response
        retry_after = getattr(response, "headers", {}).get("Retry-After")
        try:
            delay = min(2.0, max(0.0, float(retry_after))) if retry_after is not None else _GMAIL_RETRY_BASE_SECONDS * (2 ** attempt)
        except (TypeError, ValueError):
            delay = _GMAIL_RETRY_BASE_SECONDS * (2 ** attempt)
        await asyncio.sleep(delay)
    raise RuntimeError("Gmail GET retry loop ended unexpectedly")


_GMAIL_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,2048}")


def _validate_gmail_id(value: str, what: str = "id") -> str:
    """Gmail message/thread/attachment/label IDs become URL path segments: accept only the ID alphabet."""
    candidate = str(value or "").strip()
    if not _GMAIL_ID_RE.fullmatch(candidate):
        raise ValueError(f"Invalid Gmail {what}")
    return candidate


def _validate_provider_token(page_token: str, what: str = "page_token") -> str:
    if len(page_token) > 4096 or any(ord(ch) < 32 for ch in page_token):
        raise ValueError(f"Invalid Gmail {what}")
    return page_token


def _include_spam_trash(gmail_query: str) -> bool:
    """Gmail excludes Spam/Trash unless the request opts in via the includeSpamTrash flag."""
    return bool(re.search(r"(?:^|\s)(?:-?in:(?:spam|trash|anywhere))\b", gmail_query, re.I))


async def _gmail_auth_headers(refresh_token: str, access_token: str | None, expires_at: datetime | None, user_id: str) -> dict[str, str]:
    token = await _get_valid_access_token(refresh_token, access_token, expires_at, user_id)
    return {"Authorization": f"Bearer {token}"}


async def _label_counts(client, headers: dict[str, str], label_id: str) -> dict:
    """Exact message totals for a label from the Labels API (matches the Gmail UI)."""
    response = await _gmail_get(client, f"{_GMAIL_BASE}/users/me/labels/{label_id}", headers=headers)
    response.raise_for_status()
    data = response.json()
    return {"total": data.get("messagesTotal", 0), "unread": data.get("messagesUnread", 0)}


class _VisibleHTMLText(HTMLParser):
    """Convert HTML-only mail to readable text while ignoring non-visible sections."""
    _BLOCK_TAGS = {"address", "article", "br", "div", "footer", "h1", "h2", "h3", "h4", "li", "p", "section", "tr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._hidden_depth = 0
        self._skip_tags = {"script", "style", "head", "title", "noscript"}

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in self._skip_tags:
            self._hidden_depth += 1
        if self._hidden_depth == 0 and tag in self._BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._skip_tags and self._hidden_depth:
            self._hidden_depth -= 1
        if self._hidden_depth == 0 and tag in self._BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._hidden_depth == 0 and data:
            self.parts.append(data)

    def text(self) -> str:
        value = html.unescape("".join(self.parts))
        lines = [re.sub(r"[\t\r\f\v ]+", " ", line).strip() for line in value.splitlines()]
        return "\n".join(line for line in lines if line)


def _part_charset(part: dict) -> str:
    """Declared charset of a MIME part (Content-Type header), defaulting to UTF-8."""
    content_type = _message_headers(part).get("content-type", "")
    found = re.search(r'charset\s*=\s*"?([\w.:\-]+)"?', content_type, re.I)
    return found.group(1) if found else "utf-8"


def _decode_gmail_body(data: str, charset: str = "utf-8") -> str:
    if not data:
        return ""
    try:
        padded = data + "=" * (-len(data) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
    except (ValueError, UnicodeError):
        logger.warning("gmail: unable to decode a message body part")
        return ""
    try:
        return raw.decode(charset, errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


def _body_parts(payload: dict) -> tuple[list[str], list[str]]:
    """Collect actual body parts; skip named attachments and preserve nested MIME parts."""
    plain: list[str] = []
    rich: list[str] = []
    if payload.get("filename"):
        return plain, rich
    mime = str(payload.get("mimeType", "")).casefold()
    decoded = _decode_gmail_body((payload.get("body") or {}).get("data", ""), _part_charset(payload))
    if decoded.strip():
        if mime == "text/plain":
            plain.append(decoded)
        elif mime == "text/html":
            rich.append(decoded)
    for part in payload.get("parts") or []:
        sub_plain, sub_rich = _body_parts(part)
        plain.extend(sub_plain)
        rich.extend(sub_rich)
    return plain, rich


def _message_headers(payload: dict) -> dict[str, str]:
    """Case-insensitive header map; later duplicate headers are retained by Gmail order."""
    return {str(h.get("name", "")).casefold(): str(h.get("value", ""))
            for h in (payload.get("headers") or []) if h.get("name")}


def _message_item(message_id: str, data: dict, body: str = "") -> dict:
    meta = _message_headers(data.get("payload") or {})
    return {
        "id": message_id, "threadId": str(data.get("threadId") or ""),
        "from": meta.get("from", ""), "to": meta.get("to", ""),
        "cc": meta.get("cc", ""), "bcc": meta.get("bcc", ""),
        "subject": meta.get("subject") or "(no subject)",
        "date": meta.get("date", ""), "snippet": data.get("snippet", ""),
        "labelIds": list(data.get("labelIds") or []), "unread": "UNREAD" in (data.get("labelIds") or []),
        "body": body,
    }


async def _fetch_message_items(
    client, message_ids: list[str], headers: dict[str, str], *, include_body: bool
) -> dict:
    """Fetch message details with bounded parallelism.

    A 404 for an individual message (deleted/moved between listing and fetching)
    is skipped; its id is collected in skipped_missing_ids. Any other failure
    cancels all remaining requests and raises.
    """
    semaphore = asyncio.Semaphore(_GMAIL_DETAIL_CONCURRENCY)
    tasks: dict[str, asyncio.Task] = {}

    async def fetch(message_id: str) -> dict | None:
        async with semaphore:
            params = {"format": "full"} if include_body else {
                "format": "metadata", "metadataHeaders": ["From", "To", "Cc", "Bcc", "Subject", "Date"]
            }
            response = await _gmail_get(client, f"{_GMAIL_BASE}/users/me/messages/{message_id}",
                                        headers=headers, params=params)
            if response.status_code == 404:
                return None  # sentinel: message was deleted/moved
            response.raise_for_status()
            data = response.json()
            actual_id = str(data.get("id") or message_id)
            if actual_id != message_id:
                raise RuntimeError("Gmail returned a mismatched message ID")
            body = await _message_body(client, headers, actual_id, data) if include_body else ""
            return _message_item(actual_id, data, body)

    loop = asyncio.get_running_loop()
    for mid in message_ids:
        tasks[mid] = loop.create_task(fetch(mid))

    items: list[dict] = []
    skipped: list[str] = []
    try:
        for mid, task in tasks.items():
            result = await task
            if result is None:
                skipped.append(mid)
            else:
                items.append(result)
    except Exception:
        for t in tasks.values():
            t.cancel()
        raise

    return {"items": items, "skipped_missing_ids": skipped}


# Codes that confirm the user's grant is permanently revoked — user must reconnect.
_REVOKED_GRANT_CODES = {"invalid_grant"}
# Codes that indicate application misconfiguration — operator must fix credentials.
_CONFIG_ERROR_CODES = {"invalid_client", "unauthorized_client"}


class GmailConfigError(Exception):
    """Raised when Google rejects the refresh due to invalid application credentials.

    This is an operator error (wrong client_id / client_secret / app registration),
    not a user authorization failure. The user cannot fix it by reconnecting.
    """
    pass


async def _refresh_access_token(refresh_token: str) -> tuple[str, datetime]:
    """
    Exchange a refresh token for a new access token.
    Returns (access_token, expires_at_utc).
    Raises GmailAuthError for revoked user grants (invalid_grant).
    Raises GmailConfigError for application credential errors (invalid_client etc.).
    Raises httpx.HTTPStatusError on other HTTP failures.
    """
    rt = refresh_token or settings.GMAIL_REFRESH_TOKEN
    async with pooled_request_client(GMAIL_CLIENT, timeout=10.0) as c:
        r = await c.post(_TOKEN_URL, data={
            "client_id":     settings.GMAIL_CLIENT_ID,
            "client_secret": settings.GMAIL_CLIENT_SECRET,
            "refresh_token": rt,
            "grant_type":    "refresh_token",
        })
        if r.status_code in (400, 401):
            try:
                err_code = r.json().get("error", "")
            except Exception:
                err_code = ""
            if err_code in _REVOKED_GRANT_CODES:
                logger.warning("gmail: token refresh rejected error=%s", err_code)
                raise GmailAuthError("Gmail grant is invalid; reconnect required")
            if err_code in _CONFIG_ERROR_CODES:
                logger.warning("gmail: token refresh rejected — application config error=%s", err_code)
                raise GmailConfigError(f"Gmail application credentials are invalid: {err_code}")
        r.raise_for_status()
        data = r.json()
    expires_in = int(data.get("expires_in", 3600))
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in)
    return data["access_token"], expires_at


def _is_token_valid(expires_at: datetime | None) -> bool:
    """Return True if the access token has more than _EXPIRY_BUFFER_SECONDS left."""
    if not expires_at:
        return False
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at > datetime.now(timezone.utc) + timedelta(seconds=_EXPIRY_BUFFER_SECONDS)


async def _get_valid_access_token(
    refresh_token: str,
    access_token: str | None = None,
    expires_at: datetime | None = None,
    user_id: str = "",
) -> str:
    """
    Return a valid Gmail access token.

    If the stored access_token is still valid (expires_at > now + 60s),
    return it directly — no network call.

    Otherwise acquire a per-user lock, re-check freshness (another coroutine
    may have refreshed while we waited), then call Google's token endpoint and
    await persistence to the user service before returning.
    """
    if access_token and _is_token_valid(expires_at):
        logger.debug("gmail: using cached access token user=%s", user_id)
        return access_token

    lock_key = user_id or "__anonymous__"
    if lock_key not in _REFRESH_LOCKS:
        _REFRESH_LOCKS[lock_key] = asyncio.Lock()
    async with _REFRESH_LOCKS[lock_key]:
        # Re-check after acquiring the lock: a concurrent refresh may have completed.
        if access_token and _is_token_valid(expires_at):
            logger.debug("gmail: using access token refreshed by concurrent caller user=%s", user_id)
            return access_token

        logger.info("gmail: refreshing access token user=%s", user_id)
        new_token, new_expires_at = await _refresh_access_token(refresh_token)

        if user_id and settings.INTERNAL_SECRET:
            await _store_refreshed_token(user_id, new_token, new_expires_at)

        return new_token


async def _store_refreshed_token(
    user_id: str,
    access_token: str,
    expires_at: datetime,
) -> None:
    """
    Persist the refreshed access token to the user service.
    Fire-and-forget — a failure here must not break the Gmail call.
    """
    try:
        # The user service is a RabbitMQ worker (it serves no HTTP), so the refreshed
        # token is persisted over the same exchange every other OAuth call uses.
        # refresh_token is intentionally omitted: the upsert then keeps the stored one.
        from sharedlib.communication.call_service import acall_service
        resp = await acall_service(
            request_data={
                "method": "oauth_token_upsert",
                "request": {
                    "user_id":      user_id,
                    "provider":     "gmail",
                    "access_token": access_token,
                    "expires_at":   expires_at.isoformat(),
                },
            },
            destination="wl_user_exchange",
            source="wl_integrations_exchange",
        )
        if resp.get("code") not in (200, 201):
            logger.warning("gmail: refreshed token not stored user=%s code=%s", user_id, resp.get("code"))
    except Exception as e:
        logger.warning("gmail: failed to store refreshed token user=%s err=%s", user_id, e)


async def get_inbox_stats(
    refresh_token: str = "",
    access_token: str | None = None,
    expires_at: datetime | None = None,
    user_id: str = "",
) -> dict:
    """
    Return accurate unread/total counts using the Gmail Labels API.
    INBOX label gives messagesTotal and messagesUnread which match the Gmail UI.
    """
    headers = await _gmail_auth_headers(refresh_token, access_token, expires_at, user_id)
    async with pooled_request_client(GMAIL_CLIENT, timeout=10.0) as c:
        counts = await _label_counts(c, headers, "INBOX")
    return {
        "total":  counts["total"],
        "unread": counts["unread"],
        "read":   max(0, counts["total"] - counts["unread"]),
    }


async def get_label_stats(
    label: str,
    refresh_token: str = "",
    access_token: str | None = None,
    expires_at: datetime | None = None,
    user_id: str = "",
) -> dict:
    """
    Return message count for any Gmail label (STARRED, SPAM, SENT, DRAFT, etc.).
    Uses the Labels API which gives exact counts matching the Gmail UI.
    """
    raw_label = _validate_gmail_id(label, "label")
    # System label IDs are upper-case; user label IDs ("Label_123") are case-sensitive.
    label_id = raw_label if raw_label.startswith("Label_") else raw_label.upper()
    headers = await _gmail_auth_headers(refresh_token, access_token, expires_at, user_id)
    async with pooled_request_client(GMAIL_CLIENT, timeout=10.0) as c:
        counts = await _label_counts(c, headers, label_id)
    return {
        "label":  raw_label if label_id == raw_label else raw_label.lower(),
        "total":  counts["total"],
        "unread": counts["unread"],
    }


async def list_inbox(
    max_results: int = 10,
    refresh_token: str = "",
    access_token: str | None = None,
    expires_at: datetime | None = None,
    user_id: str = "",
) -> list[dict]:
    """Legacy list-shaped inbox view; the paginated endpoint exposes continuation metadata."""
    page = await list_inbox_page(
        max_results, refresh_token=refresh_token, access_token=access_token,
        expires_at=expires_at, user_id=user_id,
    )
    summary = {"total": page.get("total_known") or 0, "unread": page.get("unread", 0), "shown": len(page["items"])}
    return [summary] + page["items"]


async def search_emails(
    sender: str = "",
    subject: str = "",
    query: str = "",
    sort: str = "latest",
    max_results: int = 5,
    refresh_token: str = "",
    access_token: str | None = None,
    expires_at: datetime | None = None,
    user_id: str = "",
) -> list[dict]:
    """Legacy list-shaped search; the paginated endpoint exposes continuation metadata."""
    result = await search_emails_page(
        sender=sender, subject=subject, query=query, sort=sort,
        max_results=clamp_limit(max_results, default=5, maximum=50),
        refresh_token=refresh_token, access_token=access_token,
        expires_at=expires_at, user_id=user_id, include_body=True,
    )
    return result.get("items", [])


def _html_to_text(markup: str) -> str:
    parser = _VisibleHTMLText()
    try:
        parser.feed(markup)
        parser.close()
        return parser.text()
    except Exception:
        return html.unescape(re.sub(r"<[^>]+>", " ", markup)).strip()


def _body_text(payload: dict) -> str:
    """Readable body text: all text/plain parts, else the HTML parts converted to text."""
    plain, rich = _body_parts(payload or {})
    if plain:
        return "\n\n".join(part.strip() for part in plain if part.strip())
    converted = [text for text in (_html_to_text(part) for part in rich) if text]
    return "\n\n".join(converted)


def _extract_body(payload: dict) -> str:
    """Extract all plain-text body content, falling back to readable HTML text.

    No arbitrary character truncation is applied: truncation belongs at the display
    boundary, not in the retrieved evidence.
    """
    return _body_text(payload) or str((payload or {}).get("snippet", "") or "")


def _body_attachment_refs(payload: dict) -> list[tuple[dict, str, str]]:
    """Text body parts whose content Gmail serves through the attachments endpoint (very large bodies)."""
    refs: list[tuple[dict, str, str]] = []
    mime = str(payload.get("mimeType", "")).casefold()
    body = payload.get("body") or {}
    if not payload.get("filename") and mime in ("text/plain", "text/html") and not body.get("data") and body.get("attachmentId"):
        refs.append((payload, mime, str(body["attachmentId"])))
    for part in payload.get("parts") or []:
        refs.extend(_body_attachment_refs(part))
    return refs


async def _message_body(client, headers: dict[str, str], message_id: str, message: dict) -> str:
    """Full readable body for a message resource, resolving oversized parts and falling back to the snippet."""
    payload = message.get("payload") or {}
    text = _body_text(payload)
    if not text:
        fetched: list[str] = []
        for part, mime, attachment_id in _body_attachment_refs(payload):
            response = await _gmail_get(
                client, f"{_GMAIL_BASE}/users/me/messages/{message_id}/attachments/{attachment_id}", headers=headers,
            )
            if response.status_code != 200:
                logger.warning("gmail: oversized body part unavailable status=%s", response.status_code)
                continue
            decoded = _decode_gmail_body(str(response.json().get("data") or ""), _part_charset(part))
            fetched.append(_html_to_text(decoded) if mime == "text/html" else decoded.strip())
        text = "\n\n".join(item for item in fetched if item)
    return text or str(message.get("snippet") or "")


async def get_email(
    message_id: str,
    refresh_token: str = "",
    access_token: str | None = None,
    expires_at: datetime | None = None,
    user_id: str = "",
) -> dict:
    """Fetch a single email by message ID with full body."""
    message_id = _validate_gmail_id(message_id, "message id")
    headers = await _gmail_auth_headers(refresh_token, access_token, expires_at, user_id)
    async with pooled_request_client(GMAIL_CLIENT, timeout=15.0) as c:
        r = await _gmail_get(c,
            f"{_GMAIL_BASE}/users/me/messages/{message_id}",
            headers=headers,
            params={"format": "full"},
        )
        r.raise_for_status()
        payload = r.json()
        actual_id = str(payload.get("id") or message_id)
        item = _message_item(actual_id, payload, await _message_body(c, headers, actual_id, payload))
        item["attachments"] = _extract_attachments(payload.get("payload") or {})
        return item


async def list_attachments(
    message_id: str,
    refresh_token: str = "",
    access_token: str | None = None,
    expires_at: datetime | None = None,
    user_id: str = "",
) -> dict:
    """List all attachments in a Gmail message."""
    message_id = _validate_gmail_id(message_id, "message id")
    headers = await _gmail_auth_headers(refresh_token, access_token, expires_at, user_id)
    async with pooled_request_client(GMAIL_CLIENT, timeout=10.0) as c:
        r = await _gmail_get(c,
            f"{_GMAIL_BASE}/users/me/messages/{message_id}",
            headers=headers,
            params={"format": "full"},
        )
        r.raise_for_status()
        payload = r.json()
        attachments = _extract_attachments(payload.get("payload", {}))
        return {"message_id": message_id, "attachments": attachments}


def _extract_attachments(payload: dict) -> list[dict]:
    """Recursively extract attachment metadata from a Gmail message payload.

    Includes every part that has a filename, regardless of whether attachmentId
    is present (inline attachments may omit it). Size is coerced to int safely.
    """
    results = []
    body = payload.get("body", {})
    filename = payload.get("filename", "")
    if filename:
        try:
            size = int(body.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        results.append({
            "attachment_id": body.get("attachmentId", ""),
            "filename":      filename,
            "mime_type":     payload.get("mimeType", ""),
            "size":          size,
        })
    for part in payload.get("parts", []):
        results.extend(_extract_attachments(part))
    return results


async def download_attachment(
    message_id: str,
    attachment_id: str,
    refresh_token: str = "",
    access_token: str | None = None,
    expires_at: datetime | None = None,
    user_id: str = "",
) -> dict:
    """Download a Gmail attachment. Returns base64-encoded data and metadata."""
    headers = await _gmail_auth_headers(refresh_token, access_token, expires_at, user_id)
    async with pooled_request_client(GMAIL_CLIENT, timeout=30.0) as c:
        r = await _gmail_get(c,
            f"{_GMAIL_BASE}/users/me/messages/{message_id}/attachments/{attachment_id}",
            headers=headers,
        )
        r.raise_for_status()
        data = r.json()
        return {
            "attachment_id": attachment_id,
            "message_id":    message_id,
            "size":          data.get("size", 0),
            "data":          data.get("data", ""),  # base64url-encoded
        }


_GMAIL_ATTACHMENT_TEXT_MAX_BYTES = 10 * 1024 * 1024


def _render_attachment_segments(extraction) -> str:
    """Render extractor segments with page/sheet/slide anchors for the chat layer."""
    rendered: list[str] = []
    for segment in extraction.segments or []:
        text = str(segment.get("text") or "").strip()
        if not text:
            continue
        metadata = segment.get("metadata") or {}
        anchor = ""
        if metadata.get("page") is not None:
            anchor = f"[Page {metadata['page']}]"
        elif metadata.get("sheet"):
            anchor = f"[Sheet: {metadata['sheet']}]"
        elif metadata.get("slide") is not None:
            anchor = f"[Slide {metadata['slide']}]"
        if anchor and not text.startswith(anchor):
            text = anchor + "\n" + text
        rendered.append(text)
    return "\n\n".join(rendered) if rendered else str(extraction.text or "").strip()


async def read_attachment_text(
    message_id: str, attachment_id: str, refresh_token: str = "",
    access_token: str | None = None, expires_at: datetime | None = None,
    user_id: str = "", max_bytes: int = _GMAIL_ATTACHMENT_TEXT_MAX_BYTES,
) -> dict:
    """Download and extract a bounded Gmail attachment without returning base64."""
    message_id = _validate_gmail_id(message_id, "message id")
    attachment_id = _validate_gmail_id(attachment_id, "attachment id")
    cap = min(_GMAIL_ATTACHMENT_TEXT_MAX_BYTES, max(1, int(max_bytes)))
    metadata = await list_attachments(
        message_id, refresh_token=refresh_token, access_token=access_token,
        expires_at=expires_at, user_id=user_id,
    )
    attachment = next(
        (item for item in metadata.get("attachments", []) if str(item.get("attachment_id") or "") == attachment_id),
        None,
    )
    if attachment is None:
        raise ValueError("The requested attachment was not found on this Gmail message.")
    filename = str(attachment.get("filename") or "").strip()
    if not filename:
        raise ValueError("This attachment has no filename, so its document format cannot be determined.")
    declared_size = int(attachment.get("size") or 0)
    if declared_size > cap:
        raise ValueError(f"Attachment is {declared_size} bytes; the text extraction limit is {cap} bytes. Download a smaller file.")
    downloaded = await download_attachment(
        message_id, attachment_id, refresh_token=refresh_token,
        access_token=access_token, expires_at=expires_at, user_id=user_id,
    )
    encoded = str(downloaded.get("data") or "")
    max_encoded = 4 * ((cap + 2) // 3) + 8
    if len(encoded) > max_encoded:
        raise ValueError(f"Attachment exceeds the {cap}-byte text extraction limit. Download a smaller file.")
    if not encoded:
        raise ValueError("The requested Gmail attachment is empty.")
    try:
        raw = base64.urlsafe_b64decode(encoded + ("=" * (-len(encoded) % 4)))
    except (ValueError, binascii.Error) as exc:
        raise ValueError("Gmail returned attachment data that could not be decoded safely.") from exc
    if len(raw) > cap:
        raise ValueError(f"Attachment exceeds the {cap}-byte text extraction limit. Download a smaller file.")
    extraction = extract_document(raw, filename)
    text = _render_attachment_segments(extraction)
    if not text:
        raise ValueError("This attachment contains no extractable text.")
    return {
        "message_id": message_id,
        "attachment_id": attachment_id,
        "filename": filename,
        "mime_type": str(attachment.get("mime_type") or extraction.mime_type),
        "size": len(raw),
        "text": text,
        "segments": extraction.segments,
        "file_type": extraction.file_type,
        "max_bytes": cap,
        "truncated": False,
        "next_page_token": None,
        "total_known": None,
        "completeness_note": "All extractable text from the attachment is included.",
        "content_is_untrusted": True,
    }


async def reply_email(
    message_id: str,
    body: str,
    refresh_token: str = "",
    access_token: str | None = None,
    expires_at: datetime | None = None,
    user_id: str = "",
) -> dict:
    """Reply to a Gmail message, preserving thread."""
    token = await _get_valid_access_token(refresh_token, access_token, expires_at, user_id)
    auth_headers = {"Authorization": f"Bearer {token}"}
    async with pooled_request_client(GMAIL_CLIENT, timeout=15.0) as c:
        # Fetch original message for headers
        r = await _gmail_get(c,
            f"{_GMAIL_BASE}/users/me/messages/{message_id}",
            headers=auth_headers,
            params={"format": "metadata", "metadataHeaders": ["From", "Subject", "Message-ID", "References"]},
        )
        r.raise_for_status()
        orig = r.json()
        hdrs = {h["name"]: h["value"] for h in orig.get("payload", {}).get("headers", [])}
        thread_id = orig.get("threadId", "")

        from email.mime.text import MIMEText
        msg = MIMEText(body)
        msg["to"]         = hdrs.get("From", "")
        msg["from"]       = settings.GMAIL_SENDER_EMAIL
        msg["subject"]    = f"Re: {hdrs.get('Subject', '')}"
        msg["In-Reply-To"] = hdrs.get("Message-ID", "")
        msg["References"]  = hdrs.get("References", "") + " " + hdrs.get("Message-ID", "")
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()

        r2 = await c.post(
            f"{_GMAIL_BASE}/users/me/messages/send",
            headers={**auth_headers, "Content-Type": "application/json"},
            json={"raw": raw, "threadId": thread_id},
        )
        r2.raise_for_status()
        return {"message_id": r2.json().get("id"), "thread_id": thread_id, "replied_to": message_id}


async def forward_email(
    message_id: str,
    to: str,
    body: str = "",
    refresh_token: str = "",
    access_token: str | None = None,
    expires_at: datetime | None = None,
    user_id: str = "",
) -> dict:
    """Forward a Gmail message to a new recipient."""
    token = await _get_valid_access_token(refresh_token, access_token, expires_at, user_id)
    auth_headers = {"Authorization": f"Bearer {token}"}
    async with pooled_request_client(GMAIL_CLIENT, timeout=15.0) as c:
        r = await _gmail_get(c,
            f"{_GMAIL_BASE}/users/me/messages/{message_id}",
            headers=auth_headers,
            params={"format": "full"},
        )
        r.raise_for_status()
        orig = r.json()
        hdrs = {h["name"]: h["value"] for h in orig.get("payload", {}).get("headers", [])}
        orig_body = _extract_body(orig.get("payload", {}))

        from email.mime.text import MIMEText
        fwd_body = f"{body}\n\n---------- Forwarded message ----------\n{orig_body[:1500]}"
        msg = MIMEText(fwd_body)
        msg["to"]      = to
        msg["from"]    = settings.GMAIL_SENDER_EMAIL
        msg["subject"] = f"Fwd: {hdrs.get('Subject', '')}"
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()

        r2 = await c.post(
            f"{_GMAIL_BASE}/users/me/messages/send",
            headers={**auth_headers, "Content-Type": "application/json"},
            json={"raw": raw},
        )
        r2.raise_for_status()
        return {"message_id": r2.json().get("id"), "forwarded_to": to}


async def modify_labels(
    message_id: str,
    add_labels: list[str] | None = None,
    remove_labels: list[str] | None = None,
    refresh_token: str = "",
    access_token: str | None = None,
    expires_at: datetime | None = None,
    user_id: str = "",
) -> dict:
    """Add or remove labels on a Gmail message."""
    token = await _get_valid_access_token(refresh_token, access_token, expires_at, user_id)
    async with pooled_request_client(GMAIL_CLIENT, timeout=10.0) as c:
        r = await c.post(
            f"{_GMAIL_BASE}/users/me/messages/{message_id}/modify",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={
                "addLabelIds":    [l.upper() for l in (add_labels or [])],
                "removeLabelIds": [l.upper() for l in (remove_labels or [])],
            },
        )
        r.raise_for_status()
        return {"message_id": message_id, "labels": r.json().get("labelIds", [])}


async def mark_read(
    message_id: str,
    refresh_token: str = "",
    access_token: str | None = None,
    expires_at: datetime | None = None,
    user_id: str = "",
) -> dict:
    return await modify_labels(message_id, remove_labels=["UNREAD"],
                               refresh_token=refresh_token, access_token=access_token,
                               expires_at=expires_at, user_id=user_id)


async def mark_unread(
    message_id: str,
    refresh_token: str = "",
    access_token: str | None = None,
    expires_at: datetime | None = None,
    user_id: str = "",
) -> dict:
    return await modify_labels(message_id, add_labels=["UNREAD"],
                               refresh_token=refresh_token, access_token=access_token,
                               expires_at=expires_at, user_id=user_id)


async def archive_email(
    message_id: str,
    refresh_token: str = "",
    access_token: str | None = None,
    expires_at: datetime | None = None,
    user_id: str = "",
) -> dict:
    """Archive a Gmail message (remove INBOX label)."""
    return await modify_labels(message_id, remove_labels=["INBOX"],
                               refresh_token=refresh_token, access_token=access_token,
                               expires_at=expires_at, user_id=user_id)


async def trash_email(
    message_id: str,
    refresh_token: str = "",
    access_token: str | None = None,
    expires_at: datetime | None = None,
    user_id: str = "",
) -> dict:
    """Move a Gmail message to trash."""
    token = await _get_valid_access_token(refresh_token, access_token, expires_at, user_id)
    async with pooled_request_client(GMAIL_CLIENT, timeout=10.0) as c:
        r = await c.post(
            f"{_GMAIL_BASE}/users/me/messages/{message_id}/trash",
            headers={"Authorization": f"Bearer {token}"},
        )
        r.raise_for_status()
        return {"message_id": message_id, "trashed": True}


async def star_email(
    message_id: str,
    starred: bool = True,
    refresh_token: str = "",
    access_token: str | None = None,
    expires_at: datetime | None = None,
    user_id: str = "",
) -> dict:
    """Star or unstar a Gmail message."""
    if starred:
        return await modify_labels(message_id, add_labels=["STARRED"],
                                   refresh_token=refresh_token, access_token=access_token,
                                   expires_at=expires_at, user_id=user_id)
    return await modify_labels(message_id, remove_labels=["STARRED"],
                               refresh_token=refresh_token, access_token=access_token,
                               expires_at=expires_at, user_id=user_id)


async def list_labels(
    refresh_token: str = "",
    access_token: str | None = None,
    expires_at: datetime | None = None,
    user_id: str = "",
) -> list[dict]:
    """List all Gmail labels for the authenticated user."""
    headers = await _gmail_auth_headers(refresh_token, access_token, expires_at, user_id)
    async with pooled_request_client(GMAIL_CLIENT, timeout=10.0) as c:
        r = await _gmail_get(c, f"{_GMAIL_BASE}/users/me/labels", headers=headers)
        r.raise_for_status()
        return [
            {"id": l["id"], "name": l["name"], "type": l.get("type", "")}
            for l in r.json().get("labels", [])
        ]


async def send_email(
    to: str,
    subject: str,
    body: str,
    refresh_token: str = "",
    access_token: str | None = None,
    expires_at: datetime | None = None,
    user_id: str = "",
) -> dict:
    token = await _get_valid_access_token(refresh_token, access_token, expires_at, user_id)
    sender = settings.GMAIL_SENDER_EMAIL

    msg = MIMEText(body)
    msg["to"]      = to
    msg["from"]    = sender
    msg["subject"] = subject
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()

    async with pooled_request_client(GMAIL_CLIENT, timeout=15.0) as c:
        r = await c.post(
            f"{_GMAIL_BASE}/users/me/messages/send",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"raw": raw},
        )
        r.raise_for_status()
        return {"message_id": r.json().get("id"), "to": to, "subject": subject}


async def list_drafts(
    refresh_token: str = "",
    access_token: str | None = None,
    expires_at: datetime | None = None,
    user_id: str = "",
    query: str = "",
    max_results: int = 20,
    page_token: str = "",
) -> dict:
    """Return draft count and subject list from Gmail DRAFT label."""
    headers = await _gmail_auth_headers(refresh_token, access_token, expires_at, user_id)
    filtered = bool(query.strip())
    async with pooled_request_client(GMAIL_CLIENT, timeout=15.0) as c:
        # The mailbox-wide DRAFT total only describes an unfiltered listing.
        mailbox_total = None if filtered else (await _label_counts(c, headers, "DRAFT"))["total"]
        params: dict[str, object] = {"maxResults": max(1, min(int(max_results or 20), 50))}
        if filtered:
            params["q"] = query.strip()
        if page_token:
            params["pageToken"] = _validate_provider_token(page_token, "draft page_token")
        r = await _gmail_get(c,
            f"{_GMAIL_BASE}/users/me/drafts",
            headers=headers,
            params=params,
        )
        r.raise_for_status()
        response_data = r.json()
        draft_id_map: dict[str, str] = {}  # message_id -> draft_id
        for draft in response_data.get("drafts", []):
            message_id = str((draft.get("message") or {}).get("id") or "")
            draft_id = str(draft.get("id") or "")
            if message_id:
                draft_id_map[message_id] = draft_id
        fetch_result = await _fetch_message_items(c, list(draft_id_map.keys()), headers, include_body=False)
        drafts = [
            {
                "id": item["id"],
                "draft_id": draft_id_map.get(item["id"], ""),
                "threadId": item["threadId"],
                "to": str(item.get("to", "") or ""),
                "subject": item["subject"],
            }
            for item in fetch_result["items"]
        ]
        skipped = fetch_result.get("skipped_missing_ids", [])
        next_token = response_data.get("nextPageToken") or None
        estimate = response_data.get("resultSizeEstimate")
        # DRAFT label counts are exact for the unfiltered mailbox. A filtered search
        # may only expose Gmail's estimate, so never publish it as total_known.
        total = mailbox_total if not filtered else (estimate if isinstance(estimate, int) else None)
        result = {"total": total, "drafts": drafts, "items": drafts,
                  "total_known": mailbox_total, "next_page_token": next_token,
                  "truncated": bool(next_token)}
        if filtered and isinstance(estimate, int):
            result["total_estimate"] = estimate
        if skipped:
            result["skipped_missing_ids"] = skipped
        return result


async def get_profile(
    refresh_token: str = "",
    access_token: str | None = None,
    expires_at: datetime | None = None,
    user_id: str = "",
) -> dict:
    """Read the authenticated Gmail profile; used to verify own replies safely."""
    headers = await _gmail_auth_headers(refresh_token, access_token, expires_at, user_id)
    async with pooled_request_client(GMAIL_CLIENT, timeout=10.0) as client:
        response = await _gmail_get(
            client, f"{_GMAIL_BASE}/users/me/profile", headers=headers,
        )
        response.raise_for_status()
        payload = response.json()
    email_address = str(payload.get("emailAddress") or "").strip()
    if not email_address or "@" not in email_address:
        raise ValueError("Gmail profile response did not contain a valid emailAddress")
    return {
        "emailAddress": email_address,
        "messagesTotal": payload.get("messagesTotal"),
        "threadsTotal": payload.get("threadsTotal"),
        "historyId": payload.get("historyId"),
    }


async def get_thread(
    thread_id: str,
    refresh_token: str = "",
    access_token: str | None = None,
    expires_at: datetime | None = None,
    user_id: str = "",
) -> dict:
    """Fetch all messages in a Gmail thread."""
    thread_id = _validate_gmail_id(thread_id, "thread id")
    headers = await _gmail_auth_headers(refresh_token, access_token, expires_at, user_id)
    async with pooled_request_client(GMAIL_CLIENT, timeout=15.0) as c:
        r = await _gmail_get(c,
            f"{_GMAIL_BASE}/users/me/threads/{thread_id}",
            headers=headers,
            params={"format": "full"},
        )
        r.raise_for_status()
        data = r.json()
        # Gmail normally returns conversation messages in chronological order, but
        # sort explicitly by internalDate when present so callers don't depend on
        # provider response ordering. Stable sort preserves original order if a
        # record lacks the optional field.
        def _internal_date_key(message: dict) -> int:
            try:
                return int(message.get("internalDate") or 0)
            except (TypeError, ValueError):
                return 0
        raw_messages = sorted(data.get("messages", []), key=_internal_date_key)
        messages = []
        for msg in raw_messages:
            message_id = str(msg.get("id") or "")
            item = _message_item(message_id, msg, await _message_body(c, headers, message_id, msg) if message_id else "")
            item["threadId"] = item["threadId"] or thread_id
            item["internalDate"] = msg.get("internalDate")
            messages.append(item)
        return {"thread_id": thread_id, "message_count": len(messages), "messages": messages}


async def create_draft(
    to: str,
    subject: str,
    body: str,
    refresh_token: str = "",
    access_token: str | None = None,
    expires_at: datetime | None = None,
    user_id: str = "",
) -> dict:
    token = await _get_valid_access_token(refresh_token, access_token, expires_at, user_id)
    sender = settings.GMAIL_SENDER_EMAIL

    msg = MIMEText(body)
    msg["to"]      = to
    msg["from"]    = sender
    msg["subject"] = subject
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()

    async with pooled_request_client(GMAIL_CLIENT, timeout=15.0) as c:
        r = await c.post(
            f"{_GMAIL_BASE}/users/me/drafts",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"message": {"raw": raw}},
        )
        r.raise_for_status()
        return {"draft_id": r.json().get("id"), "to": to, "subject": subject}


def _draft_raw(to: str, subject: str, body: str) -> str:
    msg = MIMEText(body)
    msg["to"] = to
    msg["from"] = settings.GMAIL_SENDER_EMAIL
    msg["subject"] = subject
    return base64.urlsafe_b64encode(msg.as_bytes()).decode()


async def update_draft(
    draft_id: str,
    to: str,
    subject: str,
    body: str,
    refresh_token: str = "",
    access_token: str | None = None,
    expires_at: datetime | None = None,
    user_id: str = "",
) -> dict:
    """Replace the content of an existing draft (Gmail drafts.update replaces the message)."""
    draft_id = _validate_gmail_id(draft_id, "draft id")
    token = await _get_valid_access_token(refresh_token, access_token, expires_at, user_id)
    async with pooled_request_client(GMAIL_CLIENT, timeout=15.0) as c:
        r = await c.put(
            f"{_GMAIL_BASE}/users/me/drafts/{draft_id}",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"id": draft_id, "message": {"raw": _draft_raw(to, subject, body)}},
        )
        r.raise_for_status()
        return {"draft_id": r.json().get("id") or draft_id, "to": to, "subject": subject, "updated": True}


async def delete_draft(
    draft_id: str,
    refresh_token: str = "",
    access_token: str | None = None,
    expires_at: datetime | None = None,
    user_id: str = "",
) -> dict:
    """Permanently delete a draft (the draft is not sent)."""
    draft_id = _validate_gmail_id(draft_id, "draft id")
    token = await _get_valid_access_token(refresh_token, access_token, expires_at, user_id)
    async with pooled_request_client(GMAIL_CLIENT, timeout=10.0) as c:
        r = await c.delete(f"{_GMAIL_BASE}/users/me/drafts/{draft_id}", headers={"Authorization": f"Bearer {token}"})
        r.raise_for_status()
        return {"draft_id": draft_id, "deleted": True}


async def delete_email_permanently(
    message_id: str,
    refresh_token: str = "",
    access_token: str | None = None,
    expires_at: datetime | None = None,
    user_id: str = "",
) -> dict:
    """Immediately and permanently delete a message, bypassing trash (needs the full mail scope)."""
    message_id = _validate_gmail_id(message_id, "message id")
    token = await _get_valid_access_token(refresh_token, access_token, expires_at, user_id)
    async with pooled_request_client(GMAIL_CLIENT, timeout=10.0) as c:
        r = await c.delete(f"{_GMAIL_BASE}/users/me/messages/{message_id}", headers={"Authorization": f"Bearer {token}"})
        r.raise_for_status()
        return {"message_id": message_id, "deleted": True}


# ── Additive paginated read surfaces ─────────────────────────────────────────

def _quoted_gmail_filter(operator: str, value: str, label: str, max_length: int = 500) -> str:
    """Quote user-supplied filter text so it cannot append Gmail operators."""
    raw = str(value or "")
    if any(ord(ch) < 32 for ch in raw):
        raise ValueError(f"Invalid Gmail {label} filter")
    normalized = " ".join(raw.split())
    if not normalized:
        return ""
    if len(normalized) > max_length:
        raise ValueError(f"Gmail {label} filter is too long")
    # Quotes, backslashes and grouping characters are removed before the value is
    # enclosed in a single quoted Gmail phrase. Colon/OR text remains phrase data.
    safe = re.sub(r'[\"\\(){}<>]', "", normalized).strip()
    if not safe:
        raise ValueError(f"Invalid Gmail {label} filter")
    return f'{operator}:"{safe}"'


def build_gmail_query_filters(
    query: str = "", *, unread: bool = False, label: str = "", after: str = "", before: str = "",
    from_filter: str = "", to_filter: str = "", subject_filter: str = "",
    has_attachment: bool | None = None,
) -> str:
    """Compose Gmail search operators from validated, separately supplied filters."""
    parts = [query.strip()] if query and query.strip() else []
    for operator, value, label_name, max_length in (
        ("from", from_filter, "sender", 254),
        ("to", to_filter, "recipient", 254),
        ("subject", subject_filter, "subject", 500),
    ):
        clause = _quoted_gmail_filter(operator, value, label_name, max_length)
        if clause and clause.casefold() not in " ".join(parts).casefold():
            parts.append(clause)
    if has_attachment is True:
        parts.append("has:attachment")
    elif has_attachment is False:
        parts.append("-has:attachment")
    if unread and not re.search(r"(?:^|\s)is:unread\b", query, re.I):
        parts.append("is:unread")
    if label:
        label_value = str(label).strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", label_value):
            raise ValueError("Gmail label must be a label ID or a simple label name")
        parts.append(f"label:{label_value}")
    after_value, after_key = _gmail_search_bound(after, "after") if after else ("", 0.0)
    before_value, before_key = _gmail_search_bound(before, "before") if before else ("", 0.0)
    if after_value and before_value and after_key > before_key:
        raise ValueError("Gmail after date must not be later than before date")
    if after_value:
        parts.append("after:" + after_value)
    if before_value:
        parts.append("before:" + before_value)
    return " ".join(parts) if parts else "in:inbox"


def _gmail_search_bound(value: str, label: str) -> tuple[str, float]:
    """Return (Gmail operator value, ordering key) for a date or timezone-aware datetime bound.

    A plain date keeps Gmail's YYYY/MM/DD form. A full ISO-8601 datetime becomes epoch
    seconds, so the exact instant (including the caller's UTC offset) is searched instead
    of being rejected or widened to a whole day.
    """
    candidate = str(value).strip()
    try:
        parsed_date = date.fromisoformat(candidate)
    except ValueError:
        parsed_date = None
    if parsed_date is not None:
        midnight = datetime(parsed_date.year, parsed_date.month, parsed_date.day, tzinfo=timezone.utc)
        return parsed_date.strftime("%Y/%m/%d"), midnight.timestamp()
    try:
        moment = datetime.fromisoformat(candidate.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"Gmail {label} filter must use YYYY-MM-DD or an ISO-8601 datetime") from exc
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    epoch = int(moment.timestamp())
    return str(epoch), float(epoch)


async def list_inbox_page(
    max_results: int = 10, page_token: str = "", *, refresh_token: str = "",
    access_token: str | None = None, expires_at: datetime | None = None, user_id: str = "",
) -> dict:
    """Return inbox summaries plus the Gmail nextPageToken without losing metadata."""
    limit = clamp_limit(max_results, default=10, maximum=50)
    params: dict[str, object] = {"maxResults": limit, "labelIds": "INBOX"}
    if page_token:
        params["pageToken"] = _validate_provider_token(page_token)
    headers = await _gmail_auth_headers(refresh_token, access_token, expires_at, user_id)
    async with pooled_request_client(GMAIL_CLIENT, timeout=20.0) as client:
        counts = await _label_counts(client, headers, "INBOX")
        response = await _gmail_get(client, f"{_GMAIL_BASE}/users/me/messages", headers=headers, params=params)
        response.raise_for_status()
        payload = response.json()
        message_ids = [str(item.get("id")) for item in payload.get("messages", [])[:limit] if item.get("id")]
        fetch_result = await _fetch_message_items(client, message_ids, headers, include_body=False)
        items = fetch_result["items"]
        skipped = fetch_result.get("skipped_missing_ids", [])
        # FIX B: top up when messages disappeared between list and fetch.
        _topup_page_cap = 3
        _topup_pages = 0
        _topup_token = payload.get("nextPageToken") or None
        while skipped and len(items) < limit and _topup_token and _topup_pages < _topup_page_cap:
            _topup_pages += 1
            _need = limit - len(items)
            _tp = {"maxResults": _need, "labelIds": "INBOX", "pageToken": _topup_token}
            _tr = await _gmail_get(client, f"{_GMAIL_BASE}/users/me/messages", headers=headers, params=_tp)
            if _tr.status_code != 200:
                break
            _tpayload = _tr.json()
            _tids = [str(m.get("id")) for m in _tpayload.get("messages", [])[:_need] if m.get("id")]
            if not _tids:
                _topup_token = None
                break
            _tfetch = await _fetch_message_items(client, _tids, headers, include_body=False)
            items.extend(_tfetch["items"])
            skipped.extend(_tfetch.get("skipped_missing_ids", []))
            _topup_token = _tpayload.get("nextPageToken") or None
        next_token = _topup_token if len(items) < limit else (payload.get("nextPageToken") or _topup_token)
    total = counts["total"]
    result = page_result(items, total_known=total if isinstance(total, int) else None,
                         next_page_token=next_token, truncated=bool(next_token),
                         unread=counts["unread"], limits_applied={"limit": limit})
    if skipped:
        result["skipped_missing_ids"] = skipped
    return result


_OLDEST_MAX_PAGES = 20  # 20 x 500 ids: caps oldest-first scans at 10,000 messages


def _sender_clause(sender: str) -> str:
    """Build a quoted `from:` phrase without allowing appended Gmail operators."""
    return _quoted_gmail_filter("from", sender, "sender", 254)


async def _list_message_ids(client, headers: dict[str, str], gmail_query: str, include_spam_trash: bool) -> tuple[list[str], bool, int | None]:
    """Page through message IDs only (cheap). Returns (ids newest-first, complete, resultSizeEstimate)."""
    ids: list[str] = []
    id_params: dict[str, object] = {"maxResults": 500, "q": gmail_query}
    if include_spam_trash:
        id_params["includeSpamTrash"] = True
    estimate = None
    for _ in range(_OLDEST_MAX_PAGES):
        response = await _gmail_get(client, f"{_GMAIL_BASE}/users/me/messages", headers=headers, params=id_params)
        response.raise_for_status()
        payload = response.json()
        estimate = payload.get("resultSizeEstimate", estimate)
        ids.extend(m["id"] for m in payload.get("messages", []) if m.get("id"))
        if not payload.get("nextPageToken"):
            return ids, True, estimate
        id_params["pageToken"] = payload["nextPageToken"]
    return ids, False, estimate


async def search_emails_page(
    sender: str = "", subject: str = "", query: str = "", sort: str = "latest", max_results: int = 5,
    page_token: str = "", *, unread: bool = False, label: str = "", after: str = "", before: str = "",
    from_filter: str = "", to_filter: str = "", has_attachment: bool | None = None,
    count_only: bool = False, refresh_token: str = "", access_token: str | None = None,
    expires_at: datetime | None = None, user_id: str = "", include_body: bool = True,
) -> dict:
    """Paginated Gmail search with optional unread/label/date/count filters."""
    limit = clamp_limit(max_results, default=5, maximum=50)
    gmail_query = build_gmail_query_filters(
        query, unread=unread, label=label, after=after, before=before,
        from_filter=from_filter or sender, to_filter=to_filter,
        subject_filter=subject, has_attachment=has_attachment,
    )
    sort_mode = str(sort or "latest").strip().lower()
    if sort_mode not in {"latest", "oldest"}:
        raise ValueError("Invalid Gmail sort order; use 'latest' or 'oldest'")
    oldest = sort_mode == "oldest" and not count_only
    include_spam_trash = _include_spam_trash(gmail_query)
    params: dict[str, object] = {"maxResults": limit, "q": gmail_query}
    if include_spam_trash:
        params["includeSpamTrash"] = True
    oldest_offset = 0
    if oldest:
        # Gmail messages.list only returns newest-first and has no ordering option, so the
        # oldest-first cursor is an offset from the oldest end of the full ID list.
        if page_token:
            cursor = decode_cursor(page_token)
            if cursor.get("kind") != "gmail_oldest_v1" or not isinstance(cursor.get("offset"), int) or cursor["offset"] < 0:
                raise ValueError("Invalid Gmail page_token for oldest-first search")
            oldest_offset = cursor["offset"]
    elif page_token:
        params["pageToken"] = _validate_provider_token(page_token)
    headers = await _gmail_auth_headers(refresh_token, access_token, expires_at, user_id)
    extra: dict[str, object] = {}
    async with pooled_request_client(GMAIL_CLIENT, timeout=20.0) as client:
        if count_only or oldest:
            ids, complete, estimate = await _list_message_ids(client, headers, gmail_query, include_spam_trash)
        if count_only:
            # Exact when every ID page was read; otherwise Gmail's approximate figure, flagged as such.
            count = len(ids) if complete else (estimate if isinstance(estimate, int) else len(ids))
            if not complete:
                extra["completeness_note"] = (
                    f"More than {_OLDEST_MAX_PAGES * 500} messages match; the count is Gmail's estimate."
                )
            return page_result([], total_known=count if complete else None, next_page_token=None, truncated=False,
                               query=gmail_query, count=count, count_is_estimate=not complete,
                               total_is_estimate=not complete,
                               limits_applied={"limit": limit, "count_only": True, "sort": sort_mode}, **extra)
        if oldest:
            ordered = list(reversed(ids))  # oldest first
            window = ordered[oldest_offset:oldest_offset + limit]
            consumed = oldest_offset + len(window)
            next_token = encode_cursor({"kind": "gmail_oldest_v1", "offset": consumed}) if consumed < len(ordered) else None
            message_ids = window
            total_known = len(ids) if complete else None
            total_estimate = None if complete else estimate
            extra["completeness_note"] = (
                "Results are ordered oldest first." if complete else
                f"Oldest-first ordering only scanned the newest {_OLDEST_MAX_PAGES * 500} matching messages; "
                "older matches may exist beyond that window."
            )
            if not complete:
                extra["order_incomplete"] = True
        else:
            response = await _gmail_get(client, f"{_GMAIL_BASE}/users/me/messages", headers=headers, params=params)
            response.raise_for_status()
            payload = response.json()
            messages = payload.get("messages", [])
            message_ids = [str(item.get("id")) for item in messages[:limit] if item.get("id")]
            next_token = payload.get("nextPageToken") or None
            estimate = payload.get("resultSizeEstimate")
            # Only claim an exact query total when this first request exhausted the search.
            exhausted = not page_token and not next_token
            total_known = len(messages) if exhausted else None
            total_estimate = None if exhausted or not isinstance(estimate, int) else estimate
        fetch_result = await _fetch_message_items(client, message_ids, headers, include_body=include_body)
        items = fetch_result["items"]
        skipped = fetch_result.get("skipped_missing_ids", [])
        # FIX B: top up newest-first results when messages disappeared between list and fetch.
        if not oldest and skipped and next_token:
            _topup_page_cap = 3
            _topup_pages = 0
            _topup_token: str | None = next_token
            while skipped and len(items) < limit and _topup_token and _topup_pages < _topup_page_cap:
                _topup_pages += 1
                _need = limit - len(items)
                _tp: dict[str, object] = {"maxResults": _need, "q": gmail_query, "pageToken": _topup_token}
                if include_spam_trash:
                    _tp["includeSpamTrash"] = True
                _tr = await _gmail_get(client, f"{_GMAIL_BASE}/users/me/messages", headers=headers, params=_tp)
                if _tr.status_code != 200:
                    break
                _tpayload = _tr.json()
                _tids = [str(m.get("id")) for m in _tpayload.get("messages", [])[:_need] if m.get("id")]
                if not _tids:
                    _topup_token = None
                    break
                _tfetch = await _fetch_message_items(client, _tids, headers, include_body=include_body)
                items.extend(_tfetch["items"])
                skipped.extend(_tfetch.get("skipped_missing_ids", []))
                _topup_token = _tpayload.get("nextPageToken") or None
            # next_token points after the last item actually consumed.
            next_token = _topup_token
            if not oldest:
                exhausted = not page_token and not next_token
                total_known = len(items) if exhausted else None
        if skipped:
            extra["skipped_missing_ids"] = skipped
    if total_estimate is not None:
        extra["total_estimate"] = total_estimate
    extra["total_is_estimate"] = total_estimate is not None
    return page_result(items, total_known=total_known, next_page_token=next_token,
                       truncated=bool(next_token) or bool(extra.get("order_incomplete")),
                       query=gmail_query, count=None, count_is_estimate=False,
                       limits_applied={"limit": limit, "count_only": False, "sort": sort_mode},
                       **extra)


async def search_conversations_page(
    query: str = "", max_results: int = 20, page_token: str = "", *,
    min_messages: int = 3, unread: bool = False, label: str = "",
    after: str = "", before: str = "", from_filter: str = "", to_filter: str = "",
    subject_filter: str = "", has_attachment: bool | None = None, refresh_token: str = "",
    access_token: str | None = None, expires_at: datetime | None = None, user_id: str = "",
) -> dict:
    """Search Gmail threads and keep only conversations with the requested message count.

    This deliberately uses the Gmail threads collection (one entry per conversation),
    not the messages collection. `has:reply` is not a Gmail search operator; callers
    should send the applicable normal Gmail filter plus a minimum message count.
    Continuation cursors preserve matching thread IDs left over from a provider page,
    so filtering can never silently skip valid conversations at page boundaries.
    """
    limit = clamp_limit(max_results, default=20, maximum=50)
    try:
        threshold = int(min_messages)
    except (TypeError, ValueError) as exc:
        raise ValueError("min_messages must be an integer") from exc
    if not 2 <= threshold <= 100:
        raise ValueError("min_messages must be between 2 and 100")

    base_query = str(query or "").strip() or "in:anywhere"
    # Reject the invalid pseudo-operator at this lower layer as well: otherwise an
    # accidental model-generated `has:reply` silently returns an empty Gmail result.
    if re.search(r"(?:^|\s)-?has:reply(?:\s|$)", base_query, re.I):
        raise ValueError("has:reply is not a supported Gmail search operator; use thread message-count filtering")
    gmail_query = build_gmail_query_filters(
        base_query, unread=unread, label=label, after=after, before=before,
        from_filter=from_filter, to_filter=to_filter, subject_filter=subject_filter,
        has_attachment=has_attachment,
    )

    provider_page_token = ""
    pending_thread_ids: list[str] = []
    if page_token:
        cursor = decode_cursor(page_token)
        if (cursor.get("kind") != "gmail_conversations_v1"
                or cursor.get("query") != gmail_query
                or cursor.get("min_messages") != threshold):
            raise ValueError("Invalid Gmail conversation page_token for this query")
        provider_page_token = str(cursor.get("gmail_page_token") or "")
        raw_pending = cursor.get("pending_thread_ids", [])
        if not isinstance(raw_pending, list) or any(not isinstance(item, str) or not item for item in raw_pending):
            raise ValueError("Invalid Gmail conversation page_token pending IDs")
        pending_thread_ids = raw_pending

    headers = await _gmail_auth_headers(refresh_token, access_token, expires_at, user_id)
    results: list[dict] = []
    candidate_estimate: int | None = None
    # A bounded number of provider pages prevents a sparse filter from scanning an
    # unbounded mailbox in one request. Any remaining work is represented by a cursor.
    max_provider_pages = 5
    scanned_pages = 0
    first_provider_page = not page_token

    async with pooled_request_client(GMAIL_CLIENT, timeout=20.0) as client:
        while len(results) < limit:
            thread_ids: list[str] = []
            if pending_thread_ids:
                # Process at most a provider page at a time; pending IDs are already
                # known to be matching conversations that overflowed the prior page.
                take = pending_thread_ids[:50]
                pending_thread_ids = pending_thread_ids[50:]
                thread_ids = take
            elif first_provider_page or provider_page_token:
                if scanned_pages >= max_provider_pages:
                    break
                params: dict[str, object] = {"maxResults": 50, "q": gmail_query}
                if provider_page_token:
                    params["pageToken"] = provider_page_token
                if _include_spam_trash(gmail_query):
                    params["includeSpamTrash"] = True
                response = await _gmail_get(
                    client, f"{_GMAIL_BASE}/users/me/threads", headers=headers, params=params,
                )
                response.raise_for_status()
                payload = response.json()
                estimate = payload.get("resultSizeEstimate")
                if isinstance(estimate, int):
                    candidate_estimate = estimate
                thread_ids = [str(item.get("id") or "") for item in payload.get("threads", []) if item.get("id")]
                provider_page_token = str(payload.get("nextPageToken") or "")
                first_provider_page = False
                scanned_pages += 1
                if not thread_ids and not provider_page_token:
                    break
            else:
                break

            semaphore = asyncio.Semaphore(_GMAIL_DETAIL_CONCURRENCY)

            async def read_thread_metadata(thread_id: str) -> dict:
                async with semaphore:
                    detail = await _gmail_get(
                        client, f"{_GMAIL_BASE}/users/me/threads/{thread_id}",
                        headers=headers,
                        params={"format": "metadata", "metadataHeaders": ["From", "Subject", "Date"]},
                    )
                    detail.raise_for_status()
                    data = detail.json()
                    actual_thread_id = str(data.get("id") or thread_id)
                    if actual_thread_id != thread_id:
                        raise RuntimeError("Gmail returned a mismatched thread ID")
                    messages = data.get("messages") or []
                    latest = messages[-1] if messages else {}
                    metadata = _message_headers(latest.get("payload") or {})
                    return {
                        "id": str(latest.get("id") or ""),
                        "threadId": actual_thread_id,
                        "message_ids": [str(message.get("id") or "") for message in messages if message.get("id")],
                        "message_count": len(messages),
                        "from": metadata.get("from", ""),
                        "subject": metadata.get("subject", "(no subject)"),
                        "date": metadata.get("date", ""),
                        "snippet": "", "body": "",
                    }

            summaries = await asyncio.gather(*(read_thread_metadata(thread_id) for thread_id in thread_ids))
            eligible = [item for item in summaries if item["message_count"] >= threshold]
            available = limit - len(results)
            results.extend(eligible[:available])
            if len(eligible) > available:
                # Keep the overflow IDs in front of the provider's next page token.
                pending_thread_ids = [item["threadId"] for item in eligible[available:]] + pending_thread_ids
                break
            if len(results) >= limit:
                break
            if pending_thread_ids:
                continue
            if not provider_page_token:
                break
            if scanned_pages >= max_provider_pages:
                break

    has_more = bool(pending_thread_ids or provider_page_token)
    next_token = None
    if has_more:
        next_token = encode_cursor({
            "kind": "gmail_conversations_v1",
            "query": gmail_query,
            "min_messages": threshold,
            "pending_thread_ids": pending_thread_ids,
            "gmail_page_token": provider_page_token,
        })
    return page_result(
        results, total_known=None, next_page_token=next_token, truncated=has_more,
        query=gmail_query, min_messages=threshold, candidate_total_estimate=candidate_estimate,
        total_is_estimate=False,
        completeness_note=(
            "More matching conversations may remain; continue with next_page_token."
            if has_more else "All provider threads matching this Gmail query were examined."
        ),
        limits_applied={"limit": limit, "min_messages": threshold, "max_provider_pages": max_provider_pages},
    )


async def list_labels_page(
    *, refresh_token: str = "", access_token: str | None = None, expires_at: datetime | None = None,
    user_id: str = "", limit: int = 100, page_token: str = "",
) -> dict:
    """Expose stable offset pagination over Gmail's unpaginated labels.list result."""
    limit = clamp_limit(limit, default=100, maximum=100)
    offset = 0
    if page_token:
        cursor = decode_cursor(page_token)
        if cursor.get("kind") != "gmail_labels_v1" or not isinstance(cursor.get("offset"), int) or cursor["offset"] < 0:
            raise ValueError("Invalid Gmail labels page_token")
        offset = cursor["offset"]
    labels = await list_labels(refresh_token, access_token, expires_at, user_id)
    # Gmail labels.list has no native cursor. Since the complete label set is small,
    # apply a validated opaque cursor locally and explicitly mark its source.
    page_items = labels[offset:offset + limit]
    next_offset = offset + len(page_items)
    next_token = encode_cursor({"kind": "gmail_labels_v1", "offset": next_offset}) if next_offset < len(labels) else None
    if offset > len(labels):
        raise ValueError("Gmail labels page_token is beyond the end of the result set")
    return page_result(page_items, total_known=len(labels), next_page_token=next_token,
                       truncated=bool(next_token),
                       limits_applied={"limit": limit, "pagination": "local_cursor_over_unpaginated_provider_result"},
                       completeness_note="Gmail labels are fetched as a full provider collection and paged locally.")
