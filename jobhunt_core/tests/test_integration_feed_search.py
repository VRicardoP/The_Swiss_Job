"""#101: búsqueda `q` en el feed del perfil y en sus facetas."""

import os

import pytest

from jobhunt_core.match_categories import classify
from jobhunt_core.tests import test_integration_api as api
from jobhunt_core.tests.test_integration_api import db  # noqa: F401

pytestmark = pytest.mark.skipif(
    not os.getenv("CORE_ADMIN_DATABASE_URL"), reason="requires isolated PostgreSQL"
)

TITLES = ("backend python", "data eng")


def seed(db):  # noqa: F811  (la fixture, no una redefinición)
    factory, created = db
    pid, vacs, token = api._seed_matches(factory, created, TITLES)
    return factory, pid, vacs, token


def page(factory, pid, token, query):
    r = api._api(factory, f"/v1/profiles/{pid}/matches?limit=100&{query}", token=token)
    assert r.status_code == 200
    return r.json()


def test_search_narrows_page_and_total(db):  # noqa: F811
    factory, pid, vacs, token = seed(db)
    body = page(factory, pid, token, "q=PYTHON")
    assert [i["vacancy"]["id"] for i in body["items"]] == [str(vacs["backend python"])]
    assert body["total"] == 1

    everything = page(factory, pid, token, "")
    assert everything["total"] == len(TITLES), "sin q el feed no cambia"


def test_search_is_literal_not_a_wildcard(db):  # noqa: F811
    factory, pid, _vacs, token = seed(db)
    body = page(factory, pid, token, "q=%25")
    assert body["items"] == [] and body["total"] == 0


def test_search_combines_with_category(db):  # noqa: F811
    factory, pid, vacs, token = seed(db)
    category = classify("backend python", [])
    hit = page(factory, pid, token, f"q=python&category={category}")
    assert [i["vacancy"]["id"] for i in hit["items"]] == [str(vacs["backend python"])]
    miss = page(factory, pid, token, f"q=data&category={category}")
    if classify("data eng", []) != category:
        assert miss["items"] == []


def test_facets_count_within_the_search(db):  # noqa: F811
    factory, pid, _vacs, token = seed(db)
    url = f"/v1/profiles/{pid}/matches/facets"
    full = api._api(factory, url, token=token).json()
    narrow = api._api(factory, url + "?q=python", token=token).json()
    assert full["total"] == len(TITLES)
    assert narrow["total"] == 1
    assert sum(c["count"] for c in narrow["categories"]) == 1
    assert narrow["version"] != full["version"]
