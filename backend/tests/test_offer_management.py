"""#101-#107 en el BFF: búsqueda en el feed, descarte en lote, papelera y
filtros compartidos."""

import json
import uuid

import httpx
import pytest
from fastapi import HTTPException

from services.admission_filters import CoreAdmissionFilters
from services.matching import core_client
from services.matching.feedback import CoreFeedback
from tests.conftest import random_email
from tests.seeds import seeded  # noqa: F401
from tests.test_feed_version_cache import _Cliente, _matching, _paginas


@pytest.fixture(autouse=True)
def _caches_limpias():
    core_client._feed_cache.clear()
    core_client._facets_cache.clear()
    yield
    core_client._feed_cache.clear()
    core_client._facets_cache.clear()


def mock_factory(handler):
    return lambda: httpx.AsyncClient(
        base_url="http://core.test/v1", transport=httpx.MockTransport(handler)
    )


class _ClienteQueAnota(_Cliente):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.params = []

    async def get(self, url, params=None, headers=None):
        self.params.append(dict(params or {}))
        return await super().get(url, params=params, headers=headers)


async def test_search_goes_to_core_without_version_or_cache():
    """Una búsqueda no usa ni alimenta la caché por versión del feed entero."""
    cliente = _ClienteQueAnota(_paginas(2, 10, 20))
    m = _matching(cliente)
    pid = uuid.uuid4()

    items, total = await m._fetch_full_feed(pid, needed=1000, q="sales")
    await m._fetch_full_feed(pid, needed=1000, q="sales")

    assert (len(items), total) == (20, 20)
    assert cliente.peticiones_version == 0
    assert cliente.peticiones_pagina == 4, "la segunda búsqueda salió de caché"
    assert all(p.get("q") == "sales" for p in cliente.params)
    assert core_client._feed_cache == {}


async def test_search_facets_are_not_cached():
    seen = []
    payload = {
        "version": "v",
        "total": 1,
        "top_score": 50.0,
        "strong_count": 0,
        "watchlist_count": 0,
        "categories": [],
    }

    def handler(request):
        seen.append(dict(request.url.params))
        return httpx.Response(200, json=payload)

    m = _matching(None)
    m._client_factory = mock_factory(handler)
    pid = uuid.uuid4()
    assert (await m._fetch_facets(pid, q="sales"))["total"] == 1
    assert seen == [{"q": "sales"}]
    assert core_client._facets_cache == {}


async def test_page_cache_ignores_searches_and_trims_descriptions():
    """R-20: cada texto buscado dejaba en memoria hasta 500 ofertas con su
    descripción entera."""
    core_client._etag_cache.clear()
    body = _paginas(1, 1, 1)[0]
    body["items"][0]["vacancy"]["description"] = "x" * 5000

    def handler(request):
        if request.url.path.endswith("/version"):
            return httpx.Response(503)
        if request.headers.get("if-none-match"):
            return httpx.Response(304)
        return httpx.Response(200, json=body, headers={"etag": '"v1"'})

    m = _matching(None)
    m._client_factory = mock_factory(handler)
    pid = uuid.uuid4()
    for i in range(5):
        await m._fetch_full_feed(pid, needed=20, q=f"text {i}")
    assert core_client._etag_cache == {}

    first, _ = await m._fetch_full_feed(pid, needed=20)
    ((_, cached),) = core_client._etag_cache.values()
    assert len(cached["items"][0]["vacancy"]["description"]) == 500
    revalidated, _ = await m._fetch_full_feed(pid, needed=20)
    assert first == revalidated
    core_client._etag_cache.clear()


async def test_batch_dismiss_sends_one_request_and_maps_refs(seeded, db_session):  # noqa: F811
    user_id, fake, _ = seeded
    ok, refused = str(uuid.uuid4()), str(uuid.uuid4())
    unknown = "f" * 32
    posts = []
    core_client._feed_cache[str(fake.profile_id)] = ("v", [], 0)

    def handler(request):
        if request.url.path == "/v1/school-jobs":
            return httpx.Response(200, json={"items": [], "next_cursor": None})
        if request.url.path == "/v1/listing-references":
            return httpx.Response(404, json={})
        posts.append(json.loads(request.content))
        assert request.url.path == f"/v1/profiles/{fake.profile_id}/dismissals"
        assert request.headers["idempotency-key"]
        return httpx.Response(
            200,
            json={
                "profile_id": str(fake.profile_id),
                "action": "dismiss",
                "applied": [ok],
                "skipped": [refused],
            },
        )

    writer = CoreFeedback(db_session, client_factory=mock_factory(handler))
    result = await writer.dismissals(user_id, [ok, refused, unknown, ok], "dismiss")

    assert posts == [{"vacancy_ids": [ok, refused], "action": "dismiss"}]
    assert result == {"applied": [ok], "skipped": [unknown, refused]}
    assert str(fake.profile_id) not in core_client._feed_cache, "caché sin invalidar"


