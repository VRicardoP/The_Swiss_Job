"""Tests de caracterización para PatternAnalysisService.

Dos bloques:
- Funciones puras de tokenización/n-gramas (_tokenize, _ngrams, _extract_ngrams).
- analyze_and_generate con el contexto del core simulado (umbral mínimo y
  generación de una sugerencia cuando varios rechazados comparten un patrón).
  El recuento y la autoridad del core se prueban en test_pattern_core_authority.
"""

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from services.matching.feedback import CoreFeedback
from services.pattern_analysis_service import (
    PatternAnalysisService,
    _extract_ngrams,
    _ngrams,
    _tokenize,
)
from tests.conftest import random_email

_PW = "TestPass123!"


# ---------------------------------------------------------------------------
# Funciones puras
# ---------------------------------------------------------------------------


class TestTokenize:
    def test_lowercases_and_filters_stopwords(self):
        assert _tokenize("Der Primary Teacher") == ["primary", "teacher"]

    def test_removes_parenthesised_gender_markers(self):
        assert _tokenize("Lehrer (m/w)") == ["lehrer"]

    def test_removes_percentages(self):
        assert _tokenize("Teacher 80-100%") == ["teacher"]
        assert _tokenize("Editor 100%") == ["editor"]

    def test_drops_single_char_tokens(self):
        assert _tokenize("a x Teacher") == ["teacher"]

    def test_empty_when_all_stopwords(self):
        assert _tokenize("der die das und") == []


class TestNgrams:
    def test_unigrams(self):
        assert _ngrams(["a", "b", "c"], 1) == ["a", "b", "c"]

    def test_bigrams(self):
        assert _ngrams(["a", "b", "c"], 2) == ["a b", "b c"]

    def test_ngram_longer_than_tokens_is_empty(self):
        assert _ngrams(["a"], 2) == []

    def test_extract_produces_1_2_3_grams(self):
        grams = _extract_ngrams(["primary teacher"])
        assert "primary" in grams
        assert "teacher" in grams
        assert "primary teacher" in grams


# ---------------------------------------------------------------------------
# Métodos con DB
# ---------------------------------------------------------------------------


async def _register(client: AsyncClient) -> uuid.UUID:
    resp = await client.post(
        "/api/v1/auth/register",
        json={"email": random_email(), "password": _PW, "gdpr_consent": True},
    )
    assert resp.status_code == 201
    token = resp.json()["access_token"]
    me = await client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}
    )
    return uuid.UUID(me.json()["id"])


def _core_context(monkeypatch, titles_and_feedback) -> None:
    """El analizador lee el feedback del core (A-21: no hay rama local)."""

    async def context(self, user_id):
        return [
            {"title": title, "company": "C", "tags": [], "feedback": feedback}
            for title, feedback in titles_and_feedback
        ]

    monkeypatch.setattr(CoreFeedback, "context", context)


@pytest.mark.anyio
class TestAnalyzeAndGenerate:
    async def test_returns_zero_below_min_rejected(
        self, client: AsyncClient, db_session: AsyncSession, monkeypatch
    ):
        user_id = await _register(client)
        _core_context(monkeypatch, [("Teacher A", "dismissed")])

        generated = await PatternAnalysisService(db_session).analyze_and_generate(
            user_id, min_rejected=2
        )
        assert generated == 0

    async def test_generates_suggestion_for_shared_pattern(
        self, client: AsyncClient, db_session: AsyncSession, monkeypatch
    ):
        user_id = await _register(client)
        # 3 rechazados que comparten "teacher" → tasa de rechazo 100%
        _core_context(
            monkeypatch, [(f"Primary Teacher {i}", "dismissed") for i in range(3)]
        )

        generated = await PatternAnalysisService(db_session).analyze_and_generate(
            user_id, min_rejected=2
        )
        assert generated >= 1
