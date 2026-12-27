"""Errors whose message is safe to show on the page."""


class AppError(Exception):
    status = 400
    code = "bad_request"

    def __init__(self, message, status=None, code=None):
        super().__init__(message)
        self.message = message
        if status is not None:
            self.status = status
        if code is not None:
            self.code = code
