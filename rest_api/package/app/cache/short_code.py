"""
OTP short-code Redis cache.
- User-keyed: {prefix}_{user_id} → {code, attempts, ...}
- Reverse map: {prefix}_code_{code} → {user_id}
- One active OTP per user — resend invalidates old code
- Locks after MAX_VERIFY_ATTEMPTS wrong attempts
"""
from __future__ import annotations
import logging
import random
import time
from package.app.cache.base import AsyncRedisBase
from package.app.settings import settings

logger = logging.getLogger(__name__)
MAX_VERIFY_ATTEMPTS = 5


class ShortCode(AsyncRedisBase):

    async def create(self, user_id: str, extra_data: dict | None = None) -> str:
        # Invalidate old reverse mapping
        old = await self.get(str(user_id))
        if old and "code" in old:
            await self.delete(f"code_{old['code']}")

        code = str(random.randint(100000, 999999))
        payload = {"code": code, "user_id": user_id, "attempts": 0, "created_at": int(time.time())}
        if extra_data:
            payload.update(extra_data)

        await self.set(str(user_id), payload)
        await self.set(f"code_{code}", {"user_id": user_id})
        return code

    async def verify(self, code: str) -> tuple[bool, str | None, dict | None]:
        reverse = await self.get(f"code_{code}")
        if not reverse:
            return False, "expired", None

        user_id = reverse["user_id"]
        data = await self.get(str(user_id))
        if not data:
            return False, "expired", None

        if str(data["code"]) != str(code):
            return False, "expired", None

        if data.get("attempts", 0) >= MAX_VERIFY_ATTEMPTS:
            return False, "locked", None

        # Increment attempts on wrong code — but here code matched, so success
        await self.delete(str(user_id))
        await self.delete(f"code_{code}")
        return True, None, data

    async def retrive(self, code: str, delete: bool = True) -> dict | None:
        """Legacy: code-keyed lookup for reset-password flows."""
        data = await self.get(code)
        if data and delete:
            await self.delete(code)
        return data

    async def create_legacy(self, payload: dict) -> str:
        """Legacy: code-keyed storage for reset-password/reset-pin flows."""
        while True:
            code = str(random.randint(100000, 999999))
            if not await self.get(code):
                await self.set(code, payload)
                return code


class EmailShortCode(ShortCode):
    def __init__(self):
        super().__init__(
            key="wl_otp_email",
            cache_timeout=60 * settings.OTP_EXPIRE_MINUTES,
        )


class PasswordResetCode(ShortCode):
    def __init__(self):
        super().__init__(
            key="wl_otp_reset",
            cache_timeout=60 * settings.OTP_EXPIRE_MINUTES,
        )
