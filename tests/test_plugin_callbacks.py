"""
Simulate OAuth callbacks for all plugins by storing and retrieving tokens
via RabbitMQ (oauth_token_upsert / oauth_token_get_raw).

Run inside the user container:
  docker cp tests/test_plugin_callbacks.py user:/tmp/test_plugin_callbacks.py
  docker exec user python3 /tmp/test_plugin_callbacks.py
"""
import asyncio
import os

os.environ.setdefault("RABBIT_URL", "amqp://guest:guest@rabbit:5672/?frameMax=131072")
os.environ.setdefault("REDIS_URL", "redis://redis:6379/0")
os.environ.setdefault("INTERNAL_SECRET", "change-me-internal-secret")

USER_ID = "d7130f25-5ba9-4e25-8be6-fc9054c1f292"

# (provider, access_token, refresh_token, expires_at, scopes)
TOKENS = [
    ("slack",        "xoxb-callback-slack-token",  None,                        None,                        "channels:read,chat:write"),
    ("jira",         "jira_callback_access",        "jira_callback_refresh",     "2026-12-01T00:00:00+00:00", "read:jira-work|cloud_id:real-cloud-abc123"),
    ("gmail",        "gmail_callback_access",       "gmail_callback_refresh",    "2026-12-01T00:00:00+00:00", "https://mail.google.com/"),
    ("google_cal",   "gcal_callback_access",        "gcal_callback_refresh",     "2026-12-01T00:00:00+00:00", "https://www.googleapis.com/auth/calendar"),
    ("google_drive", "gdrive_callback_access",      "gdrive_callback_refresh",   "2026-12-01T00:00:00+00:00", "https://www.googleapis.com/auth/drive"),
    ("teams",        "teams_callback_access",       "teams_callback_refresh",    "2026-12-01T00:00:00+00:00", "Team.ReadBasic.All Channel.ReadBasic.All"),
]


async def run():
    from sharedlib.communication.call_service import acall_service

    print("=== Simulate callback: store tokens for all providers ===")
    for provider, access, refresh, expires, scopes in TOKENS:
        r = await acall_service(
            request_data={"method": "oauth_token_upsert", "request": {
                "user_id": USER_ID, "provider": provider,
                "access_token": access, "refresh_token": refresh,
                "expires_at": expires, "scopes": scopes,
            }},
            destination="wl_user_exchange",
            source="wl_integrations_exchange",
        )
        print(f"  STORE {provider}: code={r.get('code')} -> {r.get('response')}")

    print("\n=== Retrieve all stored tokens ===")
    for provider, _, _, _, _ in TOKENS:
        r = await acall_service(
            request_data={"method": "oauth_token_get_raw", "request": {"user_id": USER_ID, "provider": provider}},
            destination="wl_user_exchange",
            source="wl_integrations_exchange",
        )
        resp = r.get("response", {})
        access = str(resp.get("access_token", ""))
        refresh = str(resp.get("refresh_token", "")) or "None"
        scopes = str(resp.get("scopes", ""))
        print(f"  GET {provider}: code={r.get('code')} access={access[:30]} refresh={refresh[:20]} scopes={scopes[:40]}")


asyncio.run(run())