async def test_title_translation_maps_refs_and_invalidates(seeded, db_session):  # noqa: F811
    """Traducción a petición: un POST al core con las vacantes, respuesta por
    job_hash, y caché del feed invalidada (su versión no cubre `title_en`)."""
    user_id, fake, _ = seeded
    de, en = str(uuid.uuid4()), str(uuid.uuid4())
    unknown = "f" * 32
    posts = []
    core_client._feed_cache[str(fake.profile_id)] = ("v", [], 0)

    def handler(request):
        if request.url.path == "/v1/school-jobs":
            return httpx.Response(200, json={"items": [], "next_cursor": None})
        if request.url.path == "/v1/listing-references":
            return httpx.Response(404, json={})
        assert request.url.path == "/v1/title-translations"
        posts.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "translations": {de: "Teacher", en: None},
                "translated": 1,
                "stopped": None,
            },
        )

    writer = CoreFeedback(db_session, client_factory=mock_factory(handler))
    result = await writer.translate_titles(user_id, [de, en, unknown, de])

    assert posts == [{"vacancy_ids": [de, en]}]
    assert result == {"translations": {de: "Teacher", en: None}, "stopped": None}
    assert str(fake.profile_id) not in core_client._feed_cache, "caché sin invalidar"


async def test_title_translation_without_new_rows_keeps_the_cache(seeded, db_session):  # noqa: F811
    """Cuota agotada sin nada nuevo: no hay por qué tirar el recorrido."""
    user_id, fake, _ = seeded
    vid = str(uuid.uuid4())
    core_client._feed_cache[str(fake.profile_id)] = ("v", [], 0)

    def handler(request):
        return httpx.Response(
            200,
            json={
                "translations": {vid: None},
                "translated": 0,
                "stopped": "rate_limited",
            },
        )

    writer = CoreFeedback(db_session, client_factory=mock_factory(handler))
    result = await writer.translate_titles(user_id, [vid])
    assert result == {"translations": {vid: None}, "stopped": "rate_limited"}
    assert str(fake.profile_id) in core_client._feed_cache


async def test_trash_maps_vacancies_to_job_hashes(seeded, db_session):  # noqa: F811
    user_id, fake, _ = seeded
    vid = str(uuid.uuid4())

    def handler(request):
        assert request.url.path == f"/v1/profiles/{fake.profile_id}/dismissals"
        return httpx.Response(
            200,
            json={
                "undo_hours": 24,
                "items": [
                    {
                        "vacancy_id": vid,
                        "dismissed_at": "2026-12-10T10:00:00+00:00",
                        "title": "Sales Assistant",
                        "company": "ACME",
                        "source": "jobs_ch",
                    }
                ],
            },
        )

    trash = await CoreFeedback(db_session, client_factory=mock_factory(handler)).trash(
        user_id
    )
    assert trash["undo_hours"] == 24
    assert trash["items"][0]["job_hash"] == vid


async def test_shared_filters_need_an_enrolled_profile(seeded, db_session):  # noqa: F811
    user_id, fake, _ = seeded
    puts = []

    def handler(request):
        puts.append(json.loads(request.content))
        return httpx.Response(200, json={"added": 1, "removed": 0, "filters": []})

    filters = CoreAdmissionFilters(db_session, client_factory=mock_factory(handler))
    with pytest.raises(HTTPException) as refused:
        await filters.declare(uuid.uuid4(), ["assistant"])
    assert refused.value.status_code == 403 and puts == []

    assert (await filters.declare(user_id, ["assistant"]))["added"] == 1
    assert puts == [{"patterns": ["assistant"], "profile_id": str(fake.profile_id)}]


async def test_core_rejection_of_a_pattern_reaches_the_user(seeded, db_session):  # noqa: F811
    user_id, _, _ = seeded

    def handler(request):
        return httpx.Response(
            400, json={"code": "bad_request", "message": "patrón corto", "details": {}}
        )

    filters = CoreAdmissionFilters(db_session, client_factory=mock_factory(handler))
    with pytest.raises(HTTPException) as rejected:
        await filters.preview(user_id, "dev")
    assert rejected.value.status_code == 422
    assert rejected.value.detail == "patrón corto"


async def test_filters_and_preview_need_an_enrolled_profile(client):
    """Una cuenta sin vínculo no lee la lista global ni consulta el corpus."""
    alta = await client.post(
        "/api/v1/auth/register",
        json={
            "email": random_email(),
            "password": "SecureP@ss1",
            "gdpr_consent": True,
        },
    )
    headers = {"Authorization": f"Bearer {alta.json()['access_token']}"}
    base = "/api/v1/admission-filters"

    listed = await client.get(base, headers=headers)
    previewed = await client.post(
        f"{base}/preview", headers=headers, json={"pattern": "assistant"}
    )
    assert (listed.status_code, previewed.status_code) == (403, 403)


async def test_core_cap_on_the_list_reaches_the_user(seeded, db_session):  # noqa: F811
    """El 422 del core al declarar (tope de ofertas retiradas) no es un 5xx."""
    user_id, _, _ = seeded

    def handler(request):
        return httpx.Response(
            422,
            json={
                "code": "filter_too_broad",
                "message": "retiraría el 40 %",
                "details": {},
            },
        )

    filters = CoreAdmissionFilters(db_session, client_factory=mock_factory(handler))
    with pytest.raises(HTTPException) as rejected:
        await filters.declare(user_id, ["assistant"])
    assert rejected.value.status_code == 422
    assert rejected.value.detail == "retiraría el 40 %"
