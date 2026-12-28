"""#106-#107: filtros de admisión compartidos — al descargar y sobre lo almacenado."""

import asyncio
import os
import uuid

import httpx
import pytest
import sqlalchemy as sa

from jobhunt_core import admission_filters
from jobhunt_core.config import settings
from jobhunt_core.harvest.admission import filter_listings
from jobhunt_core.harvest.providers import native_isp_workday
from jobhunt_core.harvest.provider import BaseProvider
from jobhunt_core.harvest.runner import run_scope
from jobhunt_core.harvest.types import FetchResult
from jobhunt_core.tasks import admission as task
from jobhunt_core.tests import test_integration_api as api
from jobhunt_core.tests.test_integration_api import db  # noqa: F401
from jobhunt_core.tests.test_integration_harvest import CollectSink
from jobhunt_core.tests.test_integration_matching import _listing

pytestmark = pytest.mark.skipif(
    not os.getenv("CORE_ADMIN_DATABASE_URL"), reason="requires isolated PostgreSQL"
)

WRITE = ["profiles:write", "vacancies:read"]


def sql(factory, statement, **params):
    async def run():
        async with factory() as session:
            result = await session.execute(sa.text(statement), params)
            await session.commit()
            return result.mappings().all() if result.returns_rows else None

    return asyncio.run(run())


@pytest.fixture
def enabled(monkeypatch, db):  # noqa: F811  (la fixture, no una redefinición)
    """Ajuste encendido, encolado capturado y la lista GLOBAL vaciada al salir."""
    factory, _ = db
    monkeypatch.setattr(settings, "CORE_ADMISSION_FILTERS_ENABLED", True)
    # Con cinco vacantes en la base, retirar una ya es el 20 %. El tope tiene
    # su propio test.
    monkeypatch.setattr(admission_filters, "MAX_ARCHIVE_SHARE", 1.0)
    queued = []
    monkeypatch.setattr(
        task.apply_filters_task, "apply_async", lambda *a, **k: queued.append(1)
    )
    yield queued
    sql(factory, "DELETE FROM admission_filters")


def apply(factory):
    return asyncio.run(task._apply_impl(session_factory=factory))


def put(factory, token, patterns, **extra):
    return api._api(
        factory,
        "/v1/admission-filters",
        token=token,
        method="PUT",
        json_body={"patterns": patterns, **extra},
    )


def vacancy(factory, vid):
    return sql(
        factory,
        "SELECT v.archived_at, v.archived_reason, "
        "(SELECT count(*) FROM source_listing_incarnations i "
        " WHERE i.vacancy_id = v.id AND i.ended_at IS NULL) AS active "
        "FROM vacancies v WHERE v.id = :v",
        v=vid,
    )[0]


def link_to_school(factory, pid, vid):
    """Vincula la vacante a un colegio vigilado; devuelve su limpieza."""
    school, monitor, detail = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    cid = sql(factory, "SELECT consumer_id FROM profiles WHERE id=:p", p=pid)[0][
        "consumer_id"
    ]
    sql(
        factory,
        "INSERT INTO schools(id,school_key,name,country) VALUES (:i,:k,'ADM','CH')",
        i=school,
        k=f"CH:adm-{school.hex[:8]}",
    )
    sql(
        factory,
        "INSERT INTO school_monitors(id,consumer_id,school_id,external_ref,settings) "
        "VALUES (:i,:c,:s,'adm','{}'::jsonb)",
        i=monitor,
        c=cid,
        s=school,
    )
    sql(
        factory,
        "INSERT INTO school_job_details(id,monitor_id,consumer_id,source_ref,"
        "vacancy_id,metadata) VALUES (:i,:m,:c,'ref',:v,'{}'::jsonb)",
        i=detail,
        m=monitor,
        c=cid,
        v=vid,
    )

    def cleanup():
        sql(factory, "DELETE FROM school_job_details WHERE id=:i", i=detail)
        sql(factory, "DELETE FROM school_monitors WHERE id=:i", i=monitor)
        sql(factory, "DELETE FROM schools WHERE id=:i", i=school)

    return cleanup


