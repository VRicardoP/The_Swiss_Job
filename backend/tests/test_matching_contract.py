"""CONTRACT TESTS de la capacidad MATCHING contra el feed del core.

`CoreMatching` se ejecuta contra un /v1 FAKE cuya forma replica el contrato
REAL del core (jobhunt_core/api/v1.py + api/schemas.py: MatchesPageDTO con
items {vacancy, evaluation, state}, keyset opaco, ETag de pagina con
If-None-Match -> 304, auth Bearer key_id.secret, 404 ErrorDTO). El backend
legacy no importa jobhunt_core (frontera estricta, plan §21), por eso el DTO
se replica aqui como dict.

A-21: el core es la UNICA autoridad del estado del usuario. Ya no hay overlay
local sobre `match_results` ni exclusion por accionabilidad: el feed se sirve
tal cual lo entrega el core, con la identidad de la vacante (UUID canonico).
La ESCALA de scores NO se compara (Fase A core = coseno): el contrato solo
exige la forma del breakdown.
"""

import hashlib
import json
import uuid

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from models.user import User
from routers.match import _to_match_response
from schemas.match import MatchResultResponse
from services.matching import (
    CoreMatching,
    CoreUnavailableError,
    clear_feed_cache,
    set_profile_link,
)
from services.matching.core_client import legacy_job_ref

# ---------------------------------------------------------------------------
# Juego de casos compartido
# ---------------------------------------------------------------------------

# Orden del feed: score_final DESC — la clave del dict NO define el orden.
CASES = {
    "python_zurich": {
        "title": "Python Developer",
        "company": "Acme Corp",
        "url": "https://example.com/job/python",
        "tags": ["python", "fastapi"],
        "description": "Build Python APIs with FastAPI and PostgreSQL",
        "score_final": 92.5,
        "similarity": 0.925,
    },
    "devops_remote": {
        "title": "DevOps Engineer",
        "company": "Beta AG",
        "url": "https://example.com/job/devops",
        "tags": [],
        "description": None,
        "score_final": 55.25,
        "similarity": 0.5525,
    },
    "sales_geneva": {
        "title": "Sales Manager",
        "company": "Gamma SA",
        "url": "https://example.com/job/sales",
        "tags": ["sales"],
        "description": "Sell things",
        "score_final": 70.0,
        "similarity": 0.7,
    },
}

# Orden del feed servido (score DESC). El core ya excluye el feedback negativo.
VISIBLE_ORDER = ["python_zurich", "sales_geneva", "devops_remote"]

# Identidades: MD5 legacy en el primary_listing `legacy:*` y UUID de la
# vacante, que es la identidad que el BFF sirve.
CASE_HASHES = {n: hashlib.md5(n.encode()).hexdigest() for n in CASES}
CASE_VACANCY_IDS = {n: str(uuid.uuid5(uuid.NAMESPACE_URL, f"vac:{n}")) for n in CASES}

LEGACY_SOURCE = "test_source"
TEST_CONSUMER_KEY = "testkid.testsecret"
FAKE_PAGE_SIZE = 2  # fuerza paginacion keyset real en el fake


@pytest.fixture(autouse=True)
def _clean_seam_caches():
    """Las caches de routing y de paginas del feed son de proceso: sin esto
    un test podria leer el modo o la pagina de otro test."""
    clear_feed_cache()
    yield
    clear_feed_cache()


# ---------------------------------------------------------------------------
# Semilla: usuario local (el vinculo de identidad lo exige)
# ---------------------------------------------------------------------------


async def seed_user(db: AsyncSession) -> uuid.UUID:
    user = User(
        email=f"contract-{uuid.uuid4().hex[:8]}@example.com",
        hashed_password="x",
        gdpr_consent=True,
    )
    db.add(user)
    await db.commit()
    return user.id


# ---------------------------------------------------------------------------
# /v1 fake fiel al contrato del feed (MatchesPageDTO + keyset + ETag + auth)
# ---------------------------------------------------------------------------


def _vacancy_dto(name: str, legacy: bool = True) -> dict:
    case = CASES[name]
    primary = {
        "source": f"legacy:{LEGACY_SOURCE}" if legacy else "partner_feed",
        "external_id": CASE_HASHES[name] if legacy else f"ext-{name}",
        "url": case["url"],
        "apply_url": None,
        "first_seen_at": "2026-07-01T08:00:00Z",
        "last_seen_at": "2026-07-20T08:00:00Z",
    }
    return {
        "id": CASE_VACANCY_IDS[name],
        "title": case["title"],
        "company": case["company"],
        "description": case["description"],
        "salary": None,
        "tags": case["tags"],
        "location": None,
        "remote": None,
        "primary_listing": primary,
        "listings": [
            {"source": primary["source"], "url": case["url"], "apply_url": None}
        ],
        "translations": [],
    }


