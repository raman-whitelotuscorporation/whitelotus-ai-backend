---
name: developer_tools
description: Triage Jira tickets and Slack channels. Use this skill when the user asks about issue trackers or team messaging.
---

Use this skill when the user asks about Jira tickets or Slack channels and messages.

Explicit user instructions always take priority over the steps below.

**Jira**

1. If the user provides a ticket key matching the pattern `PROJ-123`, call `get_jira_info` with that key as `ticket` and the user's message as `query`.
2. Otherwise call `get_jira_info` with the user's message as `query`.
3. Present each result as: key, status, summary, assignee.

**Slack — read**

1. Call `slack_channels` and list the channel names.

**Slack — send**

1. Identify `channel` and `text` from the user's message. Ask for any that are missing.
2. Confirm with the user: "Send '[text]' to [channel]?"
3. Only after explicit confirmation, call `slack_send` with `channel` and `text`.

Do not call `slack_send` without explicit user confirmation of both the channel and the message text.
Do not infer a channel the user has not named or confirmed.
If a plugin is not connected, say: "The [plugin] plugin is not connected. Open Plugins settings to connect it." Do not attempt any tool call for that plugin.
