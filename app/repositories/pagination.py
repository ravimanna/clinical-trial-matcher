"""Offset pagination for repository list queries."""

from typing import Any, TypeVar

from sqlalchemy import ColumnElement, Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

RowT = TypeVar("RowT")


async def paginate(
    session: AsyncSession,
    stmt: Select[RowT],
    *order_by: ColumnElement[Any],
    limit: int,
    offset: int,
    populate_existing: bool = False,
) -> tuple[list[RowT], int]:
    """Return one page of `stmt` and the total row count matching its filters.

    The count is taken from `stmt` itself (as a subquery), so it always reflects exactly the
    same filters as the page. `order_by` is mandatory and must end in a unique column, otherwise
    rows can repeat or vanish across pages.
    """
    if not order_by:
        raise ValueError("paginate() requires a deterministic order_by ending in a unique column.")
    total = await session.scalar(select(func.count()).select_from(stmt.subquery()))
    page_stmt = stmt.order_by(*order_by).limit(limit).offset(offset)
    if populate_existing:
        # Re-read stored values even for objects already in the identity map.
        page_stmt = page_stmt.execution_options(populate_existing=True)
    return list(await session.scalars(page_stmt)), total or 0
