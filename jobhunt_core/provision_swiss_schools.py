"""Provision the watched school boards without enabling them.

One scope per SOURCE, all disabled (a source may watch several schools). They are provisioned together because they
are one watchlist: enabling a single school and leaving the rest off would be a
partial watch nobody declared.
"""

import asyncio

from jobhunt_core.database import SessionLocal
from jobhunt_core.harvest.providers.native_schoolspring import (
    SOURCE_NAME as SCHOOLSPRING_SOURCE,
)
from jobhunt_core.harvest.providers.native_sgis import SOURCE_NAME as SGIS_SOURCE
from jobhunt_core.harvest.providers.native_swiss_schools import boards_by_source
from jobhunt_core.provision_scopes import provision_exact

SCOPE_PARAMS = ({},)


def sources() -> tuple[str, ...]:
    # SGIS and SchoolSpring publish for watched schools (ZIS, ISB): the same
    # watchlist, reached where the schools' own sites are parked.
    return (*boards_by_source(), SGIS_SOURCE, SCHOOLSPRING_SOURCE)


async def provision(session, enabled: bool | None = None) -> list:
    scopes = []
    for source in sources():
        scopes.extend(await provision_exact(session, source, SCOPE_PARAMS, enabled))
    return scopes


def main() -> None:
    async def run() -> None:
        async with SessionLocal() as session:
            scopes = await provision(session)
            await session.commit()
            print(f"{len(scopes)} school scopes provisioned (disabled)")

    asyncio.run(run())


if __name__ == "__main__":
    main()
