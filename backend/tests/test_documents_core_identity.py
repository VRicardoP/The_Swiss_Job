"""A Core vacancy UUID must resolve without a local Job row."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import select

from models.job import Job
from routers.documents import _load_job
from services.catalog import CoreUnavailableError
from services.catalog.core_client import CoreCatalog


@pytest.mark.anyio
@pytest.mark.parametrize("outcome", ["ok", "missing", "unavailable"])
async def test_core_offer_resolves_without_local_job(db_session, monkeypatch, outcome):
    ref = str(uuid.uuid4())
    catalog = SimpleNamespace(get=AsyncMock())
    catalog.get.return_value = (
        SimpleNamespace(
            title="Core-only position",
            company="Core company",
            description="Core content",
            tags=["python"],
        )
        if outcome == "ok"
        else None
    )
    if outcome == "unavailable":
        catalog.get.side_effect = CoreUnavailableError("unavailable")
    monkeypatch.setattr(
        "routers.documents.resolve_catalog", AsyncMock(return_value=catalog)
    )

    if outcome == "ok":
        job = await _load_job(db_session, ref)
        assert job.title == "Core-only position"
    else:
        with pytest.raises(HTTPException) as error:
            await _load_job(db_session, ref)
        assert error.value.status_code == {"missing": 404, "unavailable": 503}[outcome]
    catalog.get.assert_awaited_once_with(ref)
    assert await db_session.scalar(select(Job).where(Job.hash == ref)) is None


@pytest.mark.parametrize(
    "ref", ["x" * 33, "x" * 36, "{00000000-0000-0000-0000-000000000001}"]
)
def test_document_reference_rejects_noncanonical_long_ids(ref):
    from pydantic import ValidationError

    from schemas.documents import GenerateDocumentRequest

    with pytest.raises(ValidationError):
        GenerateDocumentRequest(job_hash=ref, doc_type="cv")


@pytest.mark.anyio
async def test_school_reference_resolves_through_core(db_session, monkeypatch):
    """R-19: una oferta de colegio viaja con 32 hex y no está en `jobs`."""
    ref, vacancy_id = uuid.uuid4().hex, uuid.uuid4()

    def handler(request):
        if request.url.path == "/v1/listing-references":
            assert request.url.params["external_id"] == ref
            return httpx.Response(200, json={"vacancy_id": str(vacancy_id)})
        assert request.url.path == f"/v1/vacancies/{vacancy_id}"
        return httpx.Response(
            200, json={"id": str(vacancy_id), "title": "Primary Teacher"}
        )

    catalog = CoreCatalog(
        client_factory=lambda: httpx.AsyncClient(
            base_url="http://core.test/v1", transport=httpx.MockTransport(handler)
        )
    )
    monkeypatch.setattr(
        "routers.documents.resolve_catalog", AsyncMock(return_value=catalog)
    )
    assert (await _load_job(db_session, ref)).title == "Primary Teacher"
