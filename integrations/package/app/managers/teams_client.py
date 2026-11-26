"""Microsoft Graph client with safe pagination and bounded Teams message search."""
from __future__ import annotations

import html
import logging
import re
from datetime import datetime
from typing import Any
from urllib.parse import quote

import httpx
from sharedlib.http_client import TEAMS_CLIENT
from package.app.models.pagination import graph_page, require_graph_next_link
from package.app.models.provider_capabilities import CapabilityNotAvailable, clamp_limit, page_result
from package.app.settings import settings

logger = logging.getLogger(__name__)
_GRAPH_API = "https://graph.microsoft.com/v1.0"
_TEAMS_TIMEOUT = httpx.Timeout(connect=5.0, read=15.0, write=10.0, pool=5.0)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
# Microsoft Graph limits $top to 50 for channel messages (documented limit).
_MSG_TOP_MAX = 50


async def _get_headers(access_token: str) -> dict:
    return {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"}


def _strip_html(raw: str) -> str:
    """Strip HTML tags and decode entities to plain text."""
    if not raw:
        return ""
    text = _HTML_TAG_RE.sub(" ", raw)
    text = html.unescape(text)
    # Collapse whitespace
    return " ".join(text.split())


def _sender_name(message: dict) -> str:
    """Return the best available sender display name.

    Priority: user.displayName → application.displayName → 'unknown sender'.
    """
    from_block = message.get("from") or {}
    user = from_block.get("user") or {}
    if user.get("displayName"):
        return user["displayName"]
    app = from_block.get("application") or {}
    if app.get("displayName"):
        return app["displayName"]
    return "unknown sender"


def _message_view(message: dict) -> dict:
    """Return a clean, text-only view of a Graph channel message."""
    body_raw = str((message.get("body") or {}).get("content") or "")
    return {
        "id": message.get("id", ""),
        "createdDateTime": message.get("createdDateTime", ""),
        "sender": _sender_name(message),
        "text": _strip_html(body_raw),
    }


async def _request(method: str, path: str, access_token: str, **kwargs) -> dict | list:
    client = await TEAMS_CLIENT.get_client()
    headers = await _get_headers(access_token)
    url = require_graph_next_link(path) if path.startswith("https://") else f"{_GRAPH_API}{path}"
    response = await client.request(method, url, headers=headers, timeout=_TEAMS_TIMEOUT, **kwargs)
    response.raise_for_status()
    if response.status_code == 204:
        return {}
    return response.json()


async def _get_page(path: str, access_token: str, limit: int, page_token: str = "", params: dict | None = None) -> dict[str, Any]:
    limit = clamp_limit(limit, default=20, maximum=100)
    if page_token:
        # Microsoft Graph pagination is an opaque URL; validate the host before using it.
        payload = await _request("GET", require_graph_next_link(page_token), access_token)
    else:
        query = dict(params or {})
        query.setdefault("$top", limit)
        payload = await _request("GET", path, access_token, params=query)
    if not isinstance(payload, dict):
        raise RuntimeError("Unexpected Microsoft Graph response shape")
    return graph_page(payload)


async def list_teams_page(access_token: str, limit: int = 20, page_token: str = "") -> dict[str, Any]:
    return await _get_page("/me/joinedTeams", access_token, limit, page_token)


async def list_teams(access_token: str) -> list[dict]:
    return (await list_teams_page(access_token, 100))["items"]


async def list_channels_page(team_id: str, access_token: str, limit: int = 20, page_token: str = "") -> dict[str, Any]:
    if not team_id or len(team_id) > 256:
        raise ValueError("A valid team_id is required")
    return await _get_page(f"/teams/{quote(team_id, safe='')}/channels", access_token, limit, page_token)


async def list_channels(team_id: str, access_token: str) -> list[dict]:
    return (await list_channels_page(team_id, access_token, 100))["items"]


async def send_message(team_id: str, channel_id: str, content: str, access_token: str) -> dict:
    return await _request(
        "POST", f"/teams/{quote(team_id, safe='')}/channels/{quote(channel_id, safe='')}/messages",
        access_token, json={"body": {"content": content}},
    )


def _channel_message_path(team_id: str, channel_id: str, message_id: str, reply_id: str = "") -> str:
    path = (
        f"/teams/{quote(team_id, safe='')}/channels/{quote(channel_id, safe='')}"
        f"/messages/{quote(message_id, safe='')}"
    )
    return f"{path}/replies/{quote(reply_id, safe='')}" if reply_id else path


async def update_channel_message(
    team_id: str, channel_id: str, message_id: str, content: str, access_token: str, reply_id: str = "",
) -> dict:
    """Edit a channel message (Graph chatMessage update; delegated users can edit their own messages)."""
    await _request(
        "PATCH", _channel_message_path(team_id, channel_id, message_id, reply_id), access_token,
        json={"body": {"contentType": "text", "content": content}},
    )
    return {"message_id": reply_id or message_id, "updated": True}


async def delete_channel_message(
    team_id: str, channel_id: str, message_id: str, access_token: str, reply_id: str = "",
) -> dict:
    """Soft-delete a channel message (Graph chatMessage softDelete)."""
    await _request("POST", _channel_message_path(team_id, channel_id, message_id, reply_id) + "/softDelete", access_token)
    return {"message_id": reply_id or message_id, "deleted": True}


async def get_channel_messages_page(
    team_id: str, channel_id: str, access_token: str, top: int = 50, page_token: str = "",
) -> dict[str, Any]:
    # Microsoft Graph enforces a hard $top limit of 50 for channel messages.
    top = min(clamp_limit(top, default=50, maximum=_MSG_TOP_MAX), _MSG_TOP_MAX)
    path = f"/teams/{quote(team_id, safe='')}/channels/{quote(channel_id, safe='')}/messages"
    result = await _get_page(path, access_token, top, page_token,
                             params={"$top": top, "$orderby": "lastModifiedDateTime desc"})
    result["items"] = [_message_view(m) for m in result.get("items", [])]
    return result


async def get_channel_messages(team_id: str, channel_id: str, access_token: str, top: int = 50) -> list[dict]:
    return (await get_channel_messages_page(team_id, channel_id, access_token, top))["items"]


async def get_message_replies_page(
    team_id: str, channel_id: str, message_id: str, access_token: str,
    limit: int = 50, page_token: str = "",
) -> dict[str, Any]:
    """Read replies to a Teams channel message using Graph pagination."""
    for name, value in (("team_id", team_id), ("channel_id", channel_id), ("message_id", message_id)):
        if not value or len(str(value)) > 256 or any(ord(ch) < 32 for ch in str(value)):
            raise ValueError(f"A valid {name} is required")
    limit = min(clamp_limit(limit, default=50, maximum=_MSG_TOP_MAX), _MSG_TOP_MAX)
    path = (
        f"/teams/{quote(team_id, safe='')}/channels/{quote(channel_id, safe='')}"
        f"/messages/{quote(message_id, safe='')}/replies"
    )
    result = await _get_page(path, access_token, limit, page_token, params={"$top": limit})
    result["items"] = [_message_view(item) for item in result.get("items", [])]
    result["untrusted_content"] = True
    result["limits_applied"] = {"limit": limit}
    return result


async def list_chats_page(
    access_token: str, limit: int = 20, page_token: str = "",
) -> dict[str, Any]:
    """List the signed-in user's 1:1 and group chats (not channel threads)."""
    # Microsoft Graph documents a maximum $top=50 for GET /me/chats.
    limit = clamp_limit(limit, default=20, maximum=50)
    result = await _get_page("/me/chats", access_token, limit, page_token)
    result["limits_applied"] = {"limit": limit}
    result["items"] = [
        {
            "id": str(chat.get("id") or ""),
            "topic": str(chat.get("topic") or ""),
            "chat_type": str(chat.get("chatType") or ""),
            "createdDateTime": str(chat.get("createdDateTime") or ""),
            "lastUpdatedDateTime": str(chat.get("lastUpdatedDateTime") or ""),
            "webUrl": str(chat.get("webUrl") or ""),
        }
        for chat in result.get("items", []) if isinstance(chat, dict)
    ]
    result["untrusted_content"] = True
    return result


async def get_chat_messages_page(
    chat_id: str, access_token: str, limit: int = 50, page_token: str = "",
) -> dict[str, Any]:
    """Read messages from a 1:1 or group chat using Graph pagination."""
    if not chat_id or len(chat_id) > 512 or any(ord(ch) < 32 for ch in chat_id):
        raise ValueError("A valid chat_id is required")
    limit = min(clamp_limit(limit, default=50, maximum=_MSG_TOP_MAX), _MSG_TOP_MAX)
    path = f"/me/chats/{quote(chat_id, safe='')}/messages"
    result = await _get_page(path, access_token, limit, page_token, params={"$top": limit})
    result["items"] = [_message_view(item) for item in result.get("items", [])]
    result["untrusted_content"] = True
    result["limits_applied"] = {"limit": limit}
    return result


async def resolve_team_and_channel(
    team_name: str, channel_name: str, access_token: str,
) -> dict:
    """Resolve team/channel names to IDs.

    Returns one of:
      {"team_id": ..., "channel_id": ...}                              - exact/single match
      {"ambiguous_teams": [{id, displayName}, ...]}                    - multiple team matches
      {"ambiguous_channels": [{id, displayName}, ...], "team_id": ...} - multiple channel matches
      {"not_found": "team"}  or  {"not_found": "channel"}
    """
    team_name_lower = team_name.strip().casefold()
    teams = await list_teams(access_token)
    exact_teams = [t for t in teams if str(t.get("displayName", "")).casefold() == team_name_lower]
    if exact_teams:
        matched_teams = exact_teams
    else:
        matched_teams = [t for t in teams if team_name_lower in str(t.get("displayName", "")).casefold()]
    if not matched_teams:
        return {"not_found": "team"}
    if len(matched_teams) > 1:
        return {"ambiguous_teams": [
            {"id": t["id"], "displayName": t.get("displayName", "")} for t in matched_teams
        ]}
    team_id = matched_teams[0]["id"]

    channel_name_lower = channel_name.strip().casefold()
    channels = await list_channels(team_id, access_token)
    exact_channels = [
        c for c in channels
        if str(c.get("displayName", c.get("name", ""))).casefold() == channel_name_lower
    ]
    if exact_channels:
        matched_channels = exact_channels
    else:
        matched_channels = [
            c for c in channels
            if channel_name_lower in str(c.get("displayName", c.get("name", ""))).casefold()
        ]
    if not matched_channels:
        return {"not_found": "channel"}
    if len(matched_channels) > 1:
        return {
            "ambiguous_channels": [
                {"id": c["id"], "displayName": c.get("displayName", c.get("name", ""))}
                for c in matched_channels
            ],
            "team_id": team_id,
        }
    return {"team_id": team_id, "channel_id": matched_channels[0]["id"]}


async def get_user_info(access_token: str, user_id: str = "") -> dict:
    if user_id:
        if len(user_id) > 256 or any(ord(ch) < 32 for ch in user_id):
            raise ValueError("Invalid Microsoft 365 user ID")
        path = f"/users/{quote(user_id, safe='')}"
    else:
        path = "/me"
    try:
        return await _request("GET", path, access_token)
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code if exc.response is not None else 0
        if status in {401, 403}:
            raise CapabilityNotAvailable(
                "teams.get_user_info",
                f"Microsoft Graph returned HTTP {status}; the account may be disconnected or missing User.Read/User.ReadBasic.All permission.",
            ) from exc
        raise


async def list_team_members_page(
    team_id: str, access_token: str, limit: int = 20, page_token: str = "",
) -> dict[str, Any]:
    return await _get_page(f"/teams/{quote(team_id, safe='')}/members", access_token, limit, page_token)


async def list_team_members(team_id: str, access_token: str) -> list[dict]:
    return (await list_team_members_page(team_id, access_token, 100))["items"]


def _parse_date_bound(value: str, name: str) -> datetime | None:
    if not value:
        return None
    candidate = value.strip()
    try:
        parsed = datetime.fromisoformat(candidate.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{name} must be an ISO date or datetime") from exc
    if parsed.tzinfo is None:
        from datetime import timezone
        parsed = parsed.replace(tzinfo=timezone.utc)
    # A date-only upper bound includes that calendar day; lower bounds begin at midnight.
    if len(candidate) == 10 and name == "before":
        from datetime import time
        parsed = parsed.replace(hour=23, minute=59, second=59, microsecond=999999)
    return parsed


def _created_time(message: dict) -> datetime | None:
    value = message.get("createdDateTime") or message.get("lastModifiedDateTime")
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


async def search_messages_page(
    query: str, access_token: str, *, team_id: str = "", after: str = "", before: str = "",
    limit: int = 20, page_token: str = "", max_teams: int | None = None,
    max_channels_per_team: int | None = None, messages_per_channel: int | None = None,
    count_only: bool = False,
) -> dict[str, Any]:
    """Bounded cross-team search. Graph's regular channel-message list is scanned explicitly.

    This does not claim workspace-wide completeness when the scan budget is reached.
    """
    query = (query or "").strip()
    if not query:
        raise ValueError("Teams message search query is required")
    limit = clamp_limit(limit, default=20, maximum=100)
    max_teams = clamp_limit(
        max_teams if max_teams is not None else settings.TEAMS_SEARCH_MAX_TEAMS,
        default=10,
        maximum=20,
    )
    max_channels_per_team = clamp_limit(
        max_channels_per_team if max_channels_per_team is not None else settings.TEAMS_SEARCH_MAX_CHANNELS_PER_TEAM,
        default=10,
        maximum=50,
    )
    messages_per_channel = clamp_limit(
        messages_per_channel if messages_per_channel is not None else settings.TEAMS_SEARCH_MESSAGES_PER_CHANNEL,
        default=50,
        maximum=100,
    )
    after_dt, before_dt = _parse_date_bound(after, "after"), _parse_date_bound(before, "before")
    if after_dt and before_dt and after_dt > before_dt:
        raise ValueError("after must not be later than before")
    try:
        offset = int(page_token or "0")
    except ValueError as exc:
        raise ValueError("Teams search page_token must be a non-negative offset") from exc
    if offset < 0 or offset > 100000:
        raise ValueError("Teams search page_token is outside the supported range")

    try:
        if team_id:
            teams = [{"id": team_id}]
            team_scan_truncated = False
            max_teams_applied = 1
        else:
            team_page = await list_teams_page(access_token, min(max_teams, 20))
            teams = team_page["items"]
            team_scan_truncated = bool(team_page.get("truncated"))
            max_teams_applied = max_teams
        found: list[dict] = []
        teams_scanned = 0
        scanned_channels = 0
        scanned_messages = 0
        message_budget_hit = False
        terms = [part.casefold() for part in query.split() if part]
        for team in teams[:max_teams]:
            current_team_id = str(team.get("id") or "")
            if not current_team_id:
                continue
            teams_scanned += 1
            channel_page = await list_channels_page(current_team_id, access_token, min(max_channels_per_team, 50))
            channels = channel_page["items"]
            if channel_page.get("truncated"):
                team_scan_truncated = True
            for channel in channels[:max_channels_per_team]:
                channel_id = str(channel.get("id") or "")
                if not channel_id:
                    continue
                scanned_channels += 1
                msg_page = await get_channel_messages_page(
                    current_team_id, channel_id, access_token, min(messages_per_channel, 100)
                )
                scanned_messages += len(msg_page["items"])
                if msg_page.get("truncated"):
                    message_budget_hit = True
                for message in msg_page["items"]:
                    # msg_page["items"] are already normalized by _message_view:
                    # {id, createdDateTime, sender, text} — body/from are absent.
                    body_text = message.get("text") or ""
                    if not all(term in body_text.casefold() for term in terms):
                        continue
                    created = _created_time(message)
                    if after_dt and (created is None or created < after_dt):
                        continue
                    if before_dt and (created is None or created > before_dt):
                        continue
                    found.append({
                        "team_id": current_team_id, "team_name": team.get("displayName", ""),
                        "channel_id": channel_id, "channel_name": channel.get("displayName", channel.get("name", "")),
                        "message_id": message.get("id", ""), "createdDateTime": message.get("createdDateTime", ""),
                        "sender": message.get("sender", ""),
                        "text": body_text,
                    })
        found.sort(key=lambda item: str(item.get("createdDateTime", "")), reverse=True)
        items = [] if count_only else found[offset:offset + limit]
        next_offset = offset + (0 if count_only else len(items))
        has_known_more = next_offset < len(found)
        count_complete = not (team_scan_truncated or message_budget_hit)
        truncated = (not count_complete) if count_only else (has_known_more or not count_complete)
        next_token = str(next_offset) if has_known_more and not count_only else None
        match_count = len(found)
        completeness_note = (
            (f"At least {match_count} matching message(s) were found. " if count_only else "")
            + f"Bounded Teams scan checked {teams_scanned} team(s), {scanned_channels} channel(s), and "
            f"{scanned_messages} recent message(s), with limits of {max_teams_applied} team(s), "
            f"{max_channels_per_team} channel(s) per team, and {messages_per_channel} message(s) per channel. "
            "Additional teams, channels, or older messages may contain further matches."
            if team_scan_truncated or message_budget_hit else
            f"Checked all messages returned from {teams_scanned} accessible team(s) and "
            f"{scanned_channels} channel(s), up to {messages_per_channel} recent message(s) per channel "
            "within the configured scan scope; results do not include inaccessible or unscanned content."
        )
        return page_result(
            items, total_known=(match_count if count_only and count_complete else
                                (None if (team_scan_truncated or message_budget_hit) else len(found))),
            next_page_token=next_token, truncated=truncated,
            count=match_count if count_only else None,
            count_complete=count_complete if count_only else None,
            count_only=count_only,
            search_method="bounded_channel_history_scan",
            limits_applied={
                "max_teams": max_teams_applied,
                "teams_scanned": teams_scanned,
                "max_channels_per_team": max_channels_per_team,
                "channels_scanned": scanned_channels,
                "messages_per_channel": messages_per_channel,
                "messages_scanned": scanned_messages,
                "results_per_page": limit,
            },
            completeness_note=completeness_note,
        )
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code if exc.response is not None else 0
        if status in {400, 401, 403, 404}:
            raise CapabilityNotAvailable(
                "teams.search_messages",
                f"Microsoft Graph rejected message-history access (HTTP {status}); required delegated/admin-consented scopes or team access may be missing.",
            ) from exc
        raise


async def search_messages(team_id: str, query: str, access_token: str) -> list[dict]:
    """Legacy tool shape; returns only the first bounded page's items."""
    return (await search_messages_page(query, access_token, team_id=team_id))["items"]
