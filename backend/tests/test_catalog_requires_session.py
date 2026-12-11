"""A-51: el catálogo del BFF exige sesión (decisión del propietario, 2026-12-09)."""

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select

import routers.jobs as jobs_router
from models.user import User
from services.matching.identity import set_profile_link
from tests.conftest import random_email


class _FakeCatalog:
    searches: list = []

    async def search(self, params):
        self.searches.append(params)
        return {
            "data": [],
            "total": 0,
            "limit": params.limit,
            "offset": params.offset,
            "has_more": False,
        }

    async def get(self, hash):
        return None


@pytest.fixture
def fake_catalog(monkeypatch):
    catalog = _FakeCatalog()
    catalog.searches = []

    async def _resolve(db):
        return catalog

    monkeypatch.setattr(jobs_router, "resolve_catalog", _resolve)
    return catalog


async def _token(client: AsyncClient, email: str | None = None) -> str:
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "email": email or random_email(),
            "password": "SecureP@ss1",
            "gdpr_consent": True,
        },
    )
    return response.json()["access_token"]


@pytest.mark.parametrize("path", ["/api/v1/jobs/search", "/api/v1/jobs/abc123"])
async def test_anonymous_request_is_rejected(client: AsyncClient, fake_catalog, path):
    response = await client.get(path)
    assert response.status_code == 401


async def test_authenticated_request_reaches_the_catalog(
    client: AsyncClient, fake_catalog
):
    headers = {"Authorization": f"Bearer {await _token(client)}"}

    search = await client.get("/api/v1/jobs/search", headers=headers)
    detail = await client.get("/api/v1/jobs/abc123", headers=headers)

    assert search.status_code == 200
    assert detail.status_code == 404


async def test_search_excludes_the_dismissals_of_the_linked_profile(
    client: AsyncClient, fake_catalog, db_session
):
    """#102: lo que el usuario descartó no vuelve por la búsqueda."""
    email = random_email()
    headers = {"Authorization": f"Bearer {await _token(client, email)}"}

    await client.get("/api/v1/jobs/search", headers=headers)
    assert fake_catalog.searches[-1].exclude_dismissed_for is None  # sin vínculo

    user_id = (
        await db_session.execute(select(User.id).where(User.email == email))
    ).scalar_one()
    profile = uuid.uuid4()
    await set_profile_link(db_session, user_id, profile, updated_by="tests")
    await db_session.commit()

    await client.get("/api/v1/jobs/search", headers=headers)
    assert fake_catalog.searches[-1].exclude_dismissed_for == profile