def _match_dto(name: str, legacy: bool = True) -> dict:
    case = CASES[name]
    return {
        "vacancy": _vacancy_dto(name, legacy=legacy),
        "evaluation": {
            "eval_key": f"eval-{name}",
            "model": {"name": "e5-small-v2", "version": "1"},
            "policy": {"name": "cosine", "prompt_version": "0"},
            "score_final": case["score_final"],
            "scores": {"similarity": case["similarity"]},
            "explanation": None,
            "matching_skills": None,
            "missing_skills": None,
        },
        # Estado del CORE: la autoridad del feedback (A-21).
        "state": {"saved": False, "dismissed": False, "feedback": None, "notes": None},
    }


class FakeFeed:
    """Servidor /v1 fake del feed: keyset por indice, ETag por pagina."""

    def __init__(self, profile_id: uuid.UUID, items: list[dict]):
        self.profile_id = profile_id
        self.items = items
        self.requests: list[httpx.Request] = []
        self.hits_304 = 0
        # El core real sólo cuenta en la primera página; `omit_total` simula un
        # core anterior al campo, para probar el camino de respaldo.
        self.omit_total = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        auth = request.headers.get("authorization", "")
        if auth != f"Bearer {TEST_CONSUMER_KEY}":
            return httpx.Response(
                401,
                json={
                    "code": "unauthorized",
                    "message": "credencial invalida",
                    "details": {},
                },
            )
        expected = f"/v1/profiles/{self.profile_id}/matches"
        if request.url.path != expected:
            return httpx.Response(
                404,
                json={
                    "code": "not_found",
                    "message": "perfil no encontrado",
                    "details": {},
                },
            )
        start = int(request.url.params.get("cursor", "0"))
        page = self.items[start : start + FAKE_PAGE_SIZE]
        next_cursor = (
            str(start + FAKE_PAGE_SIZE)
            if start + FAKE_PAGE_SIZE < len(self.items)
            else None
        )
        body = {"items": page, "next_cursor": next_cursor}
        if start == 0 and not self.omit_total:
            body["total"] = len(self.items)
        etag = (
            '"'
            + hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:32]
            + '"'
        )
        if request.headers.get("if-none-match") == etag:
            self.hits_304 += 1
            return httpx.Response(304, headers={"ETag": etag})
        return httpx.Response(200, json=body, headers={"ETag": etag})

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


def make_core_matching(
    db: AsyncSession,
    transport: httpx.MockTransport,
    bearer: str = TEST_CONSUMER_KEY,
) -> CoreMatching:
    def factory() -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url="http://core-api:8000/v1",
            headers={"Authorization": f"Bearer {bearer}"},
            timeout=1.0,
            transport=transport,
        )

    return CoreMatching(db, client_factory=factory)


@pytest.fixture
async def seeded(db_session):
    """Usuario + vinculo de identidad + feed fake del core.

    Devuelve (user_id, matchings, fake) con `matchings` = dict impl -> puerto.
    """
    user_id = await seed_user(db_session)
    core_profile_id = uuid.uuid4()
    await set_profile_link(db_session, user_id, core_profile_id, updated_by="tests")
    ordered = sorted(CASES, key=lambda n: CASES[n]["score_final"], reverse=True)
    fake = FakeFeed(core_profile_id, [_match_dto(n) for n in ordered])
    matchings = {
        "core": make_core_matching(db_session, fake.transport()),
    }
    return user_id, matchings, fake


# ---------------------------------------------------------------------------
# results(): mismo juego de casos contra ambas implementaciones
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("impl", ["core"])
async def test_results_shape_maps_to_match_result_response(seeded, impl):
    """FORMA: los items pasan por el mapeo REAL del router
    (_to_match_response) y validan como MatchResultResponse."""
    user_id, matchings, _ = seeded
    items, total = await matchings[impl].results(user_id)
    assert total == len(VISIBLE_ORDER)
    for item in items:
        resp = _to_match_response(item)
        assert isinstance(resp, MatchResultResponse)
        assert resp.job_hash in CASE_VACANCY_IDS.values()


