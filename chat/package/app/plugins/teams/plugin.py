"""
Microsoft Teams Plugin — exposes Teams tools to the LLM.
Uses standard BasePlugin interface with ToolDefinition.
"""
from __future__ import annotations
import logging
from typing import Any

from package.app.plugins.base import BasePlugin, ToolDefinition, ToolCategory
from package.app.plugins.sanitizer import sanitize_tool_result
from package.app.plugins.tool_result import ToolResult
from sharedlib.http_client import scoped_request_client

logger = logging.getLogger(__name__)

_403_MSG = (
    "Microsoft Graph denied access to channel messages. "
    "An admin must grant the ChannelMessage.Read.All application permission "
    "(or the delegated ChannelMessage.Read.All scope) in Azure AD."
)


class TeamsPlugin(BasePlugin):
    name = "teams"

    @property
    def display_name(self) -> str:
        return "Microsoft Teams"

    @property
    def description(self) -> str:
        return "Send messages, list teams and channels, search conversations, and manage Microsoft Teams"

    @property
    def env_vars(self) -> list[str]:
        return ["TEAMS_CLIENT_ID", "TEAMS_CLIENT_SECRET"]

    REQUIRED_SCOPES = frozenset([
        "Team.ReadBasic.All",
        "Channel.ReadBasic.All",
        "ChannelMessage.Send",
    ])

    async def health_check(self) -> bool:
        if not self.is_configured():
            return False
        try:
            async with scoped_request_client(timeout=5.0) as client:
                r = await client.get("https://login.microsoftonline.com/common/v2.0/.well-known/openid-configuration")
                return r.status_code == 200
        except Exception as e:
            logger.debug("Teams health check failed: %s", e)
            return False

    def get_tools(self) -> list[ToolDefinition]:
        return [
            ToolDefinition(
                name="list_teams",
                description="List all Microsoft Teams the user has access to",
                category=ToolCategory.READ,
                params={
                    "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
                    "page_token": {"type": "string", "description": "Opaque continuation token from the previous page", "x-pagination-token": True},
                },
                rate_limit=30,

                produces=['teams_team'],),
            ToolDefinition(
                name="list_channels",
                description="List channels in a Microsoft Team",
                category=ToolCategory.READ,
                params={
                    "team_id": {"type": "string", "description": "The ID of the team"},
                    "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
                    "page_token": {"type": "string", "description": "Opaque continuation token from the previous page", "x-pagination-token": True},
                },
                required_params=["team_id"],
                rate_limit=30,

                entity_params={'team_id': 'teams_team'},
                entity_id_fields={'team_id': ['id', 'team_id']},
                produces=['teams_channel'],),
            ToolDefinition(
                name="send_message",
                description="Send a message to a Teams channel",
                category=ToolCategory.WRITE,
                params={
                    "team_id": {"type": "string", "description": "The ID of the team"},
                    "channel_id": {"type": "string", "description": "The ID of the channel"},
                    "content": {"type": "string", "description": "The message content to send"},
                },
                required_params=["team_id", "channel_id", "content"],
                requires_confirmation=True,
                rate_limit=10,

                entity_params={'team_id': 'teams_team', 'channel_id': 'teams_channel'},
                entity_id_fields={'team_id': ['id', 'team_id'], 'channel_id': ['id', 'channel_id']},
                produces=['teams_message'],
                operation_kind="create",
                operation_resource="teams_message"),
            ToolDefinition(
                name="update_message",
                description="Edit one of your own messages in a Teams channel (or one of its replies).",
                category=ToolCategory.WRITE,
                params={
                    "team_id": {"type": "string", "description": "The ID of the team"},
                    "channel_id": {"type": "string", "description": "The ID of the channel"},
                    "message_id": {"type": "string", "description": "The ID of the message from a messages result"},
                    "reply_id": {"type": "string", "description": "Reply ID when editing a reply to message_id"},
                    "content": {"type": "string", "description": "The complete new message text"},
                },
                required_params=["team_id", "channel_id", "message_id", "content"],
                requires_confirmation=True,
                rate_limit=10,

                entity_params={'team_id': 'teams_team', 'channel_id': 'teams_channel', 'message_id': 'teams_message', 'reply_id': 'teams_message'},
                entity_id_fields={'team_id': ['id', 'team_id'], 'channel_id': ['id', 'channel_id'], 'message_id': ['id', 'message_id'], 'reply_id': ['id', 'reply_id']},
                produces=['teams_message'],
                operation_kind="update",
                operation_resource="teams_message"),
            ToolDefinition(
                name="delete_message",
                description="Delete one of your own messages in a Teams channel (or one of its replies).",
                category=ToolCategory.DESTRUCTIVE,
                params={
                    "team_id": {"type": "string", "description": "The ID of the team"},
                    "channel_id": {"type": "string", "description": "The ID of the channel"},
                    "message_id": {"type": "string", "description": "The ID of the message from a messages result"},
                    "reply_id": {"type": "string", "description": "Reply ID when deleting a reply to message_id"},
                },
                required_params=["team_id", "channel_id", "message_id"],
                requires_confirmation=True,
                rate_limit=10,

                entity_params={'team_id': 'teams_team', 'channel_id': 'teams_channel', 'message_id': 'teams_message', 'reply_id': 'teams_message'},
                entity_id_fields={'team_id': ['id', 'team_id'], 'channel_id': ['id', 'channel_id'], 'message_id': ['id', 'message_id'], 'reply_id': ['id', 'reply_id']},
                operation_kind="delete",
                operation_resource="teams_message"),
            ToolDefinition(
                name="get_messages",
                description=(
                    "Get recent messages from a Teams channel. "
                    "Provide team_id+channel_id (IDs), or team_name+channel_name (resolved by name). "
                    "Microsoft Graph limits messages to 50 per page."
                ),
                category=ToolCategory.READ,
                params={
                    "team_id":      {"type": "string", "description": "The ID of the team (use instead of team_name if known)"},
                    "channel_id":   {"type": "string", "description": "The ID of the channel (use instead of channel_name if known)"},
                    "team_name":    {"type": "string", "description": "Team display name to resolve (used when team_id is unknown)"},
                    "channel_name": {"type": "string", "description": "Channel display name to resolve (used when channel_id is unknown)"},
                    "limit": {
                        "type": "integer",
                        "description": "Number of messages to retrieve (max 50 per Microsoft Graph limit)",
                        "default": 50, "minimum": 1, "maximum": 50,
                    },
                    "page_token": {"type": "string", "description": "Opaque continuation token from the previous page", "x-pagination-token": True},
                },
                rate_limit=30,

                entity_params={'team_id': 'teams_team', 'channel_id': 'teams_channel'},
                entity_id_fields={'team_id': ['id', 'team_id'], 'channel_id': ['id', 'channel_id']},
                produces=['teams_message'],),
            ToolDefinition(
                name="get_message_replies",
                description="Read paginated replies to a Teams channel message. Requires the existing ChannelMessage.Read.All Microsoft Graph scope.",
                category=ToolCategory.READ,
                params={
                    "team_id": {"type": "string", "description": "Microsoft Team ID"},
                    "channel_id": {"type": "string", "description": "Channel ID"},
                    "message_id": {"type": "string", "description": "Parent channel message ID"},
                    "limit": {"type": "integer", "default": 50, "minimum": 1, "maximum": 50},
                    "page_token": {"type": "string", "description": "Opaque continuation token from the previous page", "x-pagination-token": True},
                },
                required_params=["team_id", "channel_id", "message_id"],
                requires_confirmation=False,
                rate_limit=30,

                entity_params={'team_id': 'teams_team', 'channel_id': 'teams_channel', 'message_id': 'teams_message'},
                entity_id_fields={'team_id': ['id', 'team_id'], 'channel_id': ['id', 'channel_id'], 'message_id': ['id', 'message_id']},
                produces=['teams_message'],),
            ToolDefinition(
                name="list_chats",
                description="List the signed-in user's 1:1 and group chats (not team channels). Requires the already configured Chat.ReadWrite Microsoft Graph scope; the tool performs read-only requests. Microsoft Graph caps each page at 50 chats.",
                category=ToolCategory.READ,
                params={
                    "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 50},
                    "page_token": {"type": "string", "description": "Opaque continuation token from the previous page", "x-pagination-token": True},
                },
                requires_confirmation=False,
                rate_limit=30,

                produces=['teams_chat'],),
            ToolDefinition(
                name="get_chat_messages",
                description="Read messages in a 1:1 or group Teams chat by chat ID. Requires the already configured Chat.ReadWrite Microsoft Graph scope; the tool performs read-only requests.",
                category=ToolCategory.READ,
                params={
                    "chat_id": {"type": "string", "description": "Microsoft Graph chat ID"},
                    "limit": {"type": "integer", "default": 50, "minimum": 1, "maximum": 50},
                    "page_token": {"type": "string", "description": "Opaque continuation token from the previous page", "x-pagination-token": True},
                },
                required_params=["chat_id"],
                requires_confirmation=False,
                rate_limit=30,

                entity_params={'chat_id': 'teams_chat'},
                entity_id_fields={'chat_id': ['id', 'chat_id']},
                produces=['teams_message'],),
            ToolDefinition(
                name="get_user_info",
                description="Get the signed-in user or a specified Microsoft 365 user profile by user ID or UPN",
                category=ToolCategory.READ,
                params={
                    "user_id": {"type": "string", "description": "Optional Microsoft 365 user ID or UPN; omit for the signed-in user"},
                },
                rate_limit=30,

                entity_params={'user_id': 'teams_user'},
                entity_id_fields={'user_id': ['id', 'user_id']},
                produces=['teams_user'],),
            ToolDefinition(
                name="list_members",
                description="List members of a Microsoft Team",
                category=ToolCategory.READ,
                params={
                    "team_id": {"type": "string", "description": "The ID of the team"},
                    "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
                    "page_token": {"type": "string", "description": "Opaque continuation token from the previous page", "x-pagination-token": True},
                },
                required_params=["team_id"],
                rate_limit=30,

                entity_params={'team_id': 'teams_team'},
                entity_id_fields={'team_id': ['id', 'team_id']},
                produces=['teams_user'],),
            ToolDefinition(
                name="search_messages",
                description=(
                    "Search Microsoft Teams messages by content and optional date range. "
                    "A team ID is optional; without one, searches up to the stated accessible-team/channel "
                    "scan bounds (10 teams × 10 channels per team × 50 recent messages per channel by default). "
                    "Every response states the actual scan scope and whether the bounded result may be incomplete."
                ),
                category=ToolCategory.READ,
                params={
                    "team_id":  {"type": "string", "description": "Optional team ID to restrict the search"},
                    "query":    {"type": "string", "description": "Search query"},
                    "after":    {"type": "string", "description": "Inclusive ISO date/datetime lower bound", "format": "date", "x-window-bound": "start"},
                    "before":   {"type": "string", "description": "Inclusive ISO date/datetime upper bound", "format": "date", "x-window-bound": "end", "x-bound-inclusive": True},
                    "limit":    {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
                    "page_token": {"type": "string", "description": "Opaque continuation token from the previous page", "x-pagination-token": True},
                    "count_only": {"type": "boolean", "default": False, "description": "Count matches within the configured bounded Teams scan; incomplete scans return a lower bound"},
                },
                required_params=["query"],
                rate_limit=30,

                entity_params={'team_id': 'teams_team'},
                entity_id_fields={'team_id': ['id', 'team_id']},
                produces=['teams_message'], entity_lookup_params={"teams_message": "query"}),
        ]

    async def execute(
        self, tool_name: str, arguments: dict, user_id: str = "", tenant_id: str = "default",
    ) -> str:
        import httpx
        from package.app.settings import settings
        base = f"{settings.INTEGRATIONS_SERVICE_URL}/api/integrations-svc"
        headers = {
            "X-User-Id": user_id,
            "X-Tenant-Id": str(tenant_id or "default")[:64],
            "X-Internal-Secret": settings.INTERNAL_SECRET,
        } if user_id else {}

        routes = {
            "list_teams":      ("GET", f"{base}/teams/teams/page"),
            "list_channels":   ("GET", f"{base}/teams/channels/page"),
            "get_user_info":   ("GET", f"{base}/teams/user"),
            "list_members":    ("GET", f"{base}/teams/members/page"),
            "search_messages": ("GET", f"{base}/teams/search/page"),
            "get_message_replies": ("GET", f"{base}/teams/messages/replies/page"),
            "list_chats": ("GET", f"{base}/teams/chats/page"),
            "get_chat_messages": ("GET", f"{base}/teams/chats/messages/page"),
        }

        try:
            async with scoped_request_client(timeout=30.0) as c:

                def _unauth(r=None) -> ToolResult:
                    try:
                        detail = (r.json() if r is not None else {}).get("detail", "")
                    except Exception:
                        detail = ""
                    if "not connected" in str(detail).lower():
                        msg = "Teams is not connected. Connect it from the Plugins page."
                    else:
                        msg = "Teams authorization has expired. Please reconnect it from the Plugins page."
                    return ToolResult.from_http_status(401, msg)

                if tool_name == "send_message":
                    team_id    = arguments.get("team_id")
                    channel_id = arguments.get("channel_id")
                    content    = arguments.get("content")
                    if not team_id or not channel_id or not content:
                        return ToolResult("error", "team_id, channel_id, and content are required.",
                                          error_code="invalid_arguments",
                                          user_message="team_id, channel_id, and content are required.")
                    r = await c.post(f"{base}/teams/message", headers=headers,
                                     json={"team_id": team_id, "channel_id": channel_id, "content": content})
                    if r.status_code == 401:
                        return _unauth(r)
                    if r.status_code not in (200, 201):
                        return ToolResult.from_http_status(r.status_code, f"Teams message send failed (HTTP {r.status_code}).")
                    return ToolResult.success(
                        sanitize_tool_result(f"Message sent to Teams channel {channel_id}.", tool_name),
                        data={"channel_id": channel_id, "sent": True},
                    )

                if tool_name in {"update_message", "delete_message"}:
                    ids = {k: arguments.get(k) or "" for k in ("team_id", "channel_id", "message_id", "reply_id")}
                    if not (ids["team_id"] and ids["channel_id"] and ids["message_id"]):
                        return ToolResult("error", "team_id, channel_id, and message_id are required.",
                                          error_code="invalid_arguments",
                                          user_message="team_id, channel_id, and message_id are required.")
                    if tool_name == "update_message":
                        if not arguments.get("content"):
                            return ToolResult("error", "The new message content is required.", error_code="invalid_arguments",
                                              user_message="The new message content is required.")
                        r = await c.patch(f"{base}/teams/message", headers=headers, json={**ids, "content": arguments["content"]})
                    else:
                        r = await c.delete(f"{base}/teams/message", headers=headers, params=ids)
                    if r.status_code == 401:
                        return _unauth(r)
                    if r.status_code != 200:
                        return ToolResult.from_http_status(r.status_code, f"Teams message change failed (HTTP {r.status_code}).")
                    payload = r.json()
                    if payload.get("capability_not_available"):
                        message = str(payload.get("reason") or "Teams does not allow this operation on that message.")
                        return ToolResult("capability_not_available", message, data=payload,
                                          error_code="capability_not_available", user_message=message)
                    verb = "updated" if tool_name == "update_message" else "deleted"
                    return ToolResult.success(f"Teams message {verb}.", data={"message_id": ids["reply_id"] or ids["message_id"], verb: True})

                if tool_name == "get_messages":
                    team_id    = arguments.get("team_id", "")
                    channel_id = arguments.get("channel_id", "")
                    team_name    = arguments.get("team_name", "")
                    channel_name = arguments.get("channel_name", "")

                    # Resolve names → IDs when IDs are not provided
                    if (not team_id or not channel_id) and (team_name or channel_name):
                        resolve_r = await c.get(
                            f"{base}/teams/resolve",
                            headers=headers,
                            params={
                                "team_name":    team_name or team_id,
                                "channel_name": channel_name or channel_id,
                            },
                        )
                        if resolve_r.status_code == 401:
                            return _unauth(resolve_r)
                        if resolve_r.status_code == 403:
                            return ToolResult.from_http_status(403, _403_MSG, capability_message=_403_MSG)
                        if resolve_r.status_code != 200:
                            return ToolResult.from_http_status(resolve_r.status_code, "Teams name resolution failed.")
                        resolved = resolve_r.json()
                        if resolved.get("not_found") == "team":
                            msg = f"No team found matching '{team_name}'."
                            return ToolResult.success(msg, data={"items": []})
                        if resolved.get("not_found") == "channel":
                            msg = f"No channel found matching '{channel_name}' in that team."
                            return ToolResult.success(msg, data={"items": []})
                        if resolved.get("ambiguous_teams"):
                            names = ", ".join(t["displayName"] for t in resolved["ambiguous_teams"])
                            msg = f"Multiple teams match '{team_name}': {names}. Please be more specific."
                            return ToolResult.success(msg, data={"ambiguous": True, "items": []})
                        if resolved.get("ambiguous_channels"):
                            names = ", ".join(ch["displayName"] for ch in resolved["ambiguous_channels"])
                            msg = f"Multiple channels match '{channel_name}': {names}. Please be more specific."
                            return ToolResult.success(msg, data={"ambiguous": True, "items": []})
                        team_id    = resolved.get("team_id", team_id)
                        channel_id = resolved.get("channel_id", channel_id)

                    if not team_id or not channel_id:
                        return ToolResult("error",
                                          "Please provide team_id and channel_id, or team_name and channel_name.",
                                          error_code="invalid_arguments",
                                          user_message="Please provide team_id and channel_id, or team_name and channel_name.")

                    params: dict = {
                        "team_id":    team_id,
                        "channel_id": channel_id,
                        "limit":      min(int(arguments.get("limit") or 50), 50),
                    }
                    if arguments.get("page_token"):
                        params["page_token"] = arguments["page_token"]

                    r = await c.get(f"{base}/teams/messages/page", headers=headers, params=params)
                    if r.status_code == 401:
                        return ToolResult.from_http_status(401, "Teams authorization has expired. Please reconnect it from the Plugins page.")
                    if r.status_code == 403:
                        return ToolResult.from_http_status(403, _403_MSG, capability_message=_403_MSG)
                    if r.status_code != 200:
                        return ToolResult.from_http_status(r.status_code, f"Teams API returned HTTP {r.status_code}.")
                    payload = r.json()
                    if isinstance(payload, dict) and payload.get("capability_not_available"):
                        message = f"Capability unavailable: {payload.get('reason', 'This Teams operation is unavailable.')}"
                        return ToolResult("capability_not_available", message, data=payload,
                                          error_code="capability_not_available", user_message=message)
                    items = payload.get("items", []) if isinstance(payload, dict) else payload
                    lines = [
                        f"[{item.get('createdDateTime', '')}] {item.get('sender', 'unknown sender')}: {item.get('text', '')}"
                        for item in items
                    ]
                    return ToolResult.success(
                        sanitize_tool_result(self._format_page(payload, lines), tool_name),
                        data=payload,
                    )

                if tool_name not in routes:
                    return f"Error: Unknown tool: {tool_name}"

                method, url = routes[tool_name]
                params = {k: v for k, v in arguments.items() if v not in (None, "")}

                if tool_name == "list_teams":
                    params.setdefault("limit", 20)
                elif tool_name == "list_channels":
                    if not params.get("team_id"):
                        return ToolResult("error", "Please provide a team ID.",
                                          error_code="invalid_arguments", user_message="Please provide a team ID.")
                    params.setdefault("limit", 20)
                elif tool_name == "list_members":
                    if not params.get("team_id"):
                        return ToolResult("error", "Please provide a team ID.",
                                          error_code="invalid_arguments", user_message="Please provide a team ID.")
                    params.setdefault("limit", 20)
                elif tool_name == "list_chats":
                    params.setdefault("limit", 20)
                elif tool_name == "get_chat_messages":
                    if not params.get("chat_id"):
                        return ToolResult("error", "Please provide a Teams chat ID.", error_code="invalid_arguments", user_message="Please provide a Teams chat ID.")
                    params.setdefault("limit", 50)
                elif tool_name == "get_message_replies":
                    for required in ("team_id", "channel_id", "message_id"):
                        if not params.get(required):
                            return ToolResult("error", f"Please provide {required}.", error_code="invalid_arguments", user_message=f"Please provide {required}.")
                    params.setdefault("limit", 50)
                elif tool_name == "search_messages":
                    if not params.get("query") and not arguments.get("query"):
                        return ToolResult("error", "Please provide a Teams message search query.",
                                          error_code="invalid_arguments",
                                          user_message="Please provide a Teams message search query.")
                    params["q"] = params.pop("query", arguments.get("query", ""))
                    params.setdefault("limit", 20)
                    params["count_only"] = bool(arguments.get("count_only", False))

                r = await c.request(method, url, headers=headers, params=params)

                if r.status_code == 401:
                    return _unauth(r)
                if r.status_code == 403:
                    # For message-related tools, name the required scope
                    if tool_name in ("get_messages", "search_messages"):
                        message = _403_MSG
                        error_data = None
                        if tool_name == "search_messages":
                            message += (
                                " No search scan was completed. The integrations service's configured "
                                "scan bounds are reported with successful or capability-level search results."
                            )
                            error_data = {
                                "limits_applied": None,
                                "completeness_note": "Teams search was denied before a scan could run.",
                            }
                        return ToolResult.from_http_status(
                            403, message, data=error_data, capability_message=message,
                        )
                    if tool_name == "get_message_replies":
                        message = "Microsoft Graph denied message replies. The connection requires the ChannelMessage.Read.All scope."
                        return ToolResult.from_http_status(403, message, capability_message=message)
                    if tool_name in ("list_chats", "get_chat_messages"):
                        message = "Microsoft Graph denied chat access. The connection requires the delegated Chat.ReadWrite scope."
                        return ToolResult.from_http_status(403, message, capability_message=message)
                    return ToolResult.from_http_status(
                        403,
                        "Microsoft Graph denied this operation. The required delegated or admin-consented permission may be missing.",
                        capability_message="Microsoft Graph denied this operation.",
                    )
                if r.status_code not in (200, 201):
                    return ToolResult.from_http_status(r.status_code, f"Teams API returned HTTP {r.status_code}.")

                payload = r.json()
                if isinstance(payload, dict) and payload.get("capability_not_available"):
                    message = f"Capability unavailable: {payload.get('reason', 'This Teams operation is unavailable.')}"
                    if tool_name == "search_messages":
                        if payload.get("completeness_note"):
                            message += " " + str(payload["completeness_note"])
                        if payload.get("limits_applied"):
                            message += f" Scan limits: {payload['limits_applied']}"
                    return ToolResult("capability_not_available", message, data=payload,
                                      error_code="capability_not_available", user_message=message)

                if not isinstance(payload, dict) or "items" not in payload:
                    return ToolResult.success(
                        sanitize_tool_result(str(payload), tool_name),
                        data=payload if isinstance(payload, (dict, list)) else None,
                    )

                if tool_name == "search_messages" and payload.get("count_only"):
                    count = int(payload.get("count") or 0)
                    complete = bool(payload.get("count_complete"))
                    message = f"{'Exactly' if complete else 'At least'} {count} Teams message(s) matched the query within the configured scan."
                    if payload.get("completeness_note"):
                        message += " " + str(payload["completeness_note"])
                    if payload.get("limits_applied"):
                        message += f" Scan limits: {payload['limits_applied']}"
                    return ToolResult.success(sanitize_tool_result(message, tool_name), data=payload)

                items = payload.get("items", [])
                if tool_name in ("get_message_replies", "get_chat_messages"):
                    lines = [
                        f"[{item.get('createdDateTime', '')}] {item.get('sender', 'unknown sender')}: {item.get('text', '')}"
                        for item in items
                    ]
                    if not lines:
                        lines.append("No Teams messages were returned for this request.")
                elif tool_name == "list_chats":
                    lines = [
                        f"{item.get('chat_type', 'chat')} chat {item.get('id', '')}: {item.get('topic') or 'no topic'}"
                        for item in items
                    ]
                    if not lines:
                        lines.append("No 1:1 or group Teams chats were returned.")
                elif tool_name == "search_messages":
                    lines = [
                        f"{item.get('team_name', '')} / {item.get('channel_name', '')} "
                        f"[{item.get('createdDateTime', '')}] {item.get('sender', item.get('from', ''))}: {item.get('text', '')}"
                        for item in items
                    ]
                    if not items:
                        lines.append("No Teams messages matched the query within the stated scan scope.")
                else:
                    lines = [
                        f"{item.get('displayName', item.get('name', ''))} (ID: {item.get('id', '')})"
                        for item in items
                    ]

                return ToolResult.success(
                    sanitize_tool_result(self._format_page(payload, lines), tool_name),
                    data=payload,
                )

        except httpx.TimeoutException:
            return ToolResult.timed_out("Teams timed out. Please retry.")
        except Exception as exc:
            logger.error("Teams tool %s failed for user %s (%s)", tool_name, user_id, type(exc).__name__)
            message = "Teams is temporarily unavailable. No substitute tool was executed."
            return ToolResult("error", message, error_code="provider_unavailable", user_message=message)

    @staticmethod
    def _format_page(payload: dict, lines: list[str]) -> str:
        if not isinstance(payload, dict):
            return "\n".join(lines)
        total = payload.get("total_known")
        items = payload.get("items", [])
        summary = (
            f"Showing {len(items)} of {total} results."
            if total is not None
            else f"Showing {len(items)} results."
        )
        if payload.get("next_page_token"):
            summary += f" More results available; next page token: {payload['next_page_token']}"
        if payload.get("truncated") and not payload.get("next_page_token"):
            summary += " Results may be incomplete because a bounded provider scan reached its limit."
        if payload.get("completeness_note"):
            summary += " " + str(payload["completeness_note"])
        if payload.get("limits_applied"):
            summary += f" Scan limits: {payload['limits_applied']}"
        return summary + ("\n" + "\n".join(lines) if lines else "")
