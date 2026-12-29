"""La cosecha no alcanza destinos internos, tampoco por redirección."""

import asyncio
from contextlib import asynccontextmanager

import httpx
import pytest
import sqlalchemy as sa

from jobhunt_core.harvest.outbound import harvest_client
from jobhunt_core.harvest.provider import BaseProvider, ProviderResponseError
from jobhunt_core.tasks import harvest
from jobhunt_core.tests.test_integration_runs import (  # noqa: F401
    _seed_scopes,
    db,
    pytestmark as requires_db,
)

# IP literales: `getaddrinfo` no sale a la red para resolverlas.
PORTAL = "http://93.184.216.34/jobs"


def _get(location):
    visited = []

    def transport(request):
        visited.append(str(request.url))
        if str(request.url) == PORTAL:
            return httpx.Response(302, headers={"Location": location})
        return httpx.Response(200, text="ok")

    async def go():
        async with harvest_client(transport=httpx.MockTransport(transport)) as http:
            return await http.get(PORTAL, follow_redirects=True)

    try:
        return asyncio.run(go()), visited
    except ProviderResponseError as exc:
        return exc, visited


@pytest.mark.parametrize(
    "location",
    [
        "http://127.0.0.1:6381/",
        "http://localhost:8003/v1/health",
        "http://127.1/",
        "http://10.0.0.5/",
        "http://192.168.1.10/",
        "http://172.18.0.2:8000/",
        "http://169.254.169.254/latest/meta-data",
        "http://0.0.0.0/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://[fe80::1]/",
    ],
)
def test_a_redirect_to_an_internal_address_is_never_requested(location):
    outcome, visited = _get(location)

    assert isinstance(outcome, ProviderResponseError)
    assert visited == [PORTAL]


@pytest.mark.parametrize(
    "location", ["/en/jobs", "https://1.1.1.1/jobs", "http://[2606:4700::1111]/"]
)
def test_a_redirect_to_a_public_address_is_followed(location):
    outcome, visited = _get(location)

    assert outcome.status_code == 200
    assert len(visited) == 2


@requires_db
def test_the_harvest_task_hands_providers_the_guarded_client(db, monkeypatch):  # noqa: F811
    factory, created = db
    (scope_id,) = _seed_scopes(factory, created, n=1)

    @asynccontextmanager
    async def sessions():
        yield factory

    class Provider(BaseProvider):
        name = "arbeitnow"

        async def fetch_new(self, params, cursor, http):
            await http.get("http://127.0.0.1:9/")

    monkeypatch.setattr(harvest, "task_session_factory", sessions)
    monkeypatch.setattr(harvest, "get_provider", lambda _name: Provider())

    async def go():
        result = await harvest._run_scope_impl(str(scope_id))
        async with factory() as session:
            created["runs"].extend(
                await session.scalars(
                    sa.text(
                        "SELECT run_id FROM source_harvest_runs WHERE scope_id=:sid"
                    ),
                    {"sid": scope_id},
                )
            )
        return result

    result = asyncio.run(go())
    assert result.status == "error"
    assert "destino interno" in result.error
