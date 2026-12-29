"""#102-#104: descarte en lote, papelera de 24 h y catálogo sin lo descartado."""

import asyncio
import os
import uuid

import pytest
import sqlalchemy as sa

from jobhunt_core.tests import test_integration_api as api
from jobhunt_core.tests import test_integration_api_harvest as harvest
from jobhunt_core.tests.test_integration_api import db  # noqa: F401

pytestmark = pytest.mark.skipif(
    not os.getenv("CORE_ADMIN_DATABASE_URL"), reason="requires isolated PostgreSQL"
)

SCOPES = ["applications:write", "matches:read", "vacancies:read"]


def seed(db):  # noqa: F811  (la fixture, no una redefinición)
    factory, created = db
    pid, vacs, _ = api._seed_matches(factory, created)
    _, _, token = api._issue(factory, created, "tenant-match", SCOPES)
    return factory, created, pid, list(vacs.values()), token


def sql(factory, statement, **params):
    async def run():
        async with factory() as session:
            result = await session.execute(sa.text(statement), params)
            await session.commit()
            return result.mappings().all() if result.returns_rows else None

    return asyncio.run(run())


def dismissals(factory, pid, token, ids, action, key=None):
    return api._api(
        factory,
        f"/v1/profiles/{pid}/dismissals",
        token=token,
        method="POST",
        json_body={"vacancy_ids": [str(v) for v in ids], "action": action},
        headers={"Idempotency-Key": key} if key else None,
    )


def feed_ids(factory, pid, token):
    r = api._api(factory, f"/v1/profiles/{pid}/matches?limit=100", token=token)
    assert r.status_code == 200
    return {item["vacancy"]["id"] for item in r.json()["items"]}


def trash_ids(factory, pid, token):
    r = api._api(factory, f"/v1/profiles/{pid}/dismissals", token=token)
    assert r.status_code == 200
    return [item["vacancy_id"] for item in r.json()["items"]]


def test_batch_dismiss_hides_from_feed_and_fills_the_trash(db):  # noqa: F811
    factory, _created, pid, vacs, token = seed(db)
    unknown = uuid.uuid4()
    assert {str(v) for v in vacs} <= feed_ids(factory, pid, token)

    one = dismissals(factory, pid, token, [*vacs, unknown], "dismiss", key="lote-1")
    two = dismissals(factory, pid, token, [*vacs, unknown], "dismiss", key="lote-1")
    assert one.status_code == two.status_code == 200
    assert one.json() == two.json()
    assert sorted(one.json()["applied"]) == sorted(str(v) for v in vacs)
    assert one.json()["skipped"] == [str(unknown)]

    assert not ({str(v) for v in vacs} & feed_ids(factory, pid, token))
    assert sorted(trash_ids(factory, pid, token)) == sorted(str(v) for v in vacs)
    events = sql(
        factory,
        "SELECT count(*) AS n FROM profile_vacancy_events "
        "WHERE profile_id=:p AND kind='feedback'",
        p=pid,
    )[0]["n"]
    assert events == len(vacs), "la repetición idempotente no escribe otro evento"


def test_restore_returns_the_offer_and_only_what_was_dismissed(db):  # noqa: F811
    factory, _created, pid, vacs, token = seed(db)
    dismissals(factory, pid, token, vacs[:1], "dismiss")

    r = dismissals(factory, pid, token, vacs, "restore")
    assert r.status_code == 200
    assert r.json()["applied"] == [str(vacs[0])]
    assert r.json()["skipped"] == [str(vacs[1])], "no estaba descartada"
    assert {str(v) for v in vacs} <= feed_ids(factory, pid, token)
    assert trash_ids(factory, pid, token) == []