@pytest.mark.parametrize("impl", ["core"])
async def test_results_pagination_slice(seeded, impl):
    """limit/offset con total EXACTO."""
    user_id, matchings, _ = seeded
    items, total = await matchings[impl].results(user_id, limit=1, offset=1)
    assert total == len(VISIBLE_ORDER)
    assert [i["match"].job_hash for i in items] == [CASE_VACANCY_IDS[VISIBLE_ORDER[1]]]


async def test_core_walks_keyset_pages_and_preserves_order(seeded):
    """El cliente sigue next_cursor hasta agotar el feed (fake pagina de a
    FAKE_PAGE_SIZE aunque se pida mas) y conserva el orden score DESC.

    Se cuentan las peticiones de PAGINA: desde 2026-09-23 el cliente pregunta
    ademas la version del feed cuando va a recorrerlo entero, para poder
    reutilizar el recorrido anterior si nada cambio (tests/test_feed_version_cache.py).
    Esa consulta no es una pagina y no altera lo que esta prueba afirma."""
    user_id, matchings, fake = seeded
    items, _ = await matchings["core"].results(user_id)
    paginas = [r for r in fake.requests if not r.url.path.endswith("/version")]
    assert len(paginas) == 2  # ceil(3 casos / 2 por pagina)
    scores = [i["match"].score_final for i in items]
    assert scores == sorted(scores, reverse=True)


async def test_core_category_feed_uses_server_filter_and_bounded_pages(seeded):
    user_id, matchings, fake = seeded
    items, total = await matchings["core"].results(user_id, category="A")

    assert total == len(VISIBLE_ORDER)
    assert len(items) == len(VISIBLE_ORDER)
    pages = [request for request in fake.requests if "/matches" in request.url.path]
    assert pages
    assert all(request.url.params["category"] == "A" for request in pages)
    assert all(request.url.params["limit"] == "50" for request in pages)


async def test_core_category_feed_expands_pages_for_deep_windows(seeded):
    user_id, matchings, fake = seeded
    await matchings["core"].results(user_id, limit=3000, category="A")

    pages = [request for request in fake.requests if "/matches" in request.url.path]
    assert pages
    assert all(request.url.params["limit"] == "500" for request in pages)


async def test_core_facets_validates_the_strict_contract(db_session):
    user_id = await seed_user(db_session)
    core_profile_id = uuid.uuid4()
    await set_profile_link(db_session, user_id, core_profile_id)
    payload = {
        "version": "facet-v1",
        "total": 3,
        "top_score": 92.5,
        "strong_count": 2,
        "watchlist_count": 1,
        "categories": [
            {
                "id": "A",
                "label": "Content & Communications",
                "short_label": "Content",
                "count": 3,
            }
        ],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith(f"/{core_profile_id}/matches/facets")
        return httpx.Response(200, json=payload)

    core = make_core_matching(db_session, httpx.MockTransport(handler))
    assert await core.facets(user_id) == payload
    # The user-facing second read is served by the bounded warmed cache.
    assert await core.facets(user_id) == payload


@pytest.mark.parametrize("broken", [False, True])
async def test_core_facets_ignore_unknown_fields_but_not_broken_known_ones(
    db_session, broken
):
    """D6: a field added by a newer core is dropped, not a reason to send the
    UI down the 3,000-row fallback. A known field that breaks its contract
    still fails closed."""
    from services.matching.core_client import CoreUnavailableError, _facets_cache

    user_id = await seed_user(db_session)
    core_profile_id = uuid.uuid4()
    await set_profile_link(db_session, user_id, core_profile_id)
    known = {
        "version": "facet-v1",
        "total": 3,
        "top_score": 92.5,
        "strong_count": 2,
        "watchlist_count": 1,
        "categories": [
            {"id": "A", "label": "Content", "short_label": "Content", "count": 3}
        ],
    }
    sent = {
        **known,
        "new_top_level": {"x": 1},
        "categories": [{**known["categories"][0], "new_per_category": True}],
    }
    if broken:
        sent["strong_count"] = -1

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=sent)

    _facets_cache.clear()
    core = make_core_matching(db_session, httpx.MockTransport(handler))
    if broken:
        with pytest.raises(CoreUnavailableError):
            await core.facets(user_id)
    else:
        assert await core.facets(user_id) == known


