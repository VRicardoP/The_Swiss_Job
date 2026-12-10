"""API /v1 read-only multi-tenant (A-09) contra Postgres real.

DoD: matriz ruta→scope (403 sin scope) · ownership por tenant (404 cross,
indistinguible de ausente) · corpus GLOBAL para vacancies · DTOs §2 · ETag/304
· cursor keyset opaco · CONTRACT TESTS NEGATIVOS cross-consumer obligatorios.
Ejecutar vía core-migrate.
"""

import asyncio
import datetime
import json
import os
import uuid

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from jobhunt_core import credentials, erasure, matching, profiles
from jobhunt_core.api.v1 import MAX_PAGE_LIMIT
from jobhunt_core.config import settings
from jobhunt_core.tests import dbcleanup
from jobhunt_core.tests import test_integration_matching as tim

pytestmark = pytest.mark.skipif(
    not os.getenv("CORE_ADMIN_DATABASE_URL"),
    reason="requiere BD (ejecutar vía core-migrate)",
)

ALL_SCOPES = ["vacancies:read", "profiles:read", "matches:read"]


@pytest.fixture()
def db():
    engine = create_async_engine(settings.CORE_DATABASE_URL, poolclass=sa.pool.NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    created = {
        "sources": [],
        "scopes": [],
        "models": [],
        "consumers": [],
        "policies": [],
        "extra_vacs": [],
        "runs": [],
    }
    yield factory, created

    async def cleanup():
        async with factory() as s:
            await dbcleanup.purge_consumer_graph(s, created["consumers"])
            await dbcleanup.purge_runs(s, created["runs"])
            await dbcleanup.purge_source_graph(s, created["sources"], created["scopes"])
            # Winners de merged_into: DESPUÉS del grafo (las vacantes de fuente
            # que los referencian deben caer antes).
            if created["extra_vacs"]:
                await s.execute(
                    sa.text("DELETE FROM vacancies WHERE id = ANY(:v)"),
                    {"v": created["extra_vacs"]},
                )
            await dbcleanup.purge_policies(s, created["policies"])
            for mid in created["models"]:
                await dbcleanup.purge_model(s, mid)
            await s.commit()
        await engine.dispose()

    asyncio.run(cleanup())


def _api(
    factory,
    url,
    token=None,
    headers=None,
    method="GET",
    json_body=None,
    content=None,
):
    """Petición contra la app real (ASGITransport) con la sesión inyectada.

    `content` manda el cuerpo CRUDO: httpx serializa `json=` con
    `allow_nan=False`, así que los literales NO estándar `NaN`/`Infinity`
    —que el `json.loads` de la stdlib con el que Starlette decodifica SÍ
    acepta— solo se pueden enviar por esta vía (G7-P3-1)."""

    async def go():
        from httpx import ASGITransport, AsyncClient

        from jobhunt_core.api import deps
        from jobhunt_core.api.main import app

        async def override_session():
            async with factory() as s:
                yield s

        app.dependency_overrides[deps.get_session] = override_session
        try:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                h = dict(headers or {})
                if token is not None:
                    h["Authorization"] = f"Bearer {token}"
                kw = {}
                if json_body is not None:
                    kw["json"] = json_body
                elif content is not None:
                    kw["content"] = content
                    h.setdefault("Content-Type", "application/json")
                return await client.request(method, url, headers=h, **kw)
        finally:
            app.dependency_overrides.clear()

    return asyncio.run(go())


def _issue(factory, created, consumer_name, scopes, expires_at=None):
    async def go():
        async with factory() as s:
            cid = await profiles.ensure_consumer(s, consumer_name)
            if cid not in created["consumers"]:
                created["consumers"].append(cid)
            key_id, secret = await credentials.create_credential(
                s, cid, scopes, expires_at=expires_at
            )
            await s.commit()
            return cid, key_id, f"{key_id}.{secret}"

    return asyncio.run(go())


def _seed_matches(factory, created, titles=("backend python", "data eng")):
    """Ofertas + perfil + evaluación (helpers de A-08) → (pid, vacs, token)."""
    pid, mid, polid, vacs = tim._setup(factory, created, list(titles))
    tim._evaluate(factory, pid, mid, polid)
    _cid, _kid, token = _issue(factory, created, "tenant-match", ALL_SCOPES)
    return pid, vacs, token


def _seed_catalog(factory, created, n=3):
    """n vacantes ACTIVAS presentables con un TOKEN único en el title: el feed
    /v1/vacancies es GLOBAL, así que `q=token` aísla el conjunto del test del
    ruido del corpus compartido (la BD de la suite). Devuelve (token, {título:
    vid}, token_de_auth con ALL_SCOPES)."""
    token = "capir" + uuid.uuid4().hex[:8]
    titles = tuple(f"{token}v{i}" for i in range(n))
    _pid, vacs, auth = _seed_matches(factory, created, titles=titles)
    return token, vacs, auth


def test_auth_negative_catalog(db):
    """Contract tests NEGATIVOS de credencial: cualquier causa → 401 con la
    forma {code, message, details}, sin distinguir motivo."""
    factory, created = db
    _cid, key_id, token = _issue(factory, created, "tenant-a", ALL_SCOPES)
    url = f"/v1/vacancies/{uuid.uuid4()}"

    for bad_token, desc in (
        (None, "sin cabecera"),
        ("basura-sin-punto", "formato inválido"),
        (f"{key_id}.secreto-equivocado", "secreto malo"),
        (f"{'0' * 16}.{'x' * 43}", "key_id inexistente"),
    ):
        r = _api(factory, url, token=bad_token)
        assert r.status_code == 401, desc
        body = r.json()
        assert (
            body["code"] == "unauthorized" and "message" in body and "details" in body
        )

    # Revocada y caducada → mismo 401.
    async def revoke():
        async with factory() as s:
            await credentials.revoke_credential(s, key_id)
            await s.commit()

    asyncio.run(revoke())
    assert _api(factory, url, token=token).status_code == 401

    _cid2, _kid2, expired = _issue(
        factory,
        created,
        "tenant-a",
        ALL_SCOPES,
        expires_at=datetime.datetime.now(datetime.timezone.utc)
        - datetime.timedelta(hours=1),
    )
    assert _api(factory, url, token=expired).status_code == 401


def test_scope_matrix_403(db):
    """Matriz ruta→scope (§2): credencial VÁLIDA sin el scope → 403 con el
    scope requerido en details."""
    factory, created = db
    _cid, _kid, only_vac = _issue(factory, created, "tenant-a", ["vacancies:read"])
    _cid2, _kid2, only_prof = _issue(factory, created, "tenant-a", ["profiles:read"])
    pid = uuid.uuid4()

    r = _api(factory, f"/v1/profiles/{pid}", token=only_vac)
    assert (r.status_code, r.json()["code"]) == (403, "forbidden")
    assert r.json()["details"] == {"required_scope": "profiles:read"}
    r = _api(factory, f"/v1/profiles/{pid}/matches", token=only_vac)
    assert (r.status_code, r.json()["details"]["required_scope"]) == (
        403,
        "matches:read",
    )
    r = _api(factory, f"/v1/vacancies/{uuid.uuid4()}", token=only_prof)
    assert (r.status_code, r.json()["details"]["required_scope"]) == (
        403,
        "vacancies:read",
    )


def test_cross_tenant_404_and_global_corpus(db):
    """Ownership §2: el perfil de A visto por B → 404 INDISTINGUIBLE de
    ausente; el corpus de vacantes es GLOBAL (B puede leerlo)."""
    factory, created = db
    pid, vacs, token_a = _seed_matches(factory, created)
    _cidb, _kidb, token_b = _issue(factory, created, "tenant-b", ALL_SCOPES)

    r_cross = _api(factory, f"/v1/profiles/{pid}", token=token_b)
    r_absent = _api(factory, f"/v1/profiles/{uuid.uuid4()}", token=token_b)
    assert r_cross.status_code == r_absent.status_code == 404
    assert r_cross.json() == r_absent.json()  # indistinguibles

    r = _api(factory, f"/v1/profiles/{pid}/matches", token=token_b)
    assert r.status_code == 404

    vid = vacs["backend python"]
    r = _api(factory, f"/v1/vacancies/{vid}", token=token_b)
    assert r.status_code == 200  # corpus GLOBAL


def test_vacancy_dto_shape_and_404s(db):
    factory, created = db
    pid, vacs, token = _seed_matches(factory, created)
    vid = vacs["backend python"]

    r = _api(factory, f"/v1/vacancies/{vid}", token=token)
    assert r.status_code == 200
    body = r.json()
    assert body["title"] == "backend python"
    assert body["company"] == "ACME AG"
    assert body["tags"] == ["t"]
    assert body["translations"] == []
    assert body["primary_listing"]["source"] == "arbeitnow"
    assert body["primary_listing"]["external_id"] == "j0"
    assert body["primary_listing"]["last_seen_at"] is not None
    assert [x["source"] for x in body["listings"]] == ["arbeitnow"]

    assert (
        _api(factory, f"/v1/vacancies/{uuid.uuid4()}", token=token).status_code == 404
    )

    async def archive():
        async with factory() as s:
            await s.execute(
                sa.text("UPDATE vacancies SET archived_at = now() WHERE id = :v"),
                {"v": vid},
            )
            await s.commit()

    asyncio.run(archive())
    r = _api(factory, f"/v1/vacancies/{vid}", token=token)
    assert r.status_code == 404  # solo ACTIVAS (§2)

    # Auditoría A-09: FUNDIDA (merged_into) también queda fuera del corpus.
    vid2 = vacs["data eng"]

    async def merge():
        async with factory() as s:
            winner = uuid.uuid4()
            created["extra_vacs"].append(winner)
            await s.execute(
                sa.text("INSERT INTO vacancies (id) VALUES (:w)"), {"w": winner}
            )
            await s.execute(
                sa.text("UPDATE vacancies SET merged_into = :w WHERE id = :v"),
                {"w": winner, "v": vid2},
            )
            await s.commit()

    asyncio.run(merge())
    assert _api(factory, f"/v1/vacancies/{vid2}", token=token).status_code == 404


def test_vacancy_etag_304_and_change(db):
    factory, created = db
    pid, vacs, token = _seed_matches(factory, created, titles=("backend python",))
    vid = vacs["backend python"]
    url = f"/v1/vacancies/{vid}"

    r1 = _api(factory, url, token=token)
    etag = r1.headers["etag"]
    r2 = _api(factory, url, token=token, headers={"If-None-Match": etag})
    assert r2.status_code == 304 and r2.headers["etag"] == etag

    # El contenido cambia → representación nueva → ETag nuevo y 200.
    async def change():
        async with factory() as s:
            scope_id = created["scopes"][0]
            from jobhunt_core.harvest.sink import RawListingSink

            await RawListingSink().handle(
                s, str(scope_id), (tim._listing("j0", "backend python senior"),)
            )
            await s.commit()

    asyncio.run(change())
    r3 = _api(factory, url, token=token, headers={"If-None-Match": etag})
    assert r3.status_code == 200 and r3.headers["etag"] != etag
    assert r3.json()["title"] == "backend python senior"


def test_profile_dto_and_etag(db):
    factory, created = db
    pid, vacs, token = _seed_matches(factory, created)
    r = _api(factory, f"/v1/profiles/{pid}", token=token)
    assert r.status_code == 200
    body = r.json()
    assert body["external_ref"] == "user-1"
    assert body["current_revision"]["content"]["title"] == "python dev"
    etag = r.headers["etag"]
    r2 = _api(
        factory, f"/v1/profiles/{pid}", token=token, headers={"If-None-Match": etag}
    )
    assert r2.status_code == 304

    # Auditoría A-09: una revisión NUEVA cambia la representación → ETag nuevo.
    async def new_revision():
        async with factory() as s:
            await profiles.save_profile_revision(
                s, uuid.UUID(str(pid)), {"title": "arquitecto", "skills": ["aws"]}
            )
            await s.commit()

    asyncio.run(new_revision())
    r3 = _api(
        factory, f"/v1/profiles/{pid}", token=token, headers={"If-None-Match": etag}
    )
    assert r3.status_code == 200 and r3.headers["etag"] != etag
    assert r3.json()["current_revision"]["content"]["title"] == "arquitecto"


def test_profile_without_revision_serves_null_current(db):
    """Auditoría A-09: perfil sin revisión → 200 con current_revision null y
    ETag presente (la rama null del DTO no estaba cubierta)."""
    factory, created = db
    cid, _kid, token = _issue(factory, created, "tenant-nuevo", ALL_SCOPES)

    async def mk():
        async with factory() as s:
            pid = await profiles.upsert_profile(s, cid, "user-sin-cv")
            await s.commit()
            return pid

    pid = asyncio.run(mk())
    r = _api(factory, f"/v1/profiles/{pid}", token=token)
    assert r.status_code == 200
    assert r.json()["current_revision"] is None
    assert "etag" in r.headers


def test_matches_dto_pagination_and_errors(db):
    factory, created = db
    pid, vacs, token = _seed_matches(
        factory, created, titles=("backend python", "data eng", "qa manual")
    )
    base = f"/v1/profiles/{pid}/matches"

    r = _api(factory, base, token=token)
    assert r.status_code == 200
    full = r.json()
    assert len(full["items"]) == 3 and full["next_cursor"] is None
    scores = [it["evaluation"]["score_final"] for it in full["items"]]
    assert scores == sorted(scores, reverse=True)  # score DESC
    first = full["items"][0]
    assert first["evaluation"]["model"] == {
        "name": "modelo-match",
        "version": tim.SHA_A,
    }
    assert first["evaluation"]["policy"] == {"name": "cosine", "prompt_version": "v1"}
    assert "similarity" in first["evaluation"]["scores"]
    assert first["state"] == {
        "saved": False,
        "dismissed": False,
        "feedback": None,
        "notes": None,
    }
    assert first["vacancy"]["primary_listing"]["source"] == "arbeitnow"

    # Keyset opaco: página de 1 → cursor → resto, sin repetir ni saltar.
    r1 = _api(factory, base + "?limit=1", token=token)
    cur = r1.json()["next_cursor"]
    assert cur is not None
    r2 = _api(factory, base + f"?limit=100&cursor={cur}", token=token)
    ids = [it["vacancy"]["id"] for it in r1.json()["items"]] + [
        it["vacancy"]["id"] for it in r2.json()["items"]
    ]
    assert ids == [it["vacancy"]["id"] for it in full["items"]]

    # Dismissed fuera del feed vía API.
    async def dismiss():
        async with factory() as s:
            await matching.set_dismissed(
                s, pid, uuid.UUID(first["vacancy"]["id"]), True
            )
            await s.commit()

    asyncio.run(dismiss())
    r = _api(factory, base, token=token)
    assert len(r.json()["items"]) == 2

    # Errores del contrato: cursor ilegible y limit fuera de rango → 400.
    r = _api(factory, base + "?cursor=%21%21%21no-cursor", token=token)
    assert (r.status_code, r.json()["code"]) == (400, "invalid_cursor")
    # Atado al tope REAL del contrato, no al número: cuando subió de 100 a
    # 500 (punto 5) esta prueba se cayó por fijar el 101 en vez del límite.
    for bad in (0, MAX_PAGE_LIMIT + 1):
        # Los límites los declara Query(ge/le) → validación → sobre uniforme.
        r = _api(factory, base + f"?limit={bad}", token=token)
        assert (r.status_code, r.json()["code"]) == (400, "invalid_request")

    # Auditoría A-09: cursor con Decimal NO finito → 400, jamás keyset roto.
    # Auditoría final: también MAGNITUD desbordante — 1E262144 lanza DataError
    # en el driver (→ 500) y 1E200000 se codificaba en silencio como 0.
    import base64 as b64

    for score in ("NaN", "-Infinity", "1E262144", "1E200000"):
        cur_bad = b64.urlsafe_b64encode(f"{score}|{uuid.uuid4()}".encode()).decode()
        r = _api(factory, base + f"?cursor={cur_bad}", token=token)
        assert (r.status_code, r.json()["code"]) == (400, "invalid_cursor")

    # Auditoría A-09 P2: la entrada MALFORMADA lleva el MISMO sobre del
    # contrato (nada de 422 con {'detail': ...}).
    r = _api(factory, base + "?limit=abc", token=token)
    assert (r.status_code, r.json()["code"]) == (400, "invalid_request")
    r = _api(factory, "/v1/vacancies/no-es-uuid", token=token)
    assert (r.status_code, r.json()["code"]) == (400, "invalid_request")
    assert "details" in r.json() and "message" in r.json()


def test_taxonomy_sql_case_matches_python_for_every_category(db):
    factory, _created = db
    from jobhunt_core.match_categories import classify, sql_case

    texts = [
        "Senior Content Editor",
        "Appen AI evaluator",
        "Office Manager",
        "HR Generalist",
        "Customer Success Specialist",
        "United Nations Policy Officer",
        "Digital Marketing Manager",
        "Standort Zurich Betreuung",
        "Business Development Manager",
        "Research Analyst",
        "Financial Controller",
        "Managing Director",
        "Springer Senior Heim",
        "Unclassified Quantum Role",
    ]
    sql, params = sql_case("sample.search_text")

    async def compare():
        async with factory() as session:
            rows = (
                await session.execute(
                    sa.text(
                        f"SELECT sample.ordinal, {sql} AS category "
                        "FROM unnest(CAST(:texts AS text[])) WITH ORDINALITY "
                        "AS sample(search_text, ordinal) ORDER BY sample.ordinal"
                    ),
                    {**params, "texts": [text.lower() for text in texts]},
                )
            ).all()
        return [row.category for row in rows]

    assert asyncio.run(compare()) == [classify(text, []) for text in texts]


def test_match_facets_and_category_page_share_the_authoritative_taxonomy(db):
    factory, created = db
    pid, vacs, token = _seed_matches(
        factory,
        created,
        titles=(
            "Senior Content Editor",
            "International School Teacher",
            "Quantum Mechanic",
        ),
    )
    base = f"/v1/profiles/{pid}/matches"

    # La watchlist visible se reconoce por el tag del monitor. No exige una
    # school_job_details: una oferta legacy etiquetada ya era visible como
    # colegio en el BFF antes de que el productor Core la observara.
    async def tag_watchlist():
        async with factory() as session:
            consumer_id = (
                await session.execute(
                    sa.text("SELECT consumer_id FROM profiles WHERE id=:pid"),
                    {"pid": pid},
                )
            ).scalar_one()
            school_id, monitor_id = uuid.uuid4(), uuid.uuid4()
            ref = "facet-school-" + uuid.uuid4().hex
            await session.execute(
                sa.text(
                    "INSERT INTO schools(id,school_key,name,country) "
                    "VALUES (:id,:ref,'Facet School','CH')"
                ),
                {"id": school_id, "ref": ref},
            )
            await session.execute(
                sa.text(
                    "INSERT INTO school_monitors"
                    "(id,consumer_id,school_id,external_ref,settings) "
                    "VALUES (:id,:cid,:school,:ref,'{}'::jsonb)"
                ),
                {
                    "id": monitor_id,
                    "cid": consumer_id,
                    "school": school_id,
                    "ref": ref,
                },
            )
            await session.execute(
                sa.text(
                    "UPDATE offer_revisions SET content=jsonb_set(content,'{tags}',"
                    "to_jsonb(ARRAY[:ref]::text[])) WHERE id=(SELECT "
                    "current_offer_revision_id FROM vacancies WHERE id=:vid)"
                ),
                {"ref": ref, "vid": vacs["International School Teacher"]},
            )
            await session.commit()

    asyncio.run(tag_watchlist())

    facets = _api(factory, base + "/facets", token=token)
    assert facets.status_code == 200
    body = facets.json()
    counts = {item["id"]: item["count"] for item in body["categories"]}
    assert body["total"] == 3
    assert (counts["A"], counts["H"], counts["otros"]) == (1, 1, 1)
    assert sum(counts.values()) == body["total"]
    assert body["watchlist_count"] == 1 and body["version"]

    page = _api(factory, base + "?category=A&limit=50", token=token)
    assert page.status_code == 200
    assert page.json()["total"] == 1
    assert [item["vacancy"]["title"] for item in page.json()["items"]] == [
        "Senior Content Editor"
    ]
    assert page.json()["items"][0]["vacancy"]["job_category"] == "A"

    watchlist = _api(factory, base + "?category=__watchlist&limit=50", token=token)
    assert watchlist.status_code == 200
    assert watchlist.json()["total"] == 1
    assert watchlist.json()["items"][0]["vacancy"]["title"] == (
        "International School Teacher"
    )

    invalid = _api(factory, base + "?category=unknown", token=token)
    assert (invalid.status_code, invalid.json()["code"]) == (400, "invalid_request")


def test_facets_load_watchlist_refs_once_per_request(db):
    """The monitor table must not be looked up once per visible vacancy."""
    factory, created = db
    pid, _vacs, _token = _seed_matches(
        factory, created, titles=("Senior Content Editor", "Quantum Mechanic")
    )

    async def explain():
        async with factory() as session:
            consumer_id = await session.scalar(
                sa.text("SELECT consumer_id FROM profiles WHERE id=:pid"),
                {"pid": pid},
            )
            prefix, params = matching._facet_feed_sql(pid, consumer_id)
            plan = await session.scalar(
                sa.text(
                    "EXPLAIN (FORMAT JSON) "
                    + prefix
                    + "SELECT count(*) FILTER (WHERE watchlist) FROM feed"
                ),
                params,
            )

        def walk(node):
            yield node
            for child in node.get("Plans", []):
                yield from walk(child)

        return [
            node
            for node in walk(plan[0]["Plan"])
            if node.get("Relation Name") == "school_monitors"
        ]

    scans = asyncio.run(explain())
    assert len(scans) == 1
    assert scans[0].get("Parent Relationship") != "SubPlan"


def test_profile_reassignment_never_leaks(db):
    """Rev. A-09 #1 (repro): el ownership va EN la query y en UNA sentencia.
    Tras reasignar el perfil al tenant B (con revisión nueva 'secreta'), el
    tenant A recibe 404 en perfil y matches; y el feed llamado con el
    consumer de A devuelve CERO filas aunque el profile_id sea correcto."""
    factory, created = db
    pid, vacs, token_a = _seed_matches(factory, created)
    cid_a = created["consumers"][0]
    cid_b, _kb, token_b = _issue(factory, created, "tenant-b", ALL_SCOPES)

    async def reassign():
        async with factory() as s:
            await s.execute(
                sa.text("UPDATE profiles SET consumer_id = :b WHERE id = :p"),
                {"b": cid_b, "p": pid},
            )
            await profiles.save_profile_revision(
                s, pid, {"title": "SECRETO DEL NUEVO TENANT", "skills": ["x"]}
            )
            await s.commit()

    asyncio.run(reassign())
    assert _api(factory, f"/v1/profiles/{pid}", token=token_a).status_code == 404
    assert (
        _api(factory, f"/v1/profiles/{pid}/matches", token=token_a).status_code == 404
    )
    r = _api(factory, f"/v1/profiles/{pid}", token=token_b)
    assert r.status_code == 200  # el dueño NUEVO sí lo ve
    assert "SECRETO" in r.json()["current_revision"]["content"]["title"]

    # Cinturón SQL del feed: consumer de A + profile_id correcto → 0 filas.
    async def direct_feed():
        async with factory() as s:
            rows, _ = await matching.feed(s, pid, consumer_id=cid_a)
            return rows

    assert asyncio.run(direct_feed()) == []


def test_matches_etag_and_state_change(db):
    """Rev. A-09 #2: /matches TIENE ETag — estable entre llamadas idénticas,
    304 con If-None-Match y cambia cuando cambia la página (dismiss)."""
    factory, created = db
    pid, vacs, token = _seed_matches(factory, created)
    base = f"/v1/profiles/{pid}/matches"

    r1 = _api(factory, base, token=token)
    etag = r1.headers["etag"]
    assert _api(factory, base, token=token).headers["etag"] == etag  # estable
    r304 = _api(factory, base, token=token, headers={"If-None-Match": etag})
    assert r304.status_code == 304

    async def dismiss():
        async with factory() as s:
            await matching.set_dismissed(s, pid, next(iter(vacs.values())), True)
            await s.commit()

    asyncio.run(dismiss())
    r2 = _api(factory, base, token=token, headers={"If-None-Match": etag})
    assert r2.status_code == 200 and r2.headers["etag"] != etag


def test_if_none_match_http_semantics(db):
    """Rev. A-09 #5: comodín `*`, comparación DÉBIL (W/) y listas de entidades
    satisfacen la condición en GET."""
    factory, created = db
    pid, vacs, token = _seed_matches(factory, created, titles=("backend python",))
    url = f"/v1/vacancies/{vacs['backend python']}"
    etag = _api(factory, url, token=token).headers["etag"]
    for header in ("*", f"W/{etag}", f'"otro-etag", {etag}'):
        r = _api(factory, url, token=token, headers={"If-None-Match": header})
        assert r.status_code == 304, header


def test_router_404_and_405_wear_contract_envelope(db):
    """Rev. A-09 #3: los HTTPException de Starlette también llevan el sobre —
    ruta inexistente y método incorrecto incluidos."""
    factory, created = db
    r = _api(factory, "/v1/no-existe")
    assert (r.status_code, r.json()["code"]) == (404, "not_found")
    r = _api(factory, f"/v1/vacancies/{uuid.uuid4()}", method="POST")
    assert (r.status_code, r.json()["code"]) == (405, "method_not_allowed")
    assert set(r.json()) == {"code", "message", "details"}


def test_openapi_requires_consumer_credential(db):
    """A-50: el contrato no se publica sin credencial, y Swagger UI no existe."""
    factory, created = db
    r = _api(factory, "/v1/openapi.json")
    assert (r.status_code, r.json()["code"]) == (401, "unauthorized")
    r = _api(factory, "/v1/openapi.json", token="no-es-un-token")
    assert r.status_code == 401
    assert _api(factory, "/v1/docs").status_code == 404


def test_openapi_schema_exposed(db):
    factory, created = db
    _cid, _kid, token = _issue(factory, created, "tenant-openapi", ALL_SCOPES)
    r = _api(factory, "/v1/openapi.json", token=token)
    assert r.status_code == 200
    paths = r.json()["paths"]
    spec = r.json()
    # Rev. A-09 #6: OpenAPI FIEL al contrato — Bearer declarado, 400 (no 422),
    # 304 y 500 documentados en cada operación de negocio.
    assert "HTTPBearer" in spec["components"]["securitySchemes"]
    assert "ErrorDTO" in spec["components"]["schemas"]
    for p in (
        "/v1/vacancies/{vacancy_id}",
        "/v1/profiles/{profile_id}",
        "/v1/profiles/{profile_id}/matches",
    ):
        assert p in paths
        op = spec["paths"][p]["get"]
        assert op.get("security"), p  # securityScheme aplicado a la operación
        resps = op["responses"]
        assert "422" not in resps, p
        for status in ("400", "401", "403", "404", "304", "500"):
            assert status in resps, (p, status)


def test_listings_expose_external_id_and_etag_versioning(db):
    """P2 rev. externa A.SEAM: `external_id` en TODOS los listings activos —
    el alias legacy NO-primary (orden de ingestión core→legacy, attach por
    URL) también porta su MD5 accionable. Y el cambio de REPRESENTACIÓN
    queda versionado por el ETag: un If-None-Match calculado sobre la forma
    ANTIGUA (listings sin external_id) ya no revalida — 200 con la forma
    nueva, jamás un 304 sirviendo la vieja."""
    from jobhunt_core.api.v1 import _etag_of

    factory, created = db
    pid, vacs, token = _seed_matches(factory, created, titles=("backend python",))
    vid = vacs["backend python"]
    md5 = "d41d8cd98f00b204e9800998ecf8427e"
    legacy_source = f"legacy:apitest-{uuid.uuid4().hex[:6]}"

    # Attach de un segundo listing (fuente sombra legacy:*) a la MISMA
    # vacante: el primary sigue siendo arbeitnow; el alias llega después.
    async def attach_legacy():
        async with factory() as s:
            source_id, listing_id = uuid.uuid4(), uuid.uuid4()
            created["sources"].append(source_id)
            await s.execute(
                sa.text("INSERT INTO sources (id, name, tier) VALUES (:id, :n, 0)"),
                {"id": source_id, "n": legacy_source},
            )
            await s.execute(
                sa.text(
                    "INSERT INTO source_listings "
                    "(id, source_id, external_id, url_normalized) "
                    "VALUES (:id, :sid, :ext, :u)"
                ),
                {
                    "id": listing_id,
                    "sid": source_id,
                    "ext": md5,
                    "u": f"https://x/alias-{md5[:8]}",
                },
            )
            await s.execute(
                sa.text(
                    "INSERT INTO source_listing_incarnations "
                    "(id, source_listing_id, vacancy_id, seq, url) "
                    "VALUES (:id, :lid, :vid, 1, :u)"
                ),
                {
                    "id": uuid.uuid4(),
                    "lid": listing_id,
                    "vid": vid,
                    "u": f"https://x/alias-{md5[:8]}",
                },
            )
            await s.commit()

    asyncio.run(attach_legacy())

    r = _api(factory, f"/v1/vacancies/{vid}", token=token)
    assert r.status_code == 200
    body = r.json()
    assert len(body["listings"]) == 2
    # external_id en TODOS los listings, incluido el alias legacy no-primary.
    assert all(x.get("external_id") for x in body["listings"])
    by_source = {x["source"]: x["external_id"] for x in body["listings"]}
    assert by_source[legacy_source] == md5
    assert body["primary_listing"]["source"] == "arbeitnow"  # primary intacto

    # Sanidad: el ETag servido ES el de la representación nueva…
    assert _etag_of(body) == r.headers["etag"]
    # …y la forma ANTIGUA (sin external_id en listings) YA NO revalida.
    old_shape = {
        **body,
        "listings": [
            {k: v for k, v in x.items() if k != "external_id"} for x in body["listings"]
        ],
    }
    r_old = _api(
        factory,
        f"/v1/vacancies/{vid}",
        token=token,
        headers={"If-None-Match": _etag_of(old_shape)},
    )
    assert r_old.status_code == 200  # la representación cambió: no revalida

    # El ETag real de la forma nueva sí revalida (304).
    r304 = _api(
        factory,
        f"/v1/vacancies/{vid}",
        token=token,
        headers={"If-None-Match": r.headers["etag"]},
    )
    assert r304.status_code == 304


# ---------- C-API-R: feed/búsqueda de catálogo GET /v1/vacancies ----------


def test_catalog_feed_only_active_and_by_id_coherent(db):
    """Feed §2/C-API-R: solo vacantes ACTIVAS y presentables; archivada/fundida
    salen del feed y son coherentes con el GET by id (404)."""
    factory, created = db
    token, vacs, auth = _seed_catalog(factory, created, n=3)
    base = "/v1/vacancies"

    body = _api(factory, base + f"?q={token}", token=auth).json()
    assert len(body["items"]) == 3
    assert all(token in it["title"] for it in body["items"])

    # Cross con el GET by id: la lectura directa del primero coincide.
    first = body["items"][0]
    r_one = _api(factory, base + f"/{first['id']}", token=auth)
    assert r_one.status_code == 200
    assert (r_one.json()["id"], r_one.json()["title"]) == (first["id"], first["title"])

    ids = [it["id"] for it in body["items"]]

    async def hide():
        async with factory() as s:
            await s.execute(
                sa.text("UPDATE vacancies SET archived_at = now() WHERE id = :v"),
                {"v": ids[0]},
            )
            winner = uuid.uuid4()
            created["extra_vacs"].append(winner)
            await s.execute(
                sa.text("INSERT INTO vacancies (id) VALUES (:w)"), {"w": winner}
            )
            await s.execute(
                sa.text("UPDATE vacancies SET merged_into = :w WHERE id = :v"),
                {"w": winner, "v": ids[1]},
            )
            await s.commit()

    asyncio.run(hide())
    remaining = [
        it["id"]
        for it in _api(factory, base + f"?q={token}", token=auth).json()["items"]
    ]
    assert remaining == [ids[2]]  # solo la ACTIVA queda
    assert (
        _api(factory, base + f"/{ids[0]}", token=auth).status_code == 404
    )  # coherente


def test_catalog_keyset_pagination_stable(db):
    """Keyset OPACO estable: paginar en trozos == la página completa, sin
    solapes ni huecos (created_at idéntico ⇒ ejercita el desempate por id)."""
    factory, created = db
    token, vacs, auth = _seed_catalog(factory, created, n=5)
    base = f"/v1/vacancies?q={token}"

    full = _api(factory, base, token=auth).json()
    assert len(full["items"]) == 5 and full["next_cursor"] is None
    order = [it["id"] for it in full["items"]]

    collected: list = []
    cursor = None
    for _ in range(10):  # cota de seguridad contra bucle infinito
        url = base + "&limit=2" + (f"&cursor={cursor}" if cursor else "")
        page = _api(factory, url, token=auth).json()
        collected += [it["id"] for it in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert collected == order  # mismo orden, sin solapes
    assert len(collected) == len(set(collected)) == 5  # sin huecos ni duplicados


def test_catalog_no_phantom_cursor_on_exact_multiple(db):
    """P2 rev. externa C-API-R: con EXACTAMENTE `limit` filas que casan `q`, el
    feed NO emite next_cursor (antes sí, y la página siguiente salía vacía).
    Reproducción: una sola página con limit==total, y una paginación cuyo total
    es múltiplo exacto del limit (4 filas de 2 en 2 ⇒ 2 páginas, jamás una 3ª)."""
    factory, created = db
    token, _vacs, auth = _seed_catalog(factory, created, n=4)
    base = f"/v1/vacancies?q={token}"

    # (a) Página única, limit == total exacto: sin cursor fantasma.
    page = _api(factory, base + "&limit=4", token=auth).json()
    assert len(page["items"]) == 4 and page["next_cursor"] is None

    # (b) Borde múltiplo exacto: 4 filas paginadas de 2 en 2 ⇒ exactamente 2
    # páginas llenas y la 2ª cierra con next_cursor None (no una 3ª vacía).
    pages, total, cursor = 0, 0, None
    for _ in range(10):  # cota de seguridad
        url = base + "&limit=2" + (f"&cursor={cursor}" if cursor else "")
        body = _api(factory, url, token=auth).json()
        pages += 1
        total += len(body["items"])
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert (pages, total) == (2, 4)


def test_catalog_q_substring_case_insensitive(db):
    """`q` = substring case-insensitive (mínimo honesto) sobre title/company."""
    factory, created = db
    token, vacs, auth = _seed_catalog(factory, created, n=3)
    base = "/v1/vacancies"

    assert len(_api(factory, base + f"?q={token}", token=auth).json()["items"]) == 3
    # Mayúsculas filtran igual (case-insensitive).
    assert (
        len(_api(factory, base + f"?q={token.upper()}", token=auth).json()["items"])
        == 3
    )
    # Substring presente en un solo title.
    only = f"{token}v1"
    got = _api(factory, base + f"?q={only}", token=auth).json()["items"]
    assert len(got) == 1 and got[0]["title"] == only
    # Token inexistente ⇒ 0 filas.
    assert _api(factory, base + f"?q={token}zzz", token=auth).json()["items"] == []


def _enrich_content(factory, vid, patch: dict):
    """Parchea el content canónico VIGENTE de una vacante (location/remote)
    directamente en SQL: los tests de filtros leen el feed, no re-normalizan
    (content_hash/text_hash quedan intactos a propósito — ADR-02: location y
    remote no participan del texto embebible)."""

    async def go():
        async with factory() as s:
            await s.execute(
                sa.text(
                    "UPDATE offer_revisions o SET content = o.content || (:patch)::jsonb "
                    "FROM vacancies v "
                    "WHERE v.current_offer_revision_id = o.id AND v.id = :vid"
                ),
                {"patch": json.dumps(patch), "vid": vid},
            )
            await s.commit()

    asyncio.run(go())


def test_catalog_filter_source_primary_ci(db):
    """Filtro `source` (cierre de cota C-API-R): CSV case-insensitive contra la
    fuente del PRIMARY listing; nombre desconocido ⇒ 0 filas (no error); CSV
    con blancos ⇒ como no filtrar (mismo trato que `q` en blanco)."""
    factory, created = db
    token, _vacs, auth = _seed_catalog(factory, created, n=3)
    base = f"/v1/vacancies?q={token}"

    assert (
        len(_api(factory, base + "&source=arbeitnow", token=auth).json()["items"]) == 3
    )
    # Case-insensitive.
    assert (
        len(_api(factory, base + "&source=ARBEITNOW", token=auth).json()["items"]) == 3
    )
    # Fuente desconocida ⇒ página vacía honesta.
    assert _api(factory, base + "&source=jobsch", token=auth).json()["items"] == []
    # CSV: basta con que UNA fuente del listado case (OR entre nombres).
    got = _api(factory, base + "&source=jobsch,%20arbeitnow", token=auth).json()[
        "items"
    ]
    assert len(got) == 3
    # Solo comas/espacios ⇒ se ignora el filtro.
    assert len(_api(factory, base + "&source=,%20,", token=auth).json()["items"]) == 3


def test_catalog_source_filter_uses_source_first_index(db):
    """La fuente escasa no recorre el keyset global: primero materializa sus
    primaries y enlaza vacancies por el índice parcial de esa relación."""
    from jobhunt_core.api.v1 import _catalog_filter_sql

    factory, _ = db
    join, where, params = _catalog_filter_sql(None, "REMOTIVE", None, None, None)
    assert "source_primary AS MATERIALIZED" in join
    assert "ps.name = ANY(:sources)" in join
    assert where == [] and params == {"sources": ["remotive"]}

    async def check_index():
        async with factory() as session:
            return await session.scalar(
                sa.text(
                    "SELECT i.indisvalid FROM pg_index i "
                    "JOIN pg_class c ON c.oid=i.indexrelid "
                    "JOIN pg_namespace n ON n.oid=c.relnamespace "
                    "WHERE n.nspname=current_schema() "
                    "AND c.relname='ix_vacancies_primary_source_feed'"
                )
            )

    assert asyncio.run(check_index()) is True


def test_catalog_filter_remote_and_location(db):
    """`remote` = igualdad del booleano canónico (NULL —desconocido— no casa ni
    true ni false); `country`/`city` = substring ci sobre `location` (el content
    no modela country estructurado). Los filtros se componen en AND."""
    factory, created = db
    token, vacs, auth = _seed_catalog(factory, created, n=3)
    v0, v1, v2 = (str(vacs[f"{token}v{i}"]) for i in range(3))
    _enrich_content(factory, v0, {"location": "Zurich, Switzerland", "remote": True})
    _enrich_content(factory, v1, {"location": "Geneva, Switzerland", "remote": False})
    # v2 queda sin location y con remote NULL.
    base = f"/v1/vacancies?q={token}"

    one = _api(factory, base + "&remote=true", token=auth).json()["items"]
    assert [i["id"] for i in one] == [v0]
    one = _api(factory, base + "&remote=false", token=auth).json()["items"]
    assert [i["id"] for i in one] == [v1]  # v2 (NULL) no casa false
    got = {
        i["id"]
        for i in _api(factory, base + "&country=SWITZERLAND", token=auth).json()[
            "items"
        ]
    }
    assert got == {v0, v1}  # substring ci; v2 sin location fuera
    one = _api(factory, base + "&city=geneva", token=auth).json()["items"]
    assert [i["id"] for i in one] == [v1]
    # Composición AND entre filtros.
    one = _api(factory, base + "&country=switzerland&remote=true", token=auth).json()[
        "items"
    ]
    assert [i["id"] for i in one] == [v0]
    # Tipo inválido en remote ⇒ 400 del contrato, no 500.
    r = _api(factory, base + "&remote=banana", token=auth)
    assert (r.status_code, r.json()["code"]) == (400, "invalid_request")
    # DT-148 A18-01: los metacaracteres de LIKE son LITERALES. Al pasar la
    # condición de `position()` a `LIKE` —para que la sirva el índice trgm de
    # core0057— apareció la posibilidad de que un `%` del usuario casara
    # CUALQUIER ubicación: el filtro parecería aplicarse sin filtrar nada.
    assert _api(factory, base + "&city=%25", token=auth).json()["items"] == []
    assert _api(factory, base + "&city=_eneva", token=auth).json()["items"] == []
    # Y la subcadena sigue casando por el medio, que es el contrato.
    one = _api(factory, base + "&city=enev", token=auth).json()["items"]
    assert [i["id"] for i in one] == [v1]


def test_catalog_filter_category_and_since(db):
    """DT-148 A1: `category` (la taxonomía de las facetas) y `since` (el alta).

    Existen porque el aviso de profesor de primaria del BFF leía
    `jobs.category='H'` de una tabla legacy que dejó de tener escritores: sin
    poder pedir «la docencia nueva» al catálogo, el aviso no vuelve a disparar.
    La categoría se deriva del título Y de los tags de la canónica, igual que
    en las facetas del feed — las dos comparten ya la expresión del texto.
    """
    factory, created = db
    token, vacs, auth = _seed_catalog(factory, created, n=3)
    v0, v1, v2 = (str(vacs[f"{token}v{i}"]) for i in range(3))
    _enrich_content(factory, v0, {"title": f"{token}v0 primary teacher"})
    _enrich_content(factory, v1, {"tags": ["tutor"]})  # los tags también clasifican
    base = f"/v1/vacancies?q={token}"

    docencia = {
        i["id"] for i in _api(factory, base + "&category=H", token=auth).json()["items"]
    }
    assert docencia == {v0, v1}
    otros = _api(factory, base + "&category=otros", token=auth).json()["items"]
    assert [i["id"] for i in otros] == [v2]
    assert _api(factory, base + "&category=A", token=auth).json()["items"] == []
    # Fuera de la taxonomía ⇒ 400 del contrato, no 500 ni página silenciosa.
    r = _api(factory, base + "&category=unknown", token=auth)
    assert (r.status_code, r.json()["code"]) == (400, "invalid_request")
    # `offset` con `category` se RECHAZA: el total de un feed clasificado
    # clasifica todo lo que casa y crece con el corpus (1,6 s medidos).
    r = _api(factory, base + "&category=H&offset=0", token=auth)
    assert (r.status_code, r.json()["code"]) == (400, "invalid_pagination")

    # `since` corta por el alta de la vacante, y compone en AND con category.
    assert (
        _api(factory, base + "&since=2099-01-01T00:00:00Z", token=auth).json()["items"]
        == []
    )
    nuevas = {
        i["id"]
        for i in _api(
            factory, base + "&category=H&since=2000-01-01T00:00:00Z", token=auth
        ).json()["items"]
    }
    assert nuevas == {v0, v1}


def test_catalog_category_classifies_once_per_row(db):
    """El texto clasificado se evalúa en un LATERAL, no por palabra clave.

    MUERDE si alguien inlinea la expresión dentro del CASE: son 13 categorías
    con decenas de palabras cada una, así que el subselect de los tags se
    ejecutaría cientos de veces por fila.
    """
    from jobhunt_core.api.v1 import _catalog_filter_sql

    factory, _created = db
    join, where, params = _catalog_filter_sql(None, None, None, None, None, "H", None)
    assert join.count("CROSS JOIN LATERAL") == 1
    assert join.count("jsonb_array_elements") == 1
    condicion = where[0]
    assert "jsonb_array_elements" not in condicion
    assert condicion.count("cat.search_text") >= 13
    assert params["category"] == "H"
    # La BARRERA de optimización: sin `OFFSET 0` el planificador sube la
    # subconsulta y vuelve a evaluar el texto por cada predicado del CASE.
    # Medido: 25,861 s frente a 0,020 s para la misma página de 21.
    assert "OFFSET 0) cat" in join


def test_catalog_filter_keyset_stable(db):
    """El cursor keyset sigue siendo ESTABLE bajo filtros: paginar filtrado en
    trozos == la página filtrada completa, sin huecos ni solapes aunque filas
    NO casantes queden intercaladas en el orden (created_at, id) del keyset."""
    factory, created = db
    token, vacs, auth = _seed_catalog(factory, created, n=5)
    ids = [str(vacs[f"{token}v{i}"]) for i in range(5)]
    for vid in (ids[0], ids[1], ids[3], ids[4]):  # v2 queda FUERA del filtro
        _enrich_content(factory, vid, {"location": "Basel, Switzerland"})
    base = f"/v1/vacancies?q={token}&country=switzerland"

    full = _api(factory, base, token=auth).json()
    order = [it["id"] for it in full["items"]]
    assert len(order) == 4 and full["next_cursor"] is None

    collected, cursor = [], None
    for _ in range(10):  # cota de seguridad contra bucle infinito
        url = base + "&limit=2" + (f"&cursor={cursor}" if cursor else "")
        page = _api(factory, url, token=auth).json()
        collected += [it["id"] for it in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert collected == order  # mismo orden filtrado, sin solapes
    assert len(collected) == len(set(collected)) == 4  # sin huecos ni duplicados


def test_catalog_cursor_and_limit_errors(db):
    """Cursor OPACO inválido ⇒ 400 invalid_cursor (incl. la COTA propia:
    timestamp sin zona horaria); limit fuera de rango ⇒ 400 invalid_request."""
    import base64 as b64

    factory, created = db
    _cid, _kid, auth = _issue(factory, created, "tenant-a", ALL_SCOPES)
    base = "/v1/vacancies"

    r = _api(factory, base + "?cursor=%21%21%21no-cursor", token=auth)
    assert (r.status_code, r.json()["code"]) == (400, "invalid_cursor")
    # base64 válido pero timestamp NAIVE (sin tz) y timestamp basura ⇒ 400.
    for payload in (
        f"2026-07-30T00:00:00|{uuid.uuid4()}",
        f"no-es-fecha|{uuid.uuid4()}",
    ):
        cur = b64.urlsafe_b64encode(payload.encode()).decode()
        r = _api(factory, base + f"?cursor={cur}", token=auth)
        assert (r.status_code, r.json()["code"]) == (400, "invalid_cursor"), payload
    for badlim in (0, MAX_PAGE_LIMIT + 1):
        r = _api(factory, base + f"?limit={badlim}", token=auth)
        assert (r.status_code, r.json()["code"]) == (400, "invalid_request")


def test_catalog_etag_304(db):
    factory, created = db
    token, vacs, auth = _seed_catalog(factory, created, n=2)
    url = f"/v1/vacancies?q={token}"
    r1 = _api(factory, url, token=auth)
    etag = r1.headers["etag"]
    r2 = _api(factory, url, token=auth, headers={"If-None-Match": etag})
    assert r2.status_code == 304 and r2.headers["etag"] == etag


def test_catalog_scope_required(db):
    """Sin credencial ⇒ 401; credencial válida sin vacancies:read ⇒ 403."""
    factory, created = db
    _cid, _kid, only_prof = _issue(factory, created, "tenant-a", ["profiles:read"])
    base = "/v1/vacancies"
    assert _api(factory, base).status_code == 401
    r = _api(factory, base, token=only_prof)
    assert (r.status_code, r.json()["details"]["required_scope"]) == (
        403,
        "vacancies:read",
    )


# ---------- C-API-W: escritura del /v1 (PUT perfil + idempotency key) ----------

WRITE_SCOPES = ALL_SCOPES + ["profiles:write"]


def test_post_profile_enrolls_once_per_tenant(db):
    factory, created = db
    cid_a, _kid_a, token_a = _issue(factory, created, "enrollment-a", WRITE_SCOPES)
    _cid_b, _kid_b, token_b = _issue(factory, created, "enrollment-b", WRITE_SCOPES)
    body = {"external_ref": str(uuid.uuid4())}
    headers = {"Idempotency-Key": "profile-enrollment-stable"}

    first = _api(
        factory,
        "/v1/profiles",
        token=token_a,
        headers=headers,
        method="POST",
        json_body=body,
    )
    replay = _api(
        factory,
        "/v1/profiles",
        token=token_a,
        headers=headers,
        method="POST",
        json_body=body,
    )
    natural_retry = _api(
        factory,
        "/v1/profiles",
        token=token_a,
        headers={"Idempotency-Key": "profile-enrollment-second-key"},
        method="POST",
        json_body=body,
    )
    other_tenant = _api(
        factory,
        "/v1/profiles",
        token=token_b,
        headers=headers,
        method="POST",
        json_body=body,
    )

    assert first.status_code == replay.status_code == natural_retry.status_code == 200
    assert first.content == replay.content == natural_retry.content
    assert other_tenant.status_code == 200
    assert other_tenant.json()["profile_id"] != first.json()["profile_id"]

    async def count_owned():
        async with factory() as session:
            return await session.scalar(
                sa.text(
                    "SELECT count(*) FROM profiles "
                    "WHERE consumer_id=:cid AND external_ref=:ref"
                ),
                {"cid": cid_a, "ref": body["external_ref"]},
            )

    assert asyncio.run(count_owned()) == 1


def test_post_profile_cannot_recreate_erased_identity(db):
    factory, created = db
    consumer_id, _kid, token = _issue(
        factory, created, "enrollment-erasure", WRITE_SCOPES
    )
    external_ref = str(uuid.uuid4())
    first = _api(
        factory,
        "/v1/profiles",
        token=token,
        headers={"Idempotency-Key": "profile-before-erasure"},
        method="POST",
        json_body={"external_ref": external_ref},
    )
    assert first.status_code == 200

    async def erase():
        async with factory() as session:
            await erasure.erase_external_identity(session, consumer_id, external_ref)
            await session.commit()

    asyncio.run(erase())
    retry = _api(
        factory,
        "/v1/profiles",
        token=token,
        headers={"Idempotency-Key": "profile-after-erasure"},
        method="POST",
        json_body={"external_ref": external_ref},
    )
    assert (retry.status_code, retry.json()["code"]) == (409, "profile_erased")


def test_post_profile_requires_scope_and_idempotency_key(db):
    factory, created = db
    _cid, _kid, writable = _issue(factory, created, "enrollment-guard", WRITE_SCOPES)
    _cid_ro, _kid_ro, read_only = _issue(
        factory, created, "enrollment-read-only", ALL_SCOPES
    )
    body = {"external_ref": str(uuid.uuid4())}

    missing_key = _api(
        factory, "/v1/profiles", token=writable, method="POST", json_body=body
    )
    missing_scope = _api(
        factory,
        "/v1/profiles",
        token=read_only,
        headers={"Idempotency-Key": "profile-enrollment-scope"},
        method="POST",
        json_body=body,
    )

    assert (missing_key.status_code, missing_key.json()["code"]) == (
        400,
        "idempotency_key_required",
    )
    assert (
        missing_scope.status_code,
        missing_scope.json()["details"]["required_scope"],
    ) == (403, "profiles:write")


def _seed_writable(factory, created):
    """Perfil PROPIO de un tenant + token que incluye profiles:write. El perfil
    lo crea _seed_matches bajo el consumer 'tenant-match'; ensure_consumer es
    idempotente, así que el token de escritura pertenece al MISMO tenant."""
    pid, vacs, _ro = _seed_matches(factory, created)
    _cid, _kid, token = _issue(factory, created, "tenant-match", WRITE_SCOPES)
    return pid, vacs, token


def _activation_count(factory, pid):
    async def go():
        async with factory() as s:
            return (
                await s.execute(
                    sa.text(
                        "SELECT count(*) FROM profile_revision_activations "
                        "WHERE profile_id = :p"
                    ),
                    {"p": pid},
                )
            ).scalar_one()

    return asyncio.run(go())


def test_put_profile_creates_revision_and_returns_etag(db):
    """PUT perfil (C-3 CV push): escribe una revisión VIGENTE y devuelve la
    representación nueva con su ETag — coherente con el GET posterior."""
    factory, created = db
    pid, _vacs, token = _seed_writable(factory, created)
    url = f"/v1/profiles/{pid}"
    body = {
        "title": "staff engineer",
        "cv_text": "20 anios",
        "skills": ["python", "pg"],
    }

    r = _api(factory, url, token=token, method="PUT", json_body=body)
    assert r.status_code == 200
    assert r.json()["current_revision"]["content"]["title"] == "staff engineer"
    assert r.json()["current_revision"]["content"]["skills"] == ["python", "pg"]
    assert "etag" in r.headers

    g = _api(factory, url, token=token)
    assert g.json()["current_revision"]["content"]["title"] == "staff engineer"
    assert g.headers["etag"] == r.headers["etag"]  # la escritura ES la vigente


def test_put_parcial_preserva_preferencias_y_c3_sigue_valido(db):
    """Fase 2 (v5): preservar-si-omitido en la frontera de la API — el mismo
    invariante que la defensa TOAST del CDC. Un PUT con preferencias las
    escribe; el C-3 actual (solo title/cv_text/skills) sigue siendo válido y
    NO las vacía; un valor explícito —incluso vacío— sí manda."""
    factory, created = db
    pid, _vacs, token = _seed_writable(factory, created)
    url = f"/v1/profiles/{pid}"

    r = _api(
        factory,
        url,
        token=token,
        method="PUT",
        json_body={
            "title": "python dev",
            "cv_text": "cv",
            "skills": ["python"],
            "languages": ["English", "Spanish"],
            "locations": ["Remote"],
            "remote_pref": "remote_only",
            "salary_min": 45000,
        },
    )
    assert r.status_code == 200
    c = r.json()["current_revision"]["content"]
    assert c["languages"] == ["English", "Spanish"]
    assert c["remote_pref"] == "remote_only" and c["salary_min"] == 45000

    # C-3: PUT clásico de solo-CV — preferencias PRESERVADAS.
    r = _api(
        factory,
        url,
        token=token,
        method="PUT",
        json_body={
            "title": "senior python dev",
            "cv_text": "cv v2",
            "skills": ["python"],
        },
    )
    assert r.status_code == 200
    c = r.json()["current_revision"]["content"]
    assert c["title"] == "senior python dev" and c["cv_text"] == "cv v2"
    assert c["languages"] == ["English", "Spanish"]
    assert c["remote_pref"] == "remote_only" and c["salary_min"] == 45000

    # Explícito manda: languages=[] borra de verdad.
    r = _api(
        factory,
        url,
        token=token,
        method="PUT",
        json_body={
            "languages": [],
        },
    )
    assert r.status_code == 200
    c = r.json()["current_revision"]["content"]
    assert c["languages"] == []
    assert c["title"] == "senior python dev"  # lo no enviado se preserva


def test_put_valida_enum_remoto_y_rango_salarial_combinado(db):
    """P2 revisión 2026-09-03: remote_pref aceptaba cualquier cadena y el
    rango salarial no se validaba — y un PUT PARCIAL debe validarse contra el
    contenido FINAL combinado (mínimo preservado + máximo nuevo), no contra
    los campos aislados del request."""
    factory, created = db
    pid, _vacs, token = _seed_writable(factory, created)
    url = f"/v1/profiles/{pid}"

    # enum: "banana" no crea revisión (el contrato A-09 sirve la validación
    # malformada como 400 con code=invalid_request, no el 422 de FastAPI)
    r = _api(
        factory,
        url,
        token=token,
        method="PUT",
        json_body={"title": "dev", "cv_text": "cv", "remote_pref": "banana"},
    )
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_request"

    # rango inválido en el MISMO request
    r = _api(
        factory,
        url,
        token=token,
        method="PUT",
        json_body={
            "title": "dev",
            "cv_text": "cv",
            "salary_min": 100000,
            "salary_max": 1,
        },
    )
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_salary_range"

    # base válida con mínimo alto…
    r = _api(
        factory,
        url,
        token=token,
        method="PUT",
        json_body={"title": "dev", "cv_text": "cv", "salary_min": 100000},
    )
    assert r.status_code == 200

    # …y un PUT parcial cuyo máximo forma rango inválido con el mínimo
    # PRESERVADO: rechazado contra el contenido combinado
    r = _api(factory, url, token=token, method="PUT", json_body={"salary_max": 50000})
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_salary_range"

    # inverso legítimo: máximo por encima del mínimo preservado
    r = _api(factory, url, token=token, method="PUT", json_body={"salary_max": 200000})
    assert r.status_code == 200
    c = r.json()["current_revision"]["content"]
    assert c["salary_min"] == 100000 and c["salary_max"] == 200000

    # enum válido pasa
    r = _api(
        factory,
        url,
        token=token,
        method="PUT",
        json_body={"remote_pref": "remote_only"},
    )
    assert r.status_code == 200
    assert r.json()["current_revision"]["content"]["remote_pref"] == "remote_only"


def test_target_roles_round_trip_y_preservacion(db):
    """Fase 2 cierre definitivo: target_roles viaja por la API, se preserva
    si se omite (C-3 intacto) y NO cambia el texto embebible."""
    factory, created = db
    pid, _vacs, token = _seed_writable(factory, created)
    url = f"/v1/profiles/{pid}"
    r = _api(
        factory,
        url,
        token=token,
        method="PUT",
        json_body={
            "title": "dev",
            "cv_text": "cv",
            "target_roles": ["Localization QA", "Content Reviewer"],
        },
    )
    assert r.status_code == 200
    c = r.json()["current_revision"]["content"]
    assert c["target_roles"] == ["Localization QA", "Content Reviewer"]
    hash_texto = r.json()["current_revision"]["text_hash"]

    # C-3 (solo CV): los roles se PRESERVAN
    r = _api(
        factory,
        url,
        token=token,
        method="PUT",
        json_body={"title": "dev", "cv_text": "cv"},
    )
    assert r.status_code == 200
    c = r.json()["current_revision"]["content"]
    assert c["target_roles"] == ["Localization QA", "Content Reviewer"]

    # cambiar SOLO roles: revisión nueva, MISMO text_hash (no re-embebe)
    r = _api(
        factory, url, token=token, method="PUT", json_body={"target_roles": ["QA Lead"]}
    )
    assert r.status_code == 200
    rev = r.json()["current_revision"]
    assert rev["content"]["target_roles"] == ["QA Lead"]
    assert rev["text_hash"] == hash_texto

    # cota de cantidad en la frontera
    r = _api(
        factory, url, token=token, method="PUT", json_body={"target_roles": ["r"] * 11}
    )
    assert r.status_code == 400  # contrato A-09: validación malformada = 400


def test_put_profile_cross_tenant_and_absent_404(db):
    """Ownership por tenant: el perfil de A escrito por B → 404 INDISTINGUIBLE
    de un perfil ausente (no revela existencia, como el GET)."""
    factory, created = db
    pid, _vacs, _tok = _seed_writable(factory, created)
    _cidb, _kidb, token_b = _issue(factory, created, "tenant-b", WRITE_SCOPES)

    r_cross = _api(
        factory,
        f"/v1/profiles/{pid}",
        token=token_b,
        method="PUT",
        json_body={"title": "hijack"},
    )
    r_absent = _api(
        factory,
        f"/v1/profiles/{uuid.uuid4()}",
        token=token_b,
        method="PUT",
        json_body={"title": "x"},
    )
    assert r_cross.status_code == r_absent.status_code == 404
    assert r_cross.json() == r_absent.json()
    # La escritura ajena NO ocurrió: el título del dueño sigue intacto.
    _cid, _kid, token_a = _issue(factory, created, "tenant-match", WRITE_SCOPES)
    assert (
        _api(factory, f"/v1/profiles/{pid}", token=token_a).json()["current_revision"][
            "content"
        ]["title"]
        == "python dev"
    )


def test_put_profile_requires_write_scope(db):
    """Matriz ruta→scope: credencial de solo-lectura sin profiles:write → 403."""
    factory, created = db
    pid, _vacs, _tok = _seed_writable(factory, created)
    _cid, _kid, ro = _issue(factory, created, "tenant-match", ALL_SCOPES)
    r = _api(
        factory, f"/v1/profiles/{pid}", token=ro, method="PUT", json_body={"title": "x"}
    )
    assert (r.status_code, r.json()["details"]["required_scope"]) == (
        403,
        "profiles:write",
    )


def test_put_profile_if_match_precondition_412(db):
    """Precondición optimista If-Match: con el ETag ACTUAL escribe (200);
    con un ETag OBSOLETO → 412 y la escritura no ocurre."""
    factory, created = db
    pid, _vacs, token = _seed_writable(factory, created)
    url = f"/v1/profiles/{pid}"
    stale = _api(factory, url, token=token).headers["etag"]

    r_ok = _api(
        factory,
        url,
        token=token,
        method="PUT",
        headers={"If-Match": stale},
        json_body={"title": "nuevo"},
    )
    assert r_ok.status_code == 200 and r_ok.headers["etag"] != stale

    r_stale = _api(
        factory,
        url,
        token=token,
        method="PUT",
        headers={"If-Match": stale},
        json_body={"title": "otro"},
    )
    assert (r_stale.status_code, r_stale.json()["code"]) == (412, "precondition_failed")
    assert (
        _api(factory, url, token=token).json()["current_revision"]["content"]["title"]
        == "nuevo"
    )  # 'otro' no se escribió

    # If-Match con validador DÉBIL del ETag ACTUAL (1ª rev.): RFC 9110 §13.1.1
    # exige comparación FUERTE → W/ nunca satisface la precondición ⇒ 412
    # (a diferencia de If-None-Match, que sí admite la débil).
    cur = _api(factory, url, token=token).headers["etag"]
    r_weak = _api(
        factory,
        url,
        token=token,
        method="PUT",
        headers={"If-Match": "W/" + cur},
        json_body={"title": "via-debil"},
    )
    assert (r_weak.status_code, r_weak.json()["code"]) == (412, "precondition_failed")


def test_idempotency_purge_removes_expired_only(db):
    """La tarea de purga (2º análisis C-API-W) borra SOLO las reservas
    caducadas — la ventana viva (con su cv_text en response) sobrevive."""
    from jobhunt_core.tasks.idempotency import purge_expired_task

    factory, created = db
    pid, _vacs, token = _seed_writable(factory, created)
    cid = created["consumers"][0]
    url = f"/v1/profiles/{pid}"
    # Reserva viva vía un PUT idempotente real (response con cv_text).
    _api(
        factory,
        url,
        token=token,
        method="PUT",
        headers={"Idempotency-Key": "live-key"},
        json_body={"title": "t", "cv_text": "curriculum"},
    )

    async def seed_expired():
        async with factory() as s:
            await s.execute(
                sa.text(
                    "INSERT INTO idempotency_records "
                    "(consumer_id, key, route, request_hash, response, expires_at) "
                    "VALUES (:c, 'old', 'PUT /v1/x', 'h', '{}'::jsonb, now() - interval '1 hour')"
                ),
                {"c": cid},
            )
            await s.commit()

    asyncio.run(seed_expired())
    res = purge_expired_task.apply().result
    assert res["deleted"] == 1  # solo la caducada

    async def count_live():
        async with factory() as s:
            return (
                await s.execute(
                    sa.text(
                        "SELECT count(*) FROM idempotency_records "
                        "WHERE consumer_id = :c AND key = 'live-key'"
                    ),
                    {"c": cid},
                )
            ).scalar_one()

    assert asyncio.run(count_live()) == 1  # la viva sobrevive


def test_idempotency_purge_is_bounded_per_pass(db, monkeypatch):
    """A-42: la purga horaria va acotada; lo que sobra cae en la pasada siguiente."""
    from jobhunt_core.config import settings
    from jobhunt_core.tasks.idempotency import purge_expired_task

    factory, created = db
    _seed_writable(factory, created)
    cid = created["consumers"][0]

    async def seed_expired():
        async with factory() as s:
            for key in ("old-1", "old-2"):
                await s.execute(
                    sa.text(
                        "INSERT INTO idempotency_records "
                        "(consumer_id, key, route, request_hash, response, expires_at) "
                        "VALUES (:c, :k, 'PUT /v1/x', 'h', '{}'::jsonb, "
                        "now() - interval '1 hour')"
                    ),
                    {"c": cid, "k": key},
                )
            await s.commit()

    asyncio.run(seed_expired())
    monkeypatch.setattr(settings, "CORE_RETENTION_MAX_ROWS", 1)
    assert purge_expired_task.apply().result["deleted"] == 1
    assert purge_expired_task.apply().result["deleted"] == 1
    assert purge_expired_task.apply().result["deleted"] == 0


def test_idempotency_same_key_replays_without_reexecution(db):
    """Idempotency-Key: el reintento con la MISMA key y MISMO cuerpo devuelve
    la respuesta GUARDADA sin re-ejecutar el handler — probado con una
    intervención externa entre ambas llamadas: si re-ejecutara, re-activaría la
    revisión (activación nueva); no lo hace."""
    factory, created = db
    pid, _vacs, token = _seed_writable(factory, created)
    url = f"/v1/profiles/{pid}"
    body = {"title": "idem-title", "skills": ["go"]}
    h = {"Idempotency-Key": "put-key-1"}

    r1 = _api(factory, url, token=token, method="PUT", headers=h, json_body=body)
    assert r1.status_code == 200

    # Intervención externa: activa OTRA revisión (la vigente deja de ser idem-title).
    async def bump():
        async with factory() as s:
            await profiles.save_profile_revision(
                s, uuid.UUID(str(pid)), {"title": "cambiado-por-fuera"}
            )
            await s.commit()

    asyncio.run(bump())
    before = _activation_count(factory, pid)

    r2 = _api(factory, url, token=token, method="PUT", headers=h, json_body=body)
    assert r2.status_code == 200
    assert r2.json() == r1.json() and r2.headers["etag"] == r1.headers["etag"]
    # G7-P3-2: BYTE A BYTE, no solo "el mismo objeto JSON" (Decisión 1, la que
    # cumplen los cuatro endpoints de C-4 vía `json_response`). En la 1ª
    # ejecución el cuerpo se serializa desde el dict del DTO (orden de
    # DECLARACIÓN) y en el replay se relee de la columna JSONB de
    # idempotency_records, que NO conserva el orden de claves (las reordena por
    # longitud y bytes). Sin canonicalizar, mismo ETag —`_etag_of` sí ordena—
    # con cuerpos DISTINTOS: un cliente que valide el cuerpo contra el ETag, o
    # que cachee por hash del cuerpo, ve una incoherencia.
    assert r2.content == r1.content
    # Respuesta GUARDADA (refleja el estado de r1, no la intervención externa).
    assert r2.json()["current_revision"]["content"]["title"] == "idem-title"
    # Y CERO re-ejecución: ninguna activación nueva.
    assert _activation_count(factory, pid) == before


def test_idempotency_different_key_reexecutes(db):
    """Key DISTINTA (o ausente) ⇒ ejecución nueva: la segunda escritura sí muta."""
    factory, created = db
    pid, _vacs, token = _seed_writable(factory, created)
    url = f"/v1/profiles/{pid}"
    r1 = _api(
        factory,
        url,
        token=token,
        method="PUT",
        headers={"Idempotency-Key": "k-a"},
        json_body={"title": "aaa"},
    )
    r2 = _api(
        factory,
        url,
        token=token,
        method="PUT",
        headers={"Idempotency-Key": "k-b"},
        json_body={"title": "bbb"},
    )
    assert r1.json()["current_revision"]["content"]["title"] == "aaa"
    assert r2.json()["current_revision"]["content"]["title"] == "bbb"


def test_idempotency_same_key_different_body_409(db):
    """Misma key + cuerpo DISTINTO ⇒ 409 idempotency_conflict; el estado no
    avanza al segundo cuerpo (la key ya está ligada al primero)."""
    factory, created = db
    pid, _vacs, token = _seed_writable(factory, created)
    url = f"/v1/profiles/{pid}"
    h = {"Idempotency-Key": "k-x"}
    r1 = _api(
        factory, url, token=token, method="PUT", headers=h, json_body={"title": "one"}
    )
    assert r1.status_code == 200
    r2 = _api(
        factory, url, token=token, method="PUT", headers=h, json_body={"title": "two"}
    )
    assert (r2.status_code, r2.json()["code"]) == (409, "idempotency_conflict")
    assert (
        _api(factory, url, token=token).json()["current_revision"]["content"]["title"]
        == "one"
    )


def test_idempotency_concurrent_same_key_single_execution(db):
    """Dos requests SIMULTÁNEOS con la misma key: el candado (PK natural +
    espera acotada en el INSERT ON CONFLICT) garantiza UNA sola ejecución;
    ambos devuelven la MISMA respuesta."""
    factory, created = db
    pid, _vacs, token = _seed_writable(factory, created)
    url = f"/v1/profiles/{pid}"
    body = {"title": "concurrent", "skills": ["rust"]}
    h = {"Authorization": f"Bearer {token}", "Idempotency-Key": "k-conc"}

    calls = {"n": 0}
    orig = profiles.save_profile_revision

    async def counting(*a, **k):
        calls["n"] += 1
        return await orig(*a, **k)

    async def go():
        from httpx import ASGITransport, AsyncClient

        from jobhunt_core.api import deps
        from jobhunt_core.api.main import app

        async def override_session():
            async with factory() as s:
                yield s

        app.dependency_overrides[deps.get_session] = override_session
        profiles.save_profile_revision = counting
        try:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                return await asyncio.gather(
                    client.put(url, json=body, headers=h),
                    client.put(url, json=body, headers=h),
                )
        finally:
            profiles.save_profile_revision = orig
            app.dependency_overrides.clear()

    r1, r2 = asyncio.run(go())
    assert {r1.status_code, r2.status_code} == {200}
    assert r1.json() == r2.json() and r1.headers["etag"] == r2.headers["etag"]
    assert calls["n"] == 1  # UNA ejecución pese a la key compartida


def test_idempotency_reservation_wait_bounded_by_lock_timeout(db, monkeypatch):
    """P1 rev. externa C-API-W: si el DUEÑO de la reserva se cuelga (handler que
    no cierra su transacción), un 2º request con la MISMA key NO bloquea sine
    die — lock_timeout vence, la espera aborta y devuelve 409
    idempotency_in_progress, liberando el worker. El dueño acaba (tarde) con 200."""
    monkeypatch.setattr(settings, "CORE_IDEMPOTENCY_LOCK_TIMEOUT_MS", 200)
    factory, created = db
    pid, _vacs, token = _seed_writable(factory, created)
    url = f"/v1/profiles/{pid}"
    body = {"title": "colgado"}
    h = {"Authorization": f"Bearer {token}", "Idempotency-Key": "k-held"}

    orig = profiles.save_profile_revision

    async def hanging(*a, **k):
        # El dueño retiene la reserva MÁS que el lock_timeout (200ms).
        await asyncio.sleep(1.0)
        return await orig(*a, **k)

    async def go():
        from httpx import ASGITransport, AsyncClient

        from jobhunt_core.api import deps
        from jobhunt_core.api.main import app

        async def override_session():
            async with factory() as s:
                yield s

        app.dependency_overrides[deps.get_session] = override_session
        profiles.save_profile_revision = hanging
        try:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                # El 1º reserva y se cuelga; el 2º (con ventaja de reserva) choca
                # con la fila bloqueada y debe vencer por lock_timeout.
                first = asyncio.create_task(client.put(url, json=body, headers=h))
                await asyncio.sleep(0.15)  # deja que el 1º inserte la reserva
                second = await client.put(url, json=body, headers=h)
                return await first, second
        finally:
            profiles.save_profile_revision = orig
            app.dependency_overrides.clear()

    r1, r2 = asyncio.run(go())
    assert r1.status_code == 200  # el dueño acaba (tarde) y commitea
    assert (r2.status_code, r2.json()["code"]) == (409, "idempotency_in_progress")


def test_erase_gdpr_removes_applications_and_saved_searches(db):
    """DoD C-API-W: con el escritor activo, el erase GDPR (_erase_profile_graph
    / _ERASE_TABLES) arrastra applications + saved_searches (FK a profiles SIN
    CASCADE) — si no, el DELETE del perfil fallaría."""
    from jobhunt_core.erasure import _erase_profile_graph as erase_shadow_profile

    factory, created = db
    pid, vacs, _tok = _seed_matches(factory, created)
    vid = vacs["backend python"]

    async def seed_durables():
        async with factory() as s:
            ref, cname = (
                await s.execute(
                    sa.text(
                        "SELECT p.external_ref, c.name FROM profiles p "
                        "JOIN consumers c ON c.id = p.consumer_id WHERE p.id = :p"
                    ),
                    {"p": pid},
                )
            ).one()
            await s.execute(
                sa.text(
                    "INSERT INTO applications (profile_id, vacancy_id, status) "
                    "VALUES (:p, :v, 'applied')"
                ),
                {"p": pid, "v": vid},
            )
            await s.execute(
                sa.text(
                    "INSERT INTO saved_searches (profile_id, name) "
                    "VALUES (:p, 'remote python')"
                ),
                {"p": pid},
            )
            await s.commit()
            return ref, cname

    ref, cname = asyncio.run(seed_durables())

    async def do_erase():
        async with factory() as s:
            erased = await erase_shadow_profile(s, ref, consumer_name=cname)
            await s.commit()
            return erased

    assert asyncio.run(do_erase()) == pid

    async def counts():
        async with factory() as s:
            out = []
            for q in (
                "SELECT count(*) FROM applications WHERE profile_id = :p",
                "SELECT count(*) FROM saved_searches WHERE profile_id = :p",
                "SELECT count(*) FROM profiles WHERE id = :p",
            ):
                out.append((await s.execute(sa.text(q), {"p": pid})).scalar_one())
            return tuple(out)

    assert asyncio.run(counts()) == (0, 0, 0)


def test_idempotency_purge_race_reserves_again_instead_of_500(db):
    """Regresión G2-P3-3: en el camino de CONFLICTO, el `INSERT ... ON CONFLICT
    DO NOTHING` NO bloquea la fila existente, así que la purga (beat horario)
    puede borrar la reserva CADUCADA y commitear entre ese INSERT y el SELECT
    posterior (READ COMMITTED: snapshot nuevo por sentencia) — el `.one()`
    lanzaba NoResultFound ⇒ 500 internal_error al cliente. Con la fila purgada
    la key quedó LIBRE: la reserva se reintenta y la petición se EJECUTA."""
    from jobhunt_core.api.deps import Principal
    from jobhunt_core.api.idempotency import run_idempotent

    factory, created = db
    cid, _kid, _token = _issue(factory, created, "tenant-race", ALL_SCOPES)
    route, key = "POST /v1/race", "k-race"

    class _PurgeAfterReserve:
        """Proxy de sesión: ejecuta la purga en OTRA conexión JUSTO después del
        INSERT-reserva, que es la ventana exacta de la carrera."""

        def __init__(self, inner):
            self._inner = inner
            self._fired = False

        def __getattr__(self, name):
            return getattr(self._inner, name)

        async def execute(self, statement, *args, **kwargs):
            result = await self._inner.execute(statement, *args, **kwargs)
            if not self._fired and "ON CONFLICT (consumer_id, key, route)" in str(
                statement
            ):
                self._fired = True
                async with factory() as purger:
                    await purger.execute(
                        sa.text(
                            "DELETE FROM idempotency_records WHERE expires_at < now()"
                        )
                    )
                    await purger.commit()
            return result

    calls = {"n": 0}

    async def handler():
        calls["n"] += 1
        return 201, {"ok": True}

    async def go():
        async with factory() as s:  # reserva CADUCADA ya commiteada
            await s.execute(
                sa.text(
                    "INSERT INTO idempotency_records "
                    "(consumer_id, key, route, request_hash, response, expires_at) "
                    "VALUES (:c, :k, :r, 'h0', '{\"status\": 200, \"body\": {}}'::jsonb, "
                    " now() - interval '1 second')"
                ),
                {"c": cid, "k": key, "r": route},
            )
            await s.commit()
        async with factory() as s:
            return await run_idempotent(
                _PurgeAfterReserve(s),
                Principal(cid, tuple(ALL_SCOPES)),
                route,
                "h1",
                key,
                handler,
            )

    status, payload = asyncio.run(go())  # antes: NoResultFound → 500
    assert (status, payload) == (201, {"ok": True})
    assert calls["n"] == 1  # ejecución NORMAL, no un 500 ni una doble ejecución


def test_g7_put_profile_rechaza_cuerpo_no_almacenable(db):
    """REGRESIÓN G7-P3-1, tercera boca de la misma clase: el CV del PUT entero
    va a un `CAST(:content AS jsonb)` (`profiles.save_profile_revision`), así
    que un NUL en `cv_text` o en un `skill` —que el `json.loads` de Starlette
    decodifica desde `\\u0000` sin rechistar y ningún `max_length` filtra—
    daba un 500 por entrada de usuario. La regla es de FRONTERA y vale para
    todo endpoint de escritura, no solo para los dos que la auditoría nombró.
    (Aquí no se prueba `NaN`: `ProfileWriteDTO` no tiene ningún campo de tipo
    libre por el que pudiera entrar un float; ese lado lo cubre `filters` en
    test_integration_api_saved_searches.)"""
    factory, created = db
    pid, _vacs, token = _seed_writable(factory, created)
    url = f"/v1/profiles/{pid}"
    antes = _api(factory, url, token=token).json()["current_revision"]

    for cuerpo in (
        {"title": "t", "cv_text": "a\x00b"},
        {"title": "t", "cv_text": "sano", "skills": ["py", "p\x00g"]},
    ):
        r = _api(factory, url, token=token, method="PUT", json_body=cuerpo)
        assert (r.status_code, r.json()["code"]) == (400, "invalid_json"), r.text

    # Ninguna de las dos creó revisión: la vigente sigue siendo la de antes.
    assert _api(factory, url, token=token).json()["current_revision"] == antes