def test_filter_archives_what_nobody_keeps_and_removing_it_restores_only_its_own(
    db,  # noqa: F811
    enabled,
):
    factory, created = db
    tok = "adm" + uuid.uuid4().hex[:8]
    titles = (
        f"{tok} junior",
        f"{tok} saved",
        f"{tok} closed",
        f"{tok} school",
        "unrelated role",
    )
    pid, vacs, _ = api._seed_matches(factory, created, titles=titles)
    _, _, token = api._issue(factory, created, "tenant-adm", WRITE)
    junior, saved, closed, school_vac, other = (vacs[t] for t in titles)
    school_link = link_to_school(factory, pid, school_vac)
    sql(
        factory,
        "INSERT INTO profile_vacancy_state (profile_id, vacancy_id, saved_at) "
        "VALUES (:p, :v, now()) ON CONFLICT (profile_id, vacancy_id) "
        "DO UPDATE SET saved_at = now()",
        p=pid,
        v=saved,
    )
    # Archivada por el ciclo normal: no es del filtro y no debe "restaurarse".
    sql(
        factory,
        "UPDATE source_listing_incarnations SET ended_at = now() WHERE vacancy_id=:v",
        v=closed,
    )
    sql(factory, "UPDATE vacancies SET archived_at = now() WHERE id=:v", v=closed)

    preview = api._api(
        factory,
        "/v1/admission-filters/preview",
        token=token,
        method="POST",
        json_body={"pattern": tok.upper()},
    )
    assert preview.status_code == 200
    assert preview.json()["would_archive"] == 1
    assert preview.json()["kept_by_user_state"] == 1
    assert vacancy(factory, junior)["archived_at"] is None, "previsualizar no cambia"

    r = put(factory, token, [tok])
    assert r.status_code == 200 and r.json()["added"] == 1 and enabled == [1]
    fid = r.json()["filters"][0]["id"]
    assert apply(factory)["archived"] >= 1

    assert vacancy(factory, junior)["archived_reason"] == f"filter:{fid}"
    assert vacancy(factory, junior)["active"] == 0, "archivada ⇒ sin encarnación"
    assert vacancy(factory, saved)["archived_at"] is None, "la conserva un usuario"
    assert vacancy(factory, other)["archived_at"] is None
    assert vacancy(factory, school_vac)["archived_at"] is None, "colegios: nunca"

    r = put(factory, token, [])
    assert r.json()["removed"] == 1
    apply(factory)
    restored = vacancy(factory, junior)
    assert restored["archived_at"] is None and restored["archived_reason"] is None
    assert restored["active"] == 1, "se reabre la encarnación que cerró el filtro"
    assert vacancy(factory, closed)["archived_at"] is not None, "sólo lo suyo"
    school_link()


def test_short_patterns_are_rejected_and_writing_needs_scope(db, enabled):  # noqa: F811
    factory, created = db
    _, _, token = api._issue(factory, created, "tenant-adm", WRITE)
    _, _, reader = api._issue(factory, created, "tenant-adm", ["vacancies:read"])

    assert put(factory, token, ["dev"]).status_code == 400
    assert put(factory, token, ["  dev  "]).status_code == 400
    short = api._api(
        factory,
        "/v1/admission-filters/preview",
        token=token,
        method="POST",
        json_body={"pattern": "ai"},
    )
    assert short.status_code == 400
    assert put(factory, reader, ["praktikum"]).status_code == 403
    listed = api._api(factory, "/v1/admission-filters", token=reader)
    assert listed.status_code == 200 and listed.json()["filters"] == []
    assert enabled == []


def test_disabled_setting_touches_nothing(db, enabled, monkeypatch):  # noqa: F811
    factory, created = db
    tok = "adm" + uuid.uuid4().hex[:8]
    _pid, vacs, _ = api._seed_matches(factory, created, titles=(f"{tok} x", "y"))
    sql(
        factory,
        "INSERT INTO admission_filters (kind, pattern) VALUES ('title_contains', :p)",
        p=tok,
    )
    monkeypatch.setattr(settings, "CORE_ADMISSION_FILTERS_ENABLED", False)
    assert apply(factory) == {"status": "disabled"}
    assert vacancy(factory, vacs[f"{tok} x"])["archived_at"] is None


class Provider(BaseProvider):
    name = "arbeitnow"

    def __init__(self, listings):
        self.listings = listings

    async def fetch_new(self, params, cursor, http):
        return FetchResult(self.listings, {"complete_feed": True})