async def test_recent_warmed_feed_serves_category_without_core_roundtrip(
    seeded, monkeypatch
):
    user_id, matchings, fake = seeded
    core = matchings["core"]
    pid = str(fake.profile_id)
    items = fake.items
    for index, item in enumerate(items):
        item["vacancy"]["job_category"] = "A" if index == 0 else "otros"
    from services.matching import core_client

    core_client._feed_cache[pid] = ("v1", items, len(items))
    core_client._feed_verified_at[pid] = core_client.time.monotonic()

    results, total = await core.results(user_id, category="A")

    assert total == 1
    assert len(results) == 1
    assert results[0]["job"].category == "A"
    assert fake.requests == []


async def test_core_etag_second_pass_uses_304(seeded, db_session):
    """Paginacion con ETag REAL: la segunda pasada manda If-None-Match, el
    fake responde 304 sin cuerpo y el resultado es identico."""
    user_id, matchings, fake = seeded
    first, first_total = await matchings["core"].results(user_id)
    # Nueva instancia (nueva peticion HTTP): la cache de paginas es global.
    again = make_core_matching(db_session, fake.transport())
    second, second_total = await again.results(user_id)
    assert fake.hits_304 == 2  # ambas paginas revalidadas sin cuerpo
    assert first_total == second_total
    assert [i["match"].job_hash for i in first] == [i["match"].job_hash for i in second]


def _orphan_dto(orphan_hash: str, eval_key: str) -> dict:
    """Item del feed core con identidad legacy AJENA a todo match_result."""
    extra = _match_dto("devops_remote")
    extra["vacancy"]["id"] = str(uuid.uuid4())
    extra["vacancy"]["primary_listing"]["external_id"] = orphan_hash
    extra["evaluation"]["eval_key"] = eval_key
    return extra


async def test_core_item_uses_model_defaults_for_local_state(db_session):
    """Item del feed core: estado de candidatura con los defaults del modelo
    legacy (status 'detected'), feedback del core e id deterministico."""
    user_id = await seed_user(db_session)
    core_profile_id = uuid.uuid4()
    await set_profile_link(db_session, user_id, core_profile_id)
    dto = _orphan_dto("a" * 32, "eval-orphan")
    fake = FakeFeed(core_profile_id, [dto])
    core = make_core_matching(db_session, fake.transport())
    items, total = await core.results(user_id)
    assert total == 1
    match = items[0]["match"]
    assert match.job_hash == dto["vacancy"]["id"]
    assert match.feedback is None
    assert match.application_status == "detected"
    assert match.id == uuid.uuid5(uuid.NAMESPACE_URL, "jobhunt-core-eval:eval-orphan")


async def test_core_native_vacancy_is_served_with_canonical_uuid(db_session):
    """Vacante SIN listing legacy (core-nativa): se sirve (A-21 retiro la
    exclusion por accionabilidad) con su UUID CANONICO como identidad
    (leccion del MD5: jamas una forma ambigua de 32 hex)."""
    user_id = await seed_user(db_session)
    core_profile_id = uuid.uuid4()
    await set_profile_link(db_session, user_id, core_profile_id)
    dto = _match_dto("devops_remote", legacy=False)
    ref, is_legacy = legacy_job_ref(dto["vacancy"])
    assert not is_legacy
    assert ref == CASE_VACANCY_IDS["devops_remote"]
    assert str(uuid.UUID(ref)) == ref  # canonica, con guiones
    fake = FakeFeed(core_profile_id, [dto])
    core = make_core_matching(db_session, fake.transport())
    items, total = await core.results(user_id)
    assert total == 1
    assert items[0]["match"].job_hash == ref


async def test_core_strips_shadow_source_prefix(seeded):
    """La fuente sombra `legacy:<source>` se presenta como la ORIGINAL."""
    user_id, matchings, _ = seeded
    items, _ = await matchings["core"].results(user_id)
    assert {i["job"].source for i in items} == {LEGACY_SOURCE}


# ---------------------------------------------------------------------------
# Contrato de identidad, auth y fallo del cliente core
# ---------------------------------------------------------------------------


async def test_core_unlinked_user_makes_no_request(db_session):
    """Sin vinculo en jobhunt_profile_map: CoreUnavailableError y CERO
    peticiones (el transporte falla el test si recibe alguna)."""

    def fail_on_any_request(request: httpx.Request) -> httpx.Response:
        pytest.fail(f"peticion emitida sin vinculo de identidad: {request.url}")

    user_id = await seed_user(db_session)
    core = make_core_matching(db_session, httpx.MockTransport(fail_on_any_request))
    with pytest.raises(CoreUnavailableError):
        await core.results(user_id)


