from sharedlib.db.models import User


def _profile(u: User) -> dict:
    return {
        "user_id":           u.user_id,
        "email":             u.email,
        "display_name":      u.display_name,
        "role":              u.role.value if hasattr(u.role, "value") else u.role,
        "is_active":         u.is_active,
        "auth_version":      int(getattr(u, "auth_version", 0) or 0),
        "is_email_verified": getattr(u, "is_email_verified", False),
        "avatar_url":        u.avatar_url,
        "tenant_id":         getattr(u, "tenant_id", "default") or "default",
        "timezone":          getattr(u, "timezone", "UTC") or "UTC",
        "timezone_source":   getattr(u, "timezone_source", "unknown") or "unknown",
        "timezone_confirmed": bool(getattr(u, "timezone_confirmed", False)),
        "created_at":        u.created_at.isoformat() if u.created_at else None,
        "updated_at":        u.updated_at.isoformat() if u.updated_at else None,
    }