def test_download_drops_filtered_listings_and_counts_them(db, enabled):  # noqa: F811
    factory, created = db
    tok = "adm" + uuid.uuid4().hex[:8]
    source_id, scope_id = uuid.uuid4(), uuid.uuid4()
    created["sources"].append(source_id)
    created["scopes"].append(scope_id)
    sql(
        factory,
        "INSERT INTO sources (id, name, tier) VALUES (:i, 'arbeitnow', 0)",
        i=source_id,
    )
    sql(
        factory,
        "INSERT INTO harvest_scopes (id, source_id, params, tier) "
        "VALUES (:i, :s, '{}'::jsonb, 0)",
        i=scope_id,
        s=source_id,
    )
    sql(
        factory,
        "INSERT INTO admission_filters (kind, pattern) VALUES ('title_contains', :p)",
        p=tok,
    )
    hit, keep = (
        _listing("hit", f"Senior {tok.upper()} role"),
        _listing("keep", "python dev"),
    )
    sink = CollectSink()

    async def run():
        async with httpx.AsyncClient() as http:
            return await run_scope(
                str(scope_id), Provider((hit, keep)), sink, http, factory
            )

    asyncio.run(run())
    assert sink.batches[0][1] == (keep,)
    cursor = sql(
        factory, "SELECT cursor FROM source_scope_state WHERE scope_id=:s", s=scope_id
    )[0]["cursor"]
    assert cursor["_admission"]["filtered_shared"] == 1


def test_school_sources_are_never_filtered(db, enabled):  # noqa: F811
    factory, _ = db
    tok = "adm" + uuid.uuid4().hex[:8]
    sql(
        factory,
        "INSERT INTO admission_filters (kind, pattern) VALUES ('title_contains', :p)",
        p=tok,
    )
    result = FetchResult((_listing("s", f"{tok} Lehrperson"),), {})

    async def run(source):
        async with factory() as session:
            return await filter_listings(session, source, result)

    # Control: la misma oferta en una fuente normal SÍ se filtra; así el test
    # no pasa porque la fuente carezca de extractor de identidad.
    assert asyncio.run(run("arbeitnow")).listings == ()
    assert asyncio.run(run(native_isp_workday.SOURCE_NAME)) is result


def test_download_and_archive_agree_on_a_monitored_school_vacancy(db, enabled):  # noqa: F811
    """R-04: la vacante de un colegio vigilado que llega por una fuente GENERAL
    sobrevive igual a los dos caminos. Si la descarga la descarta, deja de
    refrescarse y la acaba cerrando el barrido por ausencia."""
    factory, created = db
    tok = "adm" + uuid.uuid4().hex[:8]
    titles = (f"{tok} school", f"{tok} plain")
    pid, vacs, _ = api._seed_matches(factory, created, titles=titles)
    school_link = link_to_school(factory, pid, vacs[titles[0]])
    sql(
        factory,
        "INSERT INTO admission_filters (kind, pattern) VALUES ('title_contains', :p)",
        p=tok,
    )
    stored = {
        r["title"]: r
        for r in sql(
            factory,
            "SELECT o.content->>'title' AS title, s.name AS source, sl.external_id "
            "FROM vacancies v JOIN offer_revisions o ON o.id = v.current_offer_revision_id "
            "JOIN source_listing_incarnations i ON i.id = v.primary_incarnation_id "
            "JOIN source_listings sl ON sl.id = i.source_listing_id "
            "JOIN sources s ON s.id = sl.source_id WHERE v.id = ANY(:v)",
            v=list(vacs.values()),
        )
    }
    assert not stored[titles[0]]["source"].startswith("swiss_schools_")
    rows = tuple(_listing(stored[t]["external_id"], t) for t in titles)

    async def download():
        async with factory() as session:
            return await filter_listings(
                session, stored[titles[0]]["source"], FetchResult(rows, {})
            )

    kept_on_download = {r.external_id for r in asyncio.run(download()).listings}
    apply(factory)
    kept_on_archive = {
        stored[t]["external_id"]
        for t in titles
        if vacancy(factory, vacs[t])["archived_at"] is None
    }
    school_link()
    assert kept_on_archive == {stored[titles[0]]["external_id"]}
    assert kept_on_download == kept_on_archive


def test_repeating_the_same_put_queues_the_task_again(db, enabled):  # noqa: F811
    """R-10: si el encolado se perdió, repetir el PUT debe volver a aplicarlo."""
    factory, created = db
    _, _, token = api._issue(factory, created, "tenant-adm", WRITE)
    pattern = "adm" + uuid.uuid4().hex[:8]
    assert put(factory, token, [pattern]).json()["added"] == 1
    again = put(factory, token, [pattern])
    assert again.json()["added"] == again.json()["removed"] == 0
    assert enabled == [1, 1]


