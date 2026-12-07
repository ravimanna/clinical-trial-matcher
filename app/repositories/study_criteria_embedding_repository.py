"""Persistence for trials' searchable representations (US-3.1).

Derived retrieval state, not a clinical record: rows are replaced or removed as trial text
changes, and the audited `studies` row is never touched.
"""

import uuid
from collections.abc import Callable, Collection
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import utc_now
from app.models.study_criteria_embedding import StudyCriteriaEmbedding
from app.schemas.study import StoredEmbedding


class StudyCriteriaEmbeddingRepository:
    def __init__(self, session: AsyncSession, *, clock: Callable[[], datetime] = utc_now) -> None:
        self._session = session
        self._clock = clock

    async def find_by_study_ids(
        self, study_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, StoredEmbedding]:
        """What each stored vector was computed from; studies without one are absent."""
        if not study_ids:
            return {}
        rows = await self._session.execute(
            select(
                StudyCriteriaEmbedding.study_id,
                StudyCriteriaEmbedding.source_sha256,
                StudyCriteriaEmbedding.embedding_model,
            ).where(StudyCriteriaEmbedding.study_id.in_(study_ids))
        )
        return {row.study_id: StoredEmbedding.model_validate(row) for row in rows}

    async def get_embedding(self, study_id: uuid.UUID) -> tuple[list[float], str] | None:
        """The trial's stored vector and the model that produced it, or None."""
        row = (
            await self._session.execute(
                select(
                    StudyCriteriaEmbedding.embedding, StudyCriteriaEmbedding.embedding_model
                ).where(StudyCriteriaEmbedding.study_id == study_id)
            )
        ).one_or_none()
        if row is None:
            return None
        return [float(value) for value in row.embedding], row.embedding_model

    async def upsert_embedding(
        self,
        study_id: uuid.UUID,
        *,
        embedding: list[float],
        source_sha256: str,
        embedding_model: str,
    ) -> None:
        values = {
            "embedding": embedding,
            "source_sha256": source_sha256,
            "embedding_model": embedding_model,
            "embedded_at": self._clock(),
        }
        await self._session.execute(
            insert(StudyCriteriaEmbedding)
            .values(study_id=study_id, **values)
            .on_conflict_do_update(index_elements=[StudyCriteriaEmbedding.study_id], set_=values)
        )

    async def delete_for_studies(self, study_ids: Collection[uuid.UUID]) -> None:
        """Remove vectors that no longer describe their trial, so it is listed unranked rather
        than ranked by text it no longer has."""
        if study_ids:
            await self._session.execute(
                delete(StudyCriteriaEmbedding).where(StudyCriteriaEmbedding.study_id.in_(study_ids))
            )
