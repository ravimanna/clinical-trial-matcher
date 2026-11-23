"""Generic offset-pagination response envelope shared by every list endpoint."""

from typing import Generic, TypeVar

from pydantic import BaseModel, Field

ItemT = TypeVar("ItemT")


class Page(BaseModel, Generic[ItemT]):
    """`items` for one page plus the `total` matching rows; `limit`/`offset` echo the request.

    Subclass per resource (`class PaginatedXResponse(Page[XRead]): ...`) so OpenAPI keeps a
    stable, readable schema name instead of `Page_XRead_`.
    """

    items: list[ItemT] = Field(default_factory=list)
    total: int
    limit: int
    offset: int
