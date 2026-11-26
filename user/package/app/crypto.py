"""
Fernet symmetric encryption for OAuth token values.

Generate a key once and set TOKEN_ENCRYPTION_KEY in .env:
    python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

In production (DEVELOP=false) the service refuses to start without this key.
In development (DEVELOP=true) tokens fall back to plaintext with a warning.
"""
from __future__ import annotations
import logging
from cryptography.fernet import Fernet, InvalidToken
from package.app.settings import settings

logger = logging.getLogger(__name__)

_fernet: Fernet | None = None


def assert_encryption_key() -> None:
    """
    Call once at startup. Raises RuntimeError in production if
    TOKEN_ENCRYPTION_KEY is not set, preventing plaintext token storage.
    """
    if not settings.TOKEN_ENCRYPTION_KEY and not settings.DEVELOP:
        raise RuntimeError(
            "TOKEN_ENCRYPTION_KEY is not set. "
            "Generate one with: "
            "python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\" "
            "and add it to your environment before starting in production."
        )


def _get_fernet() -> Fernet | None:
    global _fernet
    if _fernet is not None:
        return _fernet
    key = settings.TOKEN_ENCRYPTION_KEY
    if not key:
        logger.warning(
            "TOKEN_ENCRYPTION_KEY is not set — OAuth tokens stored as plaintext. "
            "Set this variable before going to production."
        )
        return None
    _fernet = Fernet(key.encode())
    return _fernet


def encrypt(value: str) -> str:
    """Encrypt a string. Returns ciphertext as a UTF-8 string."""
    f = _get_fernet()
    if f is None:
        return value  # dev fallback — plaintext
    return f.encrypt(value.encode()).decode()


def decrypt(value: str) -> str:
    """Decrypt a ciphertext string. Returns plaintext."""
    f = _get_fernet()
    if f is None:
        return value  # dev fallback — plaintext
    try:
        return f.decrypt(value.encode()).decode()
    except InvalidToken:
        logger.error("Failed to decrypt OAuth token — key mismatch or corrupted data")
        raise ValueError("Token decryption failed")
