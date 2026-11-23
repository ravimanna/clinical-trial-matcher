from pydantic import BaseModel, Field

PROBLEM_JSON_MEDIA_TYPE = "application/problem+json"


class ProblemDetails(BaseModel):
    """RFC 7807 error contract, extended with `error_code` and `request_id`."""

    type: str = Field(default="about:blank", description="URI reference identifying the problem.")
    title: str = Field(description="Short, human-readable summary of the problem type.")
    status: int = Field(description="HTTP status code.")
    error_code: str = Field(description="Stable machine-readable error identifier.")
    detail: str = Field(description="Explanation specific to this occurrence.")
    request_id: str = Field(description="Correlation ID matching the X-Request-ID header.")
