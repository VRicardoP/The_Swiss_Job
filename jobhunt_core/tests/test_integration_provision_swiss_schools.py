"""All watched sources are provisioned together, disabled, idempotently."""

import asyncio

import sqlalchemy as sa

from jobhunt_core.provision_swiss_schools import provision
from jobhunt_core.provision_swiss_schools import sources as provision_sources
from jobhunt_core.tests.test_integration_harvest import db, pytestmark  # noqa: F401


def test_provision_every_board_disabled_then_explicitly_enabled(db):  # noqa: F811
    factory, made = db

    async def run():
        async with factory() as session:
            first = await provision(session)
            await session.commit()
            sources = list(provision_sources())
            assert len(first) == len(sources)
            assert "swiss_schools_vis" in sources
            assert {"swiss_schools_sgis", "swiss_schools_zis_schoolspring"} <= set(
                sources
            )
            for source in sources:
                source_id = await session.scalar(
                    sa.text("SELECT id FROM sources WHERE name=:name"),
                    {"name": source},
                )
                made["extra_sources"].append(source_id)
                row = (
                    await session.execute(
                        sa.text(
                            "SELECT id, params, enabled FROM harvest_scopes "
                            "WHERE source_id=:source_id"
                        ),
                        {"source_id": source_id},
                    )
                ).one()
                assert row.params == {} and not row.enabled
            made["scopes"].extend(first)

            second = await provision(session, enabled=True)
            await session.commit()
            assert second == first
            enabled = await session.scalar(
                sa.text(
                    "SELECT count(*) FROM harvest_scopes WHERE id = ANY(:ids) AND enabled"
                ),
                {"ids": first},
            )
            assert enabled == len(sources)

    asyncio.run(run())
