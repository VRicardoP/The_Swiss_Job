"""Tests for GDPR profile endpoints: export and delete-all."""

import uuid
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from models.jobhunt_profile_map import JobhuntProfileMap
from schemas.documents import DocumentPageResponse
from services.documents.core_client import CoreDocuments
from models.user import User
from tests.conftest import random_email


_TEST_PASSWORD = "TestPass123!"


async def register_and_get_token(client: AsyncClient) -> tuple[str, str, str]:
    """Helper: register a user and return (access_token, email, password)."""
    email = random_email()
    resp = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": _TEST_PASSWORD, "gdpr_consent": True},
    )
    assert resp.status_code == 201
    return resp.json()["access_token"], email, _TEST_PASSWORD


class TestProfileExport:
    async def test_export_returns_user_data(
        self, client: AsyncClient, db_session: AsyncSession, monkeypatch
    ):
        token, email, _pw = await register_and_get_token(client)
        uid = await db_session.scalar(select(User.id).where(User.email == email))
        db_session.add(JobhuntProfileMap(user_id=uid, core_profile_id=uuid.uuid4()))
        await db_session.commit()

        async def empty_page(self, user_id, cursor=None):
            return DocumentPageResponse(data=[])

        monkeypatch.setattr(CoreDocuments, "page", empty_page)
        resp = await client.get(
            "/api/v1/profile/export",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["email"] == email
        assert data["gdpr_consent"] is True
        assert "exported_at" in data
        assert data["profile"] is not None
        assert data["profile"]["skills"] == []

    async def test_export_requires_auth(self, client: AsyncClient):
        resp = await client.get("/api/v1/profile/export")
        assert resp.status_code == 401

    async def test_export_with_invalid_token(self, client: AsyncClient):
        resp = await client.get(
            "/api/v1/profile/export",
            headers={"Authorization": "Bearer invalid-token"},
        )
        assert resp.status_code == 401


class TestProfileDeleteAll:
    async def test_delete_removes_user(
        self, client: AsyncClient, db_session: AsyncSession
    ):
        token, email, password = await register_and_get_token(client)
        resp = await client.request(
            "DELETE",
            "/api/v1/profile/delete-all",
            headers={"Authorization": f"Bearer {token}"},
            json={"password": password},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["message"] == "Local account data deleted"
        assert data["erasure_scope"] == "local_live_database"
        assert data["backup_erasure"] == "not_confirmed"
        assert data["core_erasure"] == "not_linked"
        assert "deleted_at" in data

        # Verify user is gone from DB
        result = await db_session.execute(select(User).where(User.email == email))
        assert result.scalar_one_or_none() is None

    async def test_delete_cascades_profile(
        self, client: AsyncClient, db_session: AsyncSession
    ):
        token, _email, password = await register_and_get_token(client)

        # Get user_id before deletion
        me_resp = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {token}"},
        )
        user_id = me_resp.json()["id"]

        resp = await client.request(
            "DELETE",
            "/api/v1/profile/delete-all",
            headers={"Authorization": f"Bearer {token}"},
            json={"password": password},
        )
        assert resp.status_code == 200

        # Verify profile is also gone
        result = await db_session.execute(
            text("SELECT id FROM user_profiles WHERE user_id = :uid"),
            {"uid": user_id},
        )
        assert result.fetchone() is None

    async def test_delete_requires_auth(self, client: AsyncClient):
        resp = await client.delete("/api/v1/profile/delete-all")
        assert resp.status_code == 401

    async def test_delete_wrong_password(self, client: AsyncClient):
        token, _email, _password = await register_and_get_token(client)
        resp = await client.request(
            "DELETE",
            "/api/v1/profile/delete-all",
            headers={"Authorization": f"Bearer {token}"},
            json={"password": "WrongPassword!"},
        )
        assert resp.status_code == 403
        assert "Incorrect password" in resp.json()["detail"]

    async def test_delete_missing_password(self, client: AsyncClient):
        token, _email, _password = await register_and_get_token(client)
        resp = await client.delete(
            "/api/v1/profile/delete-all",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 422

    async def test_token_invalid_after_delete(self, client: AsyncClient):
        token, _email, password = await register_and_get_token(client)

        # Delete account
        resp = await client.request(
            "DELETE",
            "/api/v1/profile/delete-all",
            headers={"Authorization": f"Bearer {token}"},
            json={"password": password},
        )
        assert resp.status_code == 200

        # Old token should no longer work
        resp = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 401


async def test_cv_parse_error_does_not_leak_the_exception(client, monkeypatch, caplog):
    """R-23: el texto de la excepción del parser va al log, no al usuario."""
    from services.cv_parser import CVParser

    def broken(*_args):
        raise RuntimeError("detalle interno del parser")

    monkeypatch.setattr(CVParser, "extract_text", broken)
    token, _, _ = await register_and_get_token(client)
    resp = await client.post(
        "/api/v1/profile/cv",
        headers={"Authorization": f"Bearer {token}"},
        files={"file": ("cv.pdf", b"%PDF-1.4", "application/pdf")},
    )
    assert resp.status_code == 422
    assert "interno" not in resp.text
    assert "detalle interno del parser" in caplog.text
