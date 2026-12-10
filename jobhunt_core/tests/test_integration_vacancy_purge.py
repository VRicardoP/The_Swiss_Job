"""#105: purga física de archivadas — qué borra, qué protege y en qué modo."""

import asyncio
import hashlib
import os
import uuid

import pytest

from jobhunt_core.config import settings
from jobhunt_core.tasks import maintenance
from jobhunt_core.tests import test_integration_api as api
from jobhunt_core.tests.test_integration_admission_filters import link_to_school, sql
from jobhunt_core.tests.test_integration_api import db  # noqa: F401

pytestmark = pytest.mark.skipif(
    not os.getenv("CORE_ADMIN_DATABASE_URL"), reason="requires isolated PostgreSQL"
)

KINDS = (
    "closed",
    "saved",
    "document",
    "school",
    "winner",
    "loser",
    "logged",
    "filter_recent",
    "filter_old",
    "filter_removed",
    "active",
)


def archive(factory, vid, reason=None, hours_ago=0):
    sql(
        factory,
        "UPDATE source_listing_incarnations SET ended_at = now() "
        "WHERE vacancy_id = :v AND ended_at IS NULL",
        v=vid,
    )
    sql(
        factory,
        "UPDATE vacancies SET archived_at = now() - make_interval(hours => :h), "
        "archived_reason = :r WHERE id = :v",
        v=vid,
        r=reason,
        h=hours_ago,
    )


def graph(factory, vid):
    """Filas que cuelgan de la vacante, por tabla."""
    row = sql(
        factory,
        "SELECT (SELECT count(*) FROM vacancies WHERE id=:v) AS vacancies, "
        "(SELECT count(*) FROM offer_revisions WHERE vacancy_id=:v) AS revisions, "
        "(SELECT count(*) FROM offer_revision_sources WHERE vacancy_id=:v) AS ors, "
        "(SELECT count(*) FROM source_listing_incarnations WHERE vacancy_id=:v) "
        "  AS incarnations, "
        "(SELECT count(*) FROM source_listing_revisions r "
        "  JOIN source_listing_incarnations i ON i.id = r.incarnation_id "
        "  WHERE i.vacancy_id=:v) AS listing_revisions, "
        "(SELECT count(*) FROM match_evaluations WHERE vacancy_id=:v) AS evals, "
        "(SELECT count(*) FROM profile_vacancy_state WHERE vacancy_id=:v) AS state, "
        "(SELECT count(*) FROM saved_search_observations WHERE vacancy_id=:v) "
        "  AS observations, "
        "(SELECT count(*) FROM dedup_candidates "
        "  WHERE vacancy_a=:v OR vacancy_b=:v) AS dedup",
        v=vid,
    )[0]
    return dict(row)


@pytest.fixture
def seeded(db):  # noqa: F811  (la fixture, no una redefinición)
    factory, created = db
    tok = "prg" + uuid.uuid4().hex[:8]
    titles = tuple(f"{tok} {kind}" for kind in KINDS)
    pid, by_title, _ = api._seed_matches(factory, created, titles=titles)
    vac = {kind: by_title[f"{tok} {kind}"] for kind in KINDS}
    cleanups = []
    # Sembrar puede fallar a medias: lo ya creado se limpia igual.
    try:
        sql(
            factory,
            "UPDATE profile_vacancy_state SET saved_at = now() "
            "WHERE profile_id=:p AND vacancy_id=:v",
            p=pid,
            v=vac["saved"],
        )
        sql(
            factory,
            "INSERT INTO generated_documents (id, profile_id, offer_revision_id, "
            "doc_type, content, output_hash) SELECT gen_random_uuid(), :p, "
            "current_offer_revision_id, 'cv', 'x', :h FROM vacancies WHERE id=:v",
            p=pid,
            v=vac["document"],
            h=hashlib.sha256(b"x").hexdigest(),
        )
        cleanups.append(link_to_school(factory, pid, vac["school"]))
        log = sql(
            factory,
            "INSERT INTO merge_log (winner_id, loser_id, actor) "
            "VALUES (:w, :l, 'test') RETURNING id",
            w=vac["winner"],
            l=vac["loser"],
        )[0]["id"]
        # Una fila de `merge_log` sin `merged_into` (p. ej. una fusión
        # deshecha): `winner_id` es NO ACTION y borrarla haría fallar el lote.
        logged = sql(
            factory,
            "INSERT INTO merge_log (winner_id, loser_id, actor) "
            "VALUES (:w, :l, 'test') RETURNING id",
            w=vac["logged"],
            l=vac["active"],
        )[0]["id"]
        sql(
            factory,
            "UPDATE vacancies SET merged_into=:w WHERE id=:l",
            w=vac["winner"],
            l=vac["loser"],
        )
        cleanups.append(
            lambda: (
                sql(
                    factory,
                    "UPDATE vacancies SET merged_into=NULL WHERE id=:l",
                    l=vac["loser"],
                ),
                sql(
                    factory, "DELETE FROM merge_log WHERE id = ANY(:i)", i=[log, logged]
                ),
            )
        )
        # Lo que cuelga de `closed` sin clave foránea o desde otras tablas: una
        # observación de búsqueda y un candidato de dedup frente a una activa.
        search = sql(
            factory,
            "INSERT INTO saved_searches (profile_id, name) VALUES (:p, :n) RETURNING id",
            p=pid,
            n=tok,
        )[0]["id"]
        sql(
            factory,
            "INSERT INTO saved_search_execution (saved_search_id, contract, notify_since) "
            "VALUES (:s, 'swissjob-v1', now())",
            s=search,
        )
        sql(
            factory,
            "INSERT INTO saved_search_observations (saved_search_id, vacancy_id, matched) "
            "VALUES (:s, :v, true)",
            s=search,
            v=vac["closed"],
        )
        sql(
            factory,
            "INSERT INTO dedup_candidates (vacancy_a, vacancy_b) VALUES (:a, :b)",
            a=vac["closed"],
            b=vac["active"],
        )
        cleanups.append(
            lambda: sql(
                factory,
                "DELETE FROM dedup_candidates WHERE vacancy_a = ANY(:v) OR vacancy_b = ANY(:v)",
                v=list(vac.values()),
            )
        )

        filters = {
            name: sql(
                factory,
                "INSERT INTO admission_filters (kind, pattern) "
                "VALUES ('title_contains', :p) RETURNING id",
                p=f"{tok}-{name}",
            )[0]["id"]
            for name in ("recent", "old")
        }
        cleanups.append(
            lambda: sql(
                factory,
                "DELETE FROM admission_filters WHERE id = ANY(:i)",
                i=list(filters.values()),
            )
        )
        for kind in (
            "closed",
            "saved",
            "document",
            "school",
            "winner",
            "loser",
            "logged",
        ):
            archive(factory, vac[kind])
        archive(
            factory, vac["filter_recent"], f"filter:{filters['recent']}", hours_ago=1
        )
        archive(factory, vac["filter_old"], f"filter:{filters['old']}", hours_ago=25)
        archive(factory, vac["filter_removed"], f"filter:{uuid.uuid4()}", hours_ago=25)

        yield factory, vac
    finally:
        for cleanup in reversed(cleanups):
            cleanup()


