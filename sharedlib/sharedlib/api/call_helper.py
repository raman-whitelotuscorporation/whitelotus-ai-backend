"""
Async HTTP helper for inter-service calls.
Wraps httpx calls with consistent error handling.
"""
import httpx
import logging
from .exception import CustomHTTPException
from sharedlib.http_client import INTERNAL_CLIENT, pooled_request_client

logger = logging.getLogger(__name__)


async def call_service_or_raise(
    url: str,
    method: str = "POST",
    payload: dict = None,
    headers: dict = None,
    timeout: float = 10.0,
) -> dict:
    """
    Call an internal service via HTTP and raise CustomHTTPException on failure.
    Returns parsed JSON response on success.
    """
    try:
        async with pooled_request_client(INTERNAL_CLIENT, timeout=timeout) as client:
            resp = await client.request(
                method=method,
                url=url,
                json=payload,
                headers=headers or {},
            )
        if resp.status_code >= 400:
            try:
                detail = resp.json()
            except Exception:
                detail = {"message": resp.text}
            raise CustomHTTPException(
                message=detail.get("message", "Upstream service error"),
                status_code=resp.status_code,
            )
        return resp.json()
    except httpx.ConnectError:
        logger.error("Service unreachable: %s", url)
        raise CustomHTTPException(
            message="Upstream service unavailable",
            status_code=503,
        )
    except CustomHTTPException:
        raise
    except Exception as exc:
        logger.exception("Unexpected error calling %s: %s", url, exc)
        raise CustomHTTPException(
            message="Internal service call failed",
            status_code=502,
        )