def test_restore_window_is_24_hours(db):  # noqa: F811
    factory, _created, pid, vacs, token = seed(db)
    dismissals(factory, pid, token, vacs[:1], "dismiss")
    sql(
        factory,
        "UPDATE profile_vacancy_state SET dismissed_at = now() - interval '25 hours' "
        "WHERE profile_id=:p AND vacancy_id=:v",
        p=pid,
        v=vacs[0],
    )

    assert trash_ids(factory, pid, token) == []
    r = dismissals(factory, pid, token, vacs[:1], "restore")
    assert r.json()["applied"] == [] and r.json()["skipped"] == [str(vacs[0])]
    assert str(vacs[0]) not in feed_ids(factory, pid, token), "sigue descartada"


def test_dismissing_a_merged_vacancy_acts_on_the_winner(db):  # noqa: F811
    factory, created, pid, vacs, token = seed(db)
    loser, winner = vacs
    sql(
        factory,
        "UPDATE vacancies SET merged_into = :w WHERE id = :l",
        w=winner,
        l=loser,
    )

    r = dismissals(factory, pid, token, [loser], "dismiss")
    assert r.json()["applied"] == [str(winner)]
    state = sql(
        factory,
        "SELECT dismissed_at FROM profile_vacancy_state WHERE profile_id=:p AND vacancy_id=:v",
        p=pid,
        v=winner,
    )
    assert state and state[0]["dismissed_at"] is not None


def test_catalog_can_hide_what_the_profile_dismissed(db):  # noqa: F811
    factory, created, pid, vacs, token = seed(db)
    dismissals(factory, pid, token, vacs[:1], "dismiss")
    url = "/v1/vacancies?limit=100&exclude_dismissed_for="

    def catalog_ids(path, auth=token):
        r = api._api(factory, path, token=auth)
        assert r.status_code == 200
        return {item["id"] for item in r.json()["items"]}

    assert str(vacs[0]) in catalog_ids("/v1/vacancies?limit=100")
    hidden = catalog_ids(url + str(pid))
    assert str(vacs[0]) not in hidden and str(vacs[1]) in hidden

    _, _, other = api._issue(factory, created, "tenant-ajeno", SCOPES)
    assert api._api(factory, url + str(pid), token=other).status_code == 404


def test_source_recent_can_hide_what_the_profile_dismissed(db):  # noqa: F811
    factory, created, pid, _vacs, token = seed(db)
    source, _ = harvest._seed_source(factory, created, scopes=1)
    for title in ("Uno", "Dos", "Tres"):
        harvest._seed_listing(
            factory, created, source, content={"title": title}, raw={}
        )
    url = f"/v1/harvest/sources/{source}/recent?item_limit=2"

    def recent(path, auth=token):
        r = api._api(factory, path, token=auth)
        assert r.status_code == 200
        return r.json()["total"], [i["vacancy_id"] for i in r.json()["items"]]

    total, first = recent(url)
    assert total == 3 and len(first) == 2
    dismissals(factory, pid, token, first[:1], "dismiss")

    assert recent(url) == (total, first), "sin perfil no se excluye nada"
    total, left = recent(f"{url}&exclude_dismissed_for={pid}")
    assert total == 2 and len(left) == 2, "la página se completa con la siguiente"
    assert first[0] not in left

    _, _, other = api._issue(factory, created, "tenant-ajeno", SCOPES)
    foreign = api._api(factory, f"{url}&exclude_dismissed_for={pid}", token=other)
    assert foreign.status_code == 404


def test_dismissals_require_ownership_and_bounded_batches(db):  # noqa: F811
    factory, created, pid, vacs, token = seed(db)
    _, _, other = api._issue(factory, created, "tenant-ajeno", SCOPES)
    assert dismissals(factory, pid, other, vacs, "dismiss").status_code == 404
    assert (
        api._api(factory, f"/v1/profiles/{pid}/dismissals", token=other).status_code
        == 404
    )
    too_many = [uuid.uuid4() for _ in range(501)]
    assert dismissals(factory, pid, token, too_many, "dismiss").status_code in (
        400,
        422,
    )
    assert dismissals(factory, pid, token, [], "dismiss").status_code in (400, 422)
    assert feed_ids(factory, pid, token) >= {str(v) for v in vacs}
