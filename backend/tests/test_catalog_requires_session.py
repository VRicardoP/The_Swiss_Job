"""A-51: el catálogo del BFF exige sesión (decisión del propietario, 2026-12-09)."""

import pytest
from httpx import AsyncClient

import routers.jobs as jobs_router
from tests.conftest import random_email


class _FakeCatalog:
    async def search(self, params):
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
    async def _resolve(db):
        return _FakeCatalog()

    monkeypatch.setattr(jobs_router, "resolve_catalog", _resolve)


async def _token(client: AsyncClient) -> str:
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": random_email(), "password": "SecureP@ss1", "gdpr_consent": True},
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