async def test_core_without_configured_credential_makes_no_request(
    db_session, monkeypatch
):
    """Con vinculo pero sin CORE_CONSUMER_KEY: ni una peticion (factory
    por defecto de produccion)."""
    user_id = await seed_user(db_session)
    await set_profile_link(db_session, user_id, uuid.uuid4())
    monkeypatch.setattr(settings, "CORE_CONSUMER_KEY", "")
    core = CoreMatching(db_session)  # factory por defecto (produccion)
    with pytest.raises(CoreUnavailableError):
        await core.results(user_id)


async def test_core_rejects_bad_credential_as_unavailable(seeded, db_session):
    user_id, _, fake = seeded
    core = make_core_matching(
        db_session, fake.transport(), bearer="wrongkid.wrongsecret"
    )
    with pytest.raises(CoreUnavailableError):
        await core.results(user_id)


async def test_core_stale_profile_link_404_is_unavailable(db_session):
    """Vinculo apuntando a un perfil que el core no reconoce para este
    consumer (404 indistinguible del contrato): configuracion, no datos."""
    user_id = await seed_user(db_session)
    await set_profile_link(db_session, user_id, uuid.uuid4())
    # El fake solo conoce OTRO perfil => responde 404 para el vinculado.
    fake = FakeFeed(uuid.uuid4(), [])
    core = make_core_matching(db_session, fake.transport())
    with pytest.raises(CoreUnavailableError):
        await core.results(user_id)


async def test_core_down_raises_unavailable(db_session):
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    user_id = await seed_user(db_session)
    await set_profile_link(db_session, user_id, uuid.uuid4())
    core = make_core_matching(db_session, httpx.MockTransport(refuse))
    with pytest.raises(CoreUnavailableError):
        await core.results(user_id)


async def test_core_repeated_cursor_hits_loop_guard(db_session):
    """Un feed anomalo que repite cursor no cuelga el BFF: cota anti-bucle."""
    user_id = await seed_user(db_session)
    core_profile_id = uuid.uuid4()
    await set_profile_link(db_session, user_id, core_profile_id)

    def looping(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": [], "next_cursor": "LOOP"})

    core = make_core_matching(db_session, httpx.MockTransport(looping))
    with pytest.raises(CoreUnavailableError, match="cursor repetido"):
        await core.results(user_id)


# ---------------------------------------------------------------------------
# Routing: la costura resuelve la implementacion por perfil
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Canary core_read: fallback funcional + severidades separadas
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Router: la costura llega a HTTP con las semanticas de la matriz de escritor
# ---------------------------------------------------------------------------


async def _register(client) -> tuple[uuid.UUID, dict]:
    email = f"seam-{uuid.uuid4().hex[:8]}@example.com"
    resp = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "TestPass123!", "gdpr_consent": True},
    )
    assert resp.status_code == 201
    headers = {"Authorization": f"Bearer {resp.json()['access_token']}"}
    me = await client.get("/api/v1/auth/me", headers=headers)
    return uuid.UUID(me.json()["id"]), headers


# ---------------------------------------------------------------------------
# Alias legacy NO-primary (P2 rev. externa): el MD5 accionable se conserva
# ---------------------------------------------------------------------------


def test_legacy_job_refs_deterministic_order():
    """Resolucion DETERMINISTA: primary legacy primero; despues el resto de
    listings `legacy:*` ordenados por (source, external_id), sin duplicados."""
    from services.matching.core_client import legacy_job_refs

    dto = _match_dto("python_zurich")["vacancy"]  # primary legacy
    dto["listings"] = [
        {
            "source": "legacy:zzz",
            "external_id": "b" * 32,
            "url": "u",
            "apply_url": None,
        },
        {
            "source": "legacy:aaa",
            "external_id": "a" * 32,
            "url": "u",
            "apply_url": None,
        },
        {"source": "partner_feed", "external_id": "ext", "url": "u", "apply_url": None},
        # duplicado del primary: no debe repetirse
        {
            "source": f"legacy:{LEGACY_SOURCE}",
            "external_id": CASE_HASHES["python_zurich"],
            "url": "u",
            "apply_url": None,
        },
    ]
    refs = legacy_job_refs(dto)
    assert [r for r, _s in refs] == [
        CASE_HASHES["python_zurich"],  # primary legacy manda
        "a" * 32,  # despues orden (source, external_id)
        "b" * 32,
    ]


