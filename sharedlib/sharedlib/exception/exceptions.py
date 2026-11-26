class ServiceException(Exception):
    def __init__(
        self,
        message: str = "Request error.",
        errors: dict = {},
        code: int = 400,
    ) -> None:
        self.message = message
        self.errors = errors
        self.code = code


class PlannerUnavailableError(ServiceException):
    """Raised when the semantic planner cannot produce a plan (LLM failure)."""
    def __init__(self, message: str = "Planner is temporarily unavailable. Please try again."):
        super().__init__(message=message, code=503)


class ToolExecutionError(ServiceException):
    """Raised when a tool execution fails."""
    def __init__(self, message: str = "Tool execution failed.", tool: str = "", plugin: str = ""):
        super().__init__(message=message, code=502)
        self.tool = tool
        self.plugin = plugin


class ResourceExhaustedError(ServiceException):
    """Raised when rate limits or resource quotas are exceeded."""
    def __init__(self, message: str = "Resource exhausted. Please try again later."):
        super().__init__(message=message, code=429)


class PermissionDeniedError(ServiceException):
    """Raised when user lacks permission for an operation."""
    def __init__(self, message: str = "Permission denied.", tool: str = "", plugin: str = ""):
        super().__init__(message=message, code=403)
        self.tool = tool
        self.plugin = plugin


class ConfirmationRequiredError(ServiceException):
    """Raised when a tool requires user confirmation."""
    def __init__(self, message: str = "Confirmation required.", tool: str = "", plugin: str = "", params: dict = None):
        super().__init__(message=message, code=409)
        self.tool = tool
        self.plugin = plugin
        self.params = params or {}


class SessionConflictError(ServiceException):
    """Raised when session state version conflict occurs (CAS failure)."""
    def __init__(self, message: str = "Session state conflict. Please retry.", version: int = 0):
        super().__init__(message=message, code=409)
        self.version = version


class DataUnavailableError(ServiceException):
    """Raised when required data is unavailable (DB, Redis, etc.)."""
    def __init__(self, message: str = "Required data is temporarily unavailable.", source: str = ""):
        super().__init__(message=message, code=503)
        self.source = source