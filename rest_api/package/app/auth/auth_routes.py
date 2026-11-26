"""
auth_routes.py — Single source of truth for ALL route permissions.

Pattern (mirrors reference project):
  Every protected route is listed here with its tag + function name.
  JWTBearer reads this to enforce role-based access.

  permissions:
    "all"              → any authenticated user
    ["ADMIN"]          → only ADMIN role
    ["ADMIN","MEMBER"] → ADMIN or MEMBER role
"""

AUTH_ROUTES = {

    # ── auth ──────────────────────────────────────────────────────────────────
    "auth": {
        "logout": {
            "permissions": "all",
        },
    },

    # ── profile (user self-service) ───────────────────────────────────────────
    "profile": {
        "get_me": {
            "permissions": "all",
        },
        "update_me": {
            "permissions": "all",
        },
        "change_password": {
            "permissions": "all",
        },
    },

    # ── admin (user management) ───────────────────────────────────────────────
    "admin": {
        "list_users": {
            "permissions": ["ADMIN"],
        },
        "update_role": {
            "permissions": ["ADMIN"],
        },
        "deactivate_user": {
            "permissions": ["ADMIN"],
        },
    },

    # ── organizations ─────────────────────────────────────────────────────────
    "organizations": {
        "get_organization": {"permissions": "all"},
        "list_members": {"permissions": "all"},
        "list_invitations": {"permissions": ["ADMIN"]},
        "create_invitation": {"permissions": ["ADMIN"]},
        "reissue_invitation": {"permissions": ["ADMIN"]},
        "update_member_role": {"permissions": ["ADMIN"]},
        "remove_member": {"permissions": ["ADMIN"]},
    },

    # ── session ───────────────────────────────────────────────────────────────
    "session": {
        "create_session": {
            "permissions": "all",
        },
        "list_sessions": {
            "permissions": "all",
        },
        "get_session": {
            "permissions": "all",
        },
        "delete_session": {
            "permissions": "all",
        },
        "get_history": {
            "permissions": "all",
        },
    },

    # ── rag ───────────────────────────────────────────────────────────────────
    "rag": {
        "ingest": {
            "permissions": "all",
        },
        "ingest_file": {
            "permissions": "all",
        },
        "search": {
            "permissions": "all",
        },
        "list_documents": {
            "permissions": "all",
        },
        "delete_document": {
            "permissions": "all",
        },
    },


}
