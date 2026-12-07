"""StudyCriteriaEmbeddingRepository (US-3.1) against real Postgres."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import StudyCriteriaEmbedding
from app.repositories import StudyCriteriaEmbeddingRepository, StudyRepository
from app.schemas import StoredEmbedding
from evals.helpers import eligibility_study, stepping_clock
from evals.openai_fakes import keyword_vector

START = datetime(2026, 12, 6, tzinfo=UTC)


async def _study_id(session: AsyncSession, nct_id: str = "NCT09990001") -> uuid.UUID:
    study, _ = await StudyRepository(session).upsert_study(eligibility_study(nct_id), {})
    return study.id


async def test_upsert_inserts_then_replaces_the_vector(db_session: AsyncSession) -> None:
    study_id = await _study_id(db_session)
    repository = StudyCriteriaEmbeddingRepository(db_session, clock=stepping_clock(START))

    await repository.upsert_embedding(
        study_id, embedding=keyword_vector("breast"), source_sha256="a" * 64, embedding_model="m1"
    )
    await repository.upsert_embedding(
        study_id, embedding=keyword_vector("lung"), source_sha256="b" * 64, embedding_model="m2"
    )

    assert await repository.find_by_study_ids([study_id]) == {
        study_id: StoredEmbedding(source_sha256="b" * 64, embedding_model="m2")
    }
    row = await db_session.scalar(
        select(StudyCriteriaEmbedding).execution_options(populate_existing=True)
    )
    assert row is not None
    assert list(row.embedding) == keyword_vector("lung")
    assert row.embedded_at == START.replace(minute=1)


async def test_lookup_and_delete_touch_only_the_named_studies(db_session: AsyncSession) -> None:
    first, second = await _study_id(db_session), await _study_id(db_session, "NCT09990002")
    repository = StudyCriteriaEmbeddingRepository(db_session)
    for study_id in (first, second):
        await repository.upsert_embedding(
            study_id, embedding=keyword_vector("x"), source_sha256="a" * 64, embedding_model="m"
        )

    await repository.delete_for_studies([first])

    assert set(await repository.find_by_study_ids([first, second])) == {second}
    assert await repository.find_by_study_ids([]) == {}
    await repository.delete_for_studies([])  # no-op, no error


async def test_get_embedding_returns_the_vector_and_its_model(db_session: AsyncSession) -> None:
    study_id = await _study_id(db_session)
    repository = StudyCriteriaEmbeddingRepository(db_session)

    assert await repository.get_embedding(study_id) is None
    await repository.upsert_embedding(
        study_id, embedding=keyword_vector("lung"), source_sha256="a" * 64, embedding_model="m1"
    )

    assert await repository.get_embedding(study_id) == (keyword_vector("lung"), "m1")