def test_restored_vacancy_survives_the_absence_sweep(db, enabled):  # noqa: F811
    """R-11: lo restaurado no lo cierra D7 por el tiempo que estuvo filtrado
    (archivado sin motivo, la purga lo borraría)."""
    from jobhunt_core.archive import close_disappeared

    factory, created = db
    tok = "adm" + uuid.uuid4().hex[:8]
    title = f"{tok} role"
    _pid, vacs, _ = api._seed_matches(factory, created, titles=(title,))
    _, _, token = api._issue(factory, created, "tenant-adm", WRITE)
    put(factory, token, [tok])
    apply(factory)
    # Mientras estuvo filtrada, su fuente completó tres barridos exhaustivos.
    sql(
        factory,
        "UPDATE source_listing_incarnations SET last_seen_at = now() - interval '2 days' "
        "WHERE vacancy_id = :v",
        v=vacs[title],
    )
    sql(
        factory,
        "INSERT INTO source_scope_state (scope_id, exhaustive_sweep_at) "
        "SELECT hs.id, ARRAY[now(), now(), now()] FROM harvest_scopes hs "
        "WHERE hs.source_id IN (SELECT sl.source_id FROM source_listings sl "
        " JOIN source_listing_incarnations i ON i.source_listing_id = sl.id "
        " WHERE i.vacancy_id = :v) ON CONFLICT (scope_id) DO UPDATE "
        "SET exhaustive_sweep_at = EXCLUDED.exhaustive_sweep_at",
        v=vacs[title],
    )
    put(factory, token, [])
    apply(factory)

    async def sweep():
        async with factory() as session:
            return await close_disappeared(session)

    assert asyncio.run(sweep())["cerradas_desaparecidas"] == 0
    assert vacancy(factory, vacs[title])["archived_at"] is None
    assert vacancy(factory, vacs[title])["active"] == 1


def test_put_rejects_new_patterns_that_archive_too_much(db, enabled, monkeypatch):  # noqa: F811
    """El tope cuenta sólo lo que AÑADEN los patrones nuevos: una lista que ya
    está por encima se puede seguir recortando."""
    factory, created = db
    tok = "adm" + uuid.uuid4().hex[:8]
    api._seed_matches(
        factory, created, titles=(f"{tok} aaaa", f"{tok} bbbb", "one", "two")
    )
    _, _, token = api._issue(factory, created, "tenant-adm", WRITE)
    active = sql(
        factory,
        "SELECT count(*) AS n FROM vacancies "
        "WHERE archived_at IS NULL AND merged_into IS NULL",
    )[0]["n"]
    # Cabe una de las dos, no las dos.
    monkeypatch.setattr(admission_filters, "MAX_ARCHIVE_SHARE", 1.5 / active)

    refused = put(factory, token, [f"{tok} aaaa", f"{tok} bbbb"])
    assert refused.status_code == 422
    body = refused.json()
    assert body["code"] == "filter_too_broad"
    assert body["details"] == {"would_archive": 2, "active": active}
    assert enabled == [] and sql(factory, "SELECT 1 FROM admission_filters") == []

    assert put(factory, token, [f"{tok} aaaa"]).status_code == 200
    # El primero ya está declarado: sólo suma el nuevo.
    assert put(factory, token, [f"{tok} aaaa", f"{tok} bbbb"]).status_code == 200
    monkeypatch.setattr(admission_filters, "MAX_ARCHIVE_SHARE", 0.0)
    assert put(factory, token, [f"{tok} bbbb"]).json()["removed"] == 1


def test_put_records_the_declaring_profile_when_sent(db, enabled):  # noqa: F811
    factory, created = db
    tok = "adm" + uuid.uuid4().hex[:8]
    own, vacs, _ = api._seed_matches(factory, created, titles=("one",))
    _, _, token = api._issue(factory, created, "tenant-match", WRITE)
    _, _, stranger = api._issue(factory, created, "tenant-other", WRITE)

    assert put(factory, stranger, [tok], profile_id=str(own)).status_code == 404
    assert put(factory, token, [f"{tok} anon"]).status_code == 200
    both = put(factory, token, [f"{tok} anon", f"{tok} mine"], profile_id=str(own))
    assert both.status_code == 200
    rows = sql(factory, "SELECT pattern, declared_by FROM admission_filters")
    assert {r["pattern"]: r["declared_by"] for r in rows} == {
        f"{tok} anon": None,
        f"{tok} mine": own,
    }
