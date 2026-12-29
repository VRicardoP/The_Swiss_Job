"""Tests for AI document generation endpoints (CV and cover letter)."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.user import User
from tests.conftest import random_email


_TEST_PASSWORD = "TestPass123!"
_MOCK_CV_CONTENT = "# Tailored CV\n\n## Professional Summary\nExperienced developer..."
_MOCK_CL_CONTENT = "# Cover Letter\n\nDear Hiring Manager,\n\nI am writing..."
_MOCK_GEMINI_CONTENT = "# CV (Gemini)\n\n## Profil\nErfahrener Entwickler..."


def _gemini_off() -> MagicMock:
    """GeminiService no configurado — fuerza el path de Groq."""
    m = MagicMock()
    m.is_available = False
    return m


def _gemini_on(content: str = _MOCK_GEMINI_CONTENT, error: Exception | None = None):
    """GeminiService disponible; devuelve `content` o lanza `error` (para fallback)."""
    m = MagicMock()
    m.is_available = True
    m.get_chat_response = AsyncMock(return_value=content, side_effect=error)
    return m


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def _register_and_get_token(client: AsyncClient) -> tuple[str, str]:
    email = random_email()
    resp = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": _TEST_PASSWORD, "gdpr_consent": True},
    )
    assert resp.status_code == 201
    return resp.json()["access_token"], email


async def _set_cv_text(db: AsyncSession, user_email: str) -> None:
    """Set CV text on user's profile for testing."""
    user = (await db.execute(select(User).where(User.email == user_email))).scalar_one()
    await db.refresh(user, ["profile"])
    user.profile.cv_text = (
        "Experienced Python developer with 5 years in backend development. "
        "Skills: Python, FastAPI, Django, PostgreSQL, Docker, Kubernetes."
    )
    user.profile.skills = ["Python", "FastAPI", "Django", "PostgreSQL", "Docker"]
    await db.commit()


# ---------------------------------------------------------------------------
# Auth & Validation
# ---------------------------------------------------------------------------


@pytest.mark.anyio
class TestDocumentValidation:
    async def test_generate_requires_auth(self, client: AsyncClient):
        resp = await client.post(
            "/api/v1/documents/generate",
            json={"job_hash": "x" * 32, "doc_type": "cv"},
        )
        assert resp.status_code == 401

    async def test_generate_requires_cv(
        self, client: AsyncClient, db_session: AsyncSession
    ):
        token, _ = await _register_and_get_token(client)
        job_hash = "d" * 32
        resp = await client.post(
            "/api/v1/documents/generate",
            headers=_auth(token),
            json={"job_hash": job_hash, "doc_type": "cv"},
        )
        assert resp.status_code in (400, 503)
        # 503 if no GROQ_API_KEY, 400 if no CV — both are valid guards

    async def test_generate_job_not_found(
        self, client: AsyncClient, db_session: AsyncSession
    ):
        token, email = await _register_and_get_token(client)
        await _set_cv_text(db_session, email)
        resp = await client.post(
            "/api/v1/documents/generate",
            headers=_auth(token),
            json={
                "job_hash": "nonexistent000000000000000000000",
                "doc_type": "cv",
            },
        )
        # May be 503 (no GROQ key) or 404 (job not found)
        assert resp.status_code in (404, 503)

    async def test_invalid_doc_type(
        self, client: AsyncClient, db_session: AsyncSession
    ):
        token, email = await _register_and_get_token(client)
        await _set_cv_text(db_session, email)
        job_hash = "d" * 32
        resp = await client.post(
            "/api/v1/documents/generate",
            headers=_auth(token),
            json={"job_hash": job_hash, "doc_type": "invalid"},
        )
        assert resp.status_code == 422

    async def test_invalid_language(
        self, client: AsyncClient, db_session: AsyncSession
    ):
        token, email = await _register_and_get_token(client)
        await _set_cv_text(db_session, email)
        job_hash = "d" * 32
        resp = await client.post(
            "/api/v1/documents/generate",
            headers=_auth(token),
            json={"job_hash": job_hash, "doc_type": "cv", "language": "xx"},
        )
        assert resp.status_code == 422
