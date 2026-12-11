"""Why a call to the matching API failed, each with the one plain sentence the page shows.

The page never shows a response body or a stack trace (US-5.2a AC8): a ProblemDetails error
contributes only its title, detail and request ID.
"""


class MatchingApiError(Exception):
    """Base: `user_message` is safe to show as is."""

    def __init__(self, user_message: str) -> None:
        super().__init__(user_message)
        self.user_message = user_message


class ApiProblem(MatchingApiError):
    """The API answered with an error status."""

    def __init__(self, status: int, title: str, detail: str | None, request_id: str | None):
        parts = [f"{title}: {detail}" if detail else title]
        if request_id:
            parts.append(f"Request ID: {request_id}")
        super().__init__(" ".join(parts))
        self.status = status
        self.request_id = request_id


class ApiUnreachable(MatchingApiError):
    def __init__(self) -> None:
        super().__init__("The matching service could not be reached.")


class ApiTimedOut(MatchingApiError):
    def __init__(self, timeout_seconds: float) -> None:
        minutes = round(timeout_seconds / 60)
        super().__init__(f"The matching service did not answer within {minutes} minutes.")
