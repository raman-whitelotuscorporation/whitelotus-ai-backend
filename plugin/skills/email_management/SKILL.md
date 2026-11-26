---
name: email_management
description: Search, read, summarize, draft, and send emails via Gmail. Use this skill when the user asks to find, check, read, summarize, reply to, compose, draft, or send an email.
---

Use this skill when the user asks to find, check, read, summarize, reply to, compose, draft, or send an email.

Explicit user instructions always take priority over the steps below.

**Search and summarize**

1. Extract `sender` and `subject` from the user's message. Either may be empty.
2. Call `gmail_search` with the extracted `sender`, `subject`, and `sort="latest"`.
3. Present the result: from, subject, date, and full body.
4. Summarize key points and list action items.
5. Ask: "Would you like me to draft a reply?"

**Read inbox**

1. Call `gmail_read_inbox` with `max_results=10`.
2. Present as a numbered list: sender, subject, date, snippet.

**Draft and send**

1. Identify `to`, `subject`, and `body` from the user's message or prior context. Ask for any that are missing.
2. Call `gmail_draft` with those three arguments and show the full draft to the user.
3. Wait for explicit approval. Accepted phrases: "send it", "looks good", "yes", "approve", "go ahead".
4. If the user requests changes, apply them and call `gmail_draft` again from step 2.
5. Only after explicit approval, call `gmail_send` with the same `to`, `subject`, and `body`.

Do not call `gmail_send` without a prior `gmail_draft` and explicit user approval in the same conversation turn.
Do not delete, archive, or modify emails.
Do not infer a recipient address that the user has not provided or confirmed.
If Gmail is not connected, say: "Gmail is not connected. Open Plugins settings to connect it." Do not attempt any Gmail tool call.

Consult `references/approval_phrases.md` when deciding whether a user response counts as approval.