# ---------------------------------------------------------------------------
# Payloads invalidos en un 200 (P2 rev. externa): CoreUnavailableError
# ---------------------------------------------------------------------------


async def _linked_user(db_session) -> uuid.UUID:
    user_id = await seed_user(db_session)
    await set_profile_link(db_session, user_id, uuid.uuid4())
    return user_id


async def test_core_invalid_json_200_is_unavailable(db_session):
    """200 con JSON ilegible en el feed => CoreUnavailableError (fallback
    real en core_read), nunca un JSONDecodeError => 500."""
    user_id = await _linked_user(db_session)

    def garbled(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=b"<html>oops", headers={"content-type": "application/json"}
        )

    core = make_core_matching(db_session, httpx.MockTransport(garbled))
    with pytest.raises(CoreUnavailableError, match="JSON invalido"):
        await core.results(user_id)


@pytest.mark.parametrize(
    "body,pattern",
    [
        ([1, 2, 3], "no-objeto"),  # MatchesPageDTO no es una lista
        ({"items": {"x": 1}}, "no-lista"),  # items no es lista
        ({"items": [{"inesperado": True}]}, "payload invalido"),  # sin vacancy
        ({"items": [None]}, "payload invalido"),  # item nulo
    ],
)
async def test_core_incompatible_schema_200_is_unavailable(db_session, body, pattern):
    user_id = await _linked_user(db_session)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    core = make_core_matching(db_session, httpx.MockTransport(handler))
    with pytest.raises(CoreUnavailableError, match=pattern):
        await core.results(user_id)


async def test_core_item_with_missing_evaluation_is_unavailable(db_session):
    """Vacancy bien formada y accionable pero SIN evaluation: forma
    incompatible con MatchDTO => indisponibilidad, no un KeyError => 500."""
    user_id = await seed_user(db_session)
    core_profile_id = uuid.uuid4()
    await set_profile_link(db_session, user_id, core_profile_id)
    dto = _match_dto("python_zurich")
    del dto["evaluation"]
    fake = FakeFeed(core_profile_id, [dto])
    core = make_core_matching(db_session, fake.transport())
    with pytest.raises(CoreUnavailableError, match="payload invalido"):
        await core.results(user_id)


async def test_core_non_str_next_cursor_is_unavailable(db_session):
    """Repro EXACTO del revisor (P2): {"items": [], "next_cursor": []} en un
    200 => CoreUnavailableError (fallback real) — antes el TypeError
    (unhashable) del guard de cursores escapaba FUERA del fallback."""
    user_id = await _linked_user(db_session)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": [], "next_cursor": []})

    core = make_core_matching(db_session, httpx.MockTransport(handler))
    with pytest.raises(CoreUnavailableError, match="payload invalido"):
        await core.results(user_id)


@pytest.mark.parametrize(
    "section,field,value",
    [
        ("evaluation", "matching_skills", "python"),  # skills no-lista
        ("vacancy", "tags", "python"),  # tags no-lista
        ("evaluation", "score_final", float("nan")),  # numero no finito
    ],
    ids=["matching_skills_no_lista", "tags_no_lista", "score_no_finito"],
)
async def test_core_broken_item_types_are_unavailable(
    db_session, section, field, value
):
    """Tipos rotos en un item de un 200 (skills/tags no-lista, score no
    finito): el DTO privado los detecta ANTES de construir vistas =>
    CoreUnavailableError, nunca el response model reventando FUERA del
    fallback (P2)."""
    user_id = await seed_user(db_session)
    await set_profile_link(db_session, user_id, uuid.uuid4())
    dto = _match_dto("python_zurich")
    dto[section][field] = value
    # json.dumps de stdlib (allow_nan=True) SI emite `NaN` como lo haria un
    # core roto; el json= de httpx lo rechazaria (allow_nan=False).
    body = json.dumps({"items": [dto], "next_cursor": None})

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=body.encode(), headers={"content-type": "application/json"}
        )

    core = make_core_matching(db_session, httpx.MockTransport(handler))
    with pytest.raises(CoreUnavailableError, match="payload invalido"):
        await core.results(user_id)


def test_no_queda_endpoint_de_analisis_interactivo():
    """F6: el matching lo recalcula el core; `POST /match/analyze` sólo
    devolvía 409 y su botón engañaba al usuario. Se retiró entero."""
    from routers.match import router

    assert not [r.path for r in router.routes if r.path.endswith("/analyze")]