def purge(factory, monkeypatch, mode):
    monkeypatch.setattr(settings, "CORE_VACANCY_PURGE_MODE", mode)
    return asyncio.run(maintenance._purge_vacancies(session_factory=factory))


def test_purge_deletes_the_whole_graph_and_only_the_candidates(seeded, monkeypatch):
    factory, vac = seeded
    listing = sql(
        factory,
        "SELECT source_listing_id AS id FROM source_listing_incarnations WHERE vacancy_id=:v",
        v=vac["closed"],
    )[0]["id"]
    text_hash = sql(
        factory,
        "SELECT o.text_hash FROM vacancies v "
        "JOIN offer_revisions o ON o.id = v.current_offer_revision_id WHERE v.id=:v",
        v=vac["closed"],
    )[0]["text_hash"]
    assert graph(factory, vac["closed"])["observations"] == 1
    assert (
        sql(
            factory,
            "SELECT count(*) AS n FROM offer_embeddings WHERE text_hash=:h",
            h=text_hash,
        )[0]["n"]
        >= 1
    )

    result = purge(factory, monkeypatch, "on")
    assert result["mode"] == "on" and result["deleted"]["vacancies"] >= 2

    for kind in ("closed", "filter_old"):
        assert set(graph(factory, vac[kind]).values()) == {0}, kind
    assert (
        sql(
            factory, "SELECT count(*) AS n FROM source_listings WHERE id=:i", i=listing
        )[0]["n"]
        == 0
    )
    assert (
        sql(
            factory,
            "SELECT count(*) AS n FROM offer_embeddings WHERE text_hash=:h",
            h=text_hash,
        )[0]["n"]
        == 0
    )
    for kind in (
        "saved",
        "document",
        "school",
        "winner",
        "loser",
        "logged",
        "filter_recent",
        "filter_removed",
        "active",
    ):
        assert graph(factory, vac[kind])["vacancies"] == 1, kind
        assert graph(factory, vac[kind])["revisions"] >= 1, kind


def test_dry_run_counts_and_deletes_nothing(seeded, monkeypatch):
    factory, vac = seeded
    result = purge(factory, monkeypatch, "dry_run")
    assert result["mode"] == "dry_run" and "deleted" not in result
    assert result["purgeable_closed"] >= 1 and result["purgeable_filtered"] >= 1
    assert result["kept_by_user_state"] >= 2
    assert all(graph(factory, v)["vacancies"] == 1 for v in vac.values())
    assert purge(factory, monkeypatch, "off") == {"mode": "off"}


def test_small_batches_converge_to_the_same_result(seeded, monkeypatch):
    """Cortada a lotes de una vacante, la purga sigue donde lo dejó."""
    factory, vac = seeded
    monkeypatch.setattr(maintenance.vacancy_purge, "PURGE_BATCH", 1)
    purge(factory, monkeypatch, "on")
    assert graph(factory, vac["closed"])["vacancies"] == 0
    assert graph(factory, vac["filter_old"])["vacancies"] == 0
    assert graph(factory, vac["saved"])["vacancies"] == 1
