"""Siembras compartidas: usuario y su vínculo con el núcleo.

Vivían en `test_applications_contract.py`; al retirarse el vertical local de
candidaturas (DT-148), las conservan aquí los tests de feedback del core, de la
watchlist escolar, de documentos y de colegios que las importaban.
"""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from models.user import User
from services.matching.identity import set_profile_link

JOB_HASH = "a" * 32


async def seed_user(db: AsyncSession) -> uuid.UUID:
    user = User(
        email=f"contract-{uuid.uuid4().hex[:8]}@example.com",
        hashed_password="x",
        gdpr_consent=True,
    )
    db.add(user)
    await db.flush()
    return user.id


@pytest.fixture
async def seeded(db_session):
    """Linked user fixture shared by Core feedback and school-state tests."""
    user_id = await seed_user(db_session)
    await db_session.commit()
    core_profile_id = uuid.uuid4()
    await set_profile_link(db_session, user_id, core_profile_id, updated_by="tests")
    return user_id, SimpleNamespace(profile_id=core_profile_id), None
