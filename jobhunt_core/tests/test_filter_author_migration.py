"""core0067: autoría de los filtros (con downgrade que no la pierde) e índice de FK."""

import asyncio
import os
import uuid
from urllib.parse import urlsplit, urlunsplit

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from jobhunt_core.config import settings
from jobhunt_core.tests.alembic_runner import run_alembic

pytestmark = pytest.mark.skipif(
    not os.getenv("CORE_ADMIN_DATABASE_URL"), reason="requires PG"
)


@pytest.fixture
def scratch():
    """(url, execute) de una base desechable migrada hasta core0066."""
    admin_url = os.environ["CORE_ADMIN_DATABASE_URL"].replace(
        "postgresql://", "postgresql+asyncpg://"
    )
    name = "jobhunt_core0067_" + uuid.uuid4().hex[:12]
    parts = urlsplit(admin_url)
    url = urlunsplit((parts.scheme, parts.netloc, "/" + name, "", ""))
    admin = create_async_engine(
        admin_url, poolclass=sa.pool.NullPool, isolation_level="AUTOCOMMIT"
    )
    engine = create_async_engine(
        url,
        poolclass=sa.pool.NullPool,
        connect_args={
            "server_settings": {"search_path": f"{settings.CORE_DB_SCHEMA},public"},
        },
    )

    async def admin_sql(statement):
        async with admin.connect() as c:
            await c.execute(sa.text(statement))

    async def sql(statement):
        async with engine.begin() as c:
            result = await c.execute(sa.text(statement))
            return result.all() if result.returns_rows else None

    def execute(statement):
        return asyncio.run(sql(statement))

    asyncio.run(admin_sql(f'CREATE DATABASE "{name}"'))
    try:
        execute("CREATE EXTENSION vector")
        execute("CREATE EXTENSION pg_trgm")
        execute(f'CREATE SCHEMA "{settings.CORE_DB_SCHEMA}"')
        run_alembic(url, "upgrade", "core0066")
        yield url, execute
    finally:
        asyncio.run(engine.dispose())
        asyncio.run(admin_sql(f'DROP DATABASE "{name}" WITH (FORCE)'))
        asyncio.run(admin.dispose())


def test_downgrade_refuses_to_drop_authorship(scratch):
    url, execute = scratch
    execute(
        "INSERT INTO admission_filters (kind, pattern) "
        "VALUES ('title_contains', 'praktikum')"
    )
    run_alembic(url, "upgrade", "core0067")
    assert execute("SELECT pattern, declared_by FROM admission_filters") == [
        ("praktikum", None)
    ]
    # Sin autoría que perder, se puede bajar y volver a subir.
    run_alembic(url, "downgrade", "core0066")
    run_alembic(url, "upgrade", "core0067")

    execute("INSERT INTO consumers (id, name) VALUES (gen_random_uuid(), 'c')")
    execute(
        "INSERT INTO profiles (id, consumer_id, external_ref) "
        "SELECT gen_random_uuid(), id, 'p' FROM consumers"
    )
    execute("UPDATE admission_filters SET declared_by = (SELECT id FROM profiles)")
    with pytest.raises(sa.exc.DBAPIError, match="admission filter authorship remains"):
        run_alembic(url, "downgrade", "core0066")

    # Borrar al autor no borra el filtro, que comparten todos.
    execute("DELETE FROM profiles")
    assert execute("SELECT pattern, declared_by FROM admission_filters") == [
        ("praktikum", None)
    ]


def test_vacancy_fk_check_finds_ended_incarnations_by_index(scratch):
    """R-12: la comprobación de la clave foránea al borrar una vacante usa plan
    GENÉRICO, que no puede aprovechar el índice parcial de las activas."""
    url, execute = scratch
    run_alembic(url, "upgrade", "core0067")
    execute("INSERT INTO sources (id, name, tier) VALUES (gen_random_uuid(), 's', 0)")
    execute(
        "INSERT INTO vacancies (id) SELECT gen_random_uuid() FROM generate_series(1, 5000)"
    )
    execute(
        "INSERT INTO source_listings (id, source_id, external_id, url_normalized) "
        "SELECT v.id, s.id, v.id::text, v.id::text FROM vacancies v, sources s"
    )
    execute(
        "INSERT INTO source_listing_incarnations "
        "(source_listing_id, vacancy_id, seq, url, ended_at) "
        "SELECT id, id, 1, 'https://x.test/', now() FROM vacancies"
    )
    execute("ANALYZE source_listing_incarnations")

    async def plan():
        engine = create_async_engine(url, poolclass=sa.pool.NullPool)
        async with engine.connect() as c:
            await c.execute(sa.text(f"SET search_path = {settings.CORE_DB_SCHEMA}"))
            await c.execute(sa.text("SET plan_cache_mode = force_generic_plan"))
            # La consulta literal del trigger de integridad referencial.
            await c.execute(
                sa.text(
                    "PREPARE ri(uuid) AS SELECT 1 FROM ONLY source_listing_incarnations x "
                    "WHERE $1 OPERATOR(pg_catalog.=) vacancy_id FOR KEY SHARE OF x"
                )
            )
            rows = await c.execute(sa.text(f"EXPLAIN EXECUTE ri('{uuid.uuid4()}')"))
            out = "\n".join(rows.scalars())
        await engine.dispose()
        return out

    assert "using ix_incarnation_vacancy on" in asyncio.run(plan())
