"""
sharedlib/responses/response_helper.py
Mirrors mrkutil ServiceResponse exactly.
Returns a plain dict — not a class instance.

Usage:
    return ServiceResponse(200, user_object)       # response = user_object
    return ServiceResponse(404, "Not found")       # response = {"message": "Not found"}
    return ServiceResponse(400, "Bad", errors=[…]) # response = {"message": "Bad", "errors": […]}
"""


class ServiceResponse:
    _HTTP = {
        200: "OK", 201: "Created", 204: "No Content",
        400: "Bad Request", 401: "Unauthorized", 403: "Forbidden",
        404: "Not Found", 409: "Conflict", 422: "Unprocessable Entity",
        429: "Too Many Requests", 500: "Internal Server Error",
        502: "Bad Gateway", 503: "Service Unavailable", 504: "Gateway Timeout",
    }

    def __new__(cls, code: int, message=None, errors: list = None, avoid_empty: bool = False):
        new_message = message
        if not avoid_empty and not message:
            new_message = cls._HTTP.get(code, "Unknown")

        data = {"code": code, "response": {"message": new_message}}
        if errors:
            data["response"]["errors"] = errors
        if not isinstance(new_message, str):
            data["response"] = new_message
        return data
