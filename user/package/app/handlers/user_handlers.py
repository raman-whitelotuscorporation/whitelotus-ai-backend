"""
user/handlers/user_handlers.py
Registry — imports all BaseHandler subclasses so BaseHandler.sub_classes
is populated when main.py does: import package.app.handlers.user_handlers
"""
from package.app.handlers.user_register import UserCreateHandler        # noqa: F401
from package.app.handlers.user_login import LoginHandler                # noqa: F401
from package.app.handlers.user_get_single import GetSingleHandler       # noqa: F401
from package.app.handlers.user_get_all import GetAllHandler             # noqa: F401
from package.app.handlers.user_update import (                          # noqa: F401
    UpdateHandler,
    ChangePasswordHandler,
    VerifyEmailHandler,
    ResetPasswordHandler,
    UpdateRoleHandler,
    ByEmailHandler,
)
from package.app.handlers.user_delete import UserDeleteHandler          # noqa: F401
from package.app.handlers.oauth_token_handler import (                  # noqa: F401
    OAuthTokenUpsertHandler,
    OAuthTokenGetRawHandler,
)

from package.app.handlers.organization_handlers import (  # noqa: F401
    OrganizationGetHandler, OrganizationMembersHandler, OrganizationInvitationsHandler,
    OrganizationInviteHandler, OrganizationInvitationReissueHandler,
    OrganizationMemberRoleHandler, OrganizationMemberRemoveHandler,
)
