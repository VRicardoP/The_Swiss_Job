"""JobScout24 keeps its keyword sweep and bounded details over the JSON-LD results."""

import asyncio
import json

import httpx
import pytest


def uid(i):
    return f"00000000-0000-4000-8000-{i:012d}"


def card(
    i=1,
    *,
    workload="100%",
    home_office=None,
    categories=("Large companies",),
    date="2026-12-10",
    detail=True,
    title=None,
    location="Zürich",
    abstract="",
):
    """One `ListItem` of the JSON-LD `SearchResultsPage`, as the portal sends it."""
    url = f"https://www.jobscout24.ch/en/job/{uid(i)}/" if detail else ""
    props = [{"@type": "PropertyValue", "name": "workload", "value": workload}]
    if location is not None:
        props.append({"@type": "PropertyValue", "name": "location", "value": location})
    if home_office:
        props.append(
            {"@type": "PropertyValue", "name": "homeOffice", "value": home_office}
        )
    about = [{"@type": "Organization", "name": "ACME"}] + [
        {"@type": "DefinedTerm", "name": name} for name in categories
    ]
    return {
        "@type": "ListItem",
        "position": i,
        "url": url,
        "item": {
            "@type": "WebPage",
            "url": url,
            "name": "Python Developer" if title is None else title,
            "datePublished": date,
            "abstract": abstract,
            "about": about,
            "additionalProperty": props,
        },
    }


def page(*cards):
    payload = {
        "@type": "SearchResultsPage",
        "mainEntity": {
            "@type": "ItemList",
            "numberOfItems": len(cards),
            "itemListElement": list(cards),
        },
    }
    return (
        '<html><head><script type="application/ld+json">'
        f"{json.dumps(payload)}</script></head><body></body></html>"
    )


def detail(description="<p>Build <strong>APIs</strong> and ship.</p>"):
    payload = json.dumps({"@type": "JobPosting", "description": description})
    return f'<script type="application/ld+json">{payload}</script>'


def fetch(pages, *, cursor=None, params=None, monkeypatch=None, details=detail()):
    """Run one sweep. `pages` maps (keyword, page) -> html, with a default."""
    from jobhunt_core.harvest.providers import native_jobscout24 as module

    if monkeypatch:
        monkeypatch.setattr(module, "REQUEST_PAUSE_S", 0)
    requests = []

    async def run():
        def transport(request):
            requests.append(str(request.url))
            if request.url.path == "/en/jobs/":
                keyword = request.url.params["term"]
                number = int(request.url.params.get("page", 1))
                body = pages.get((keyword, number), pages.get("default", page()))
                return httpx.Response(200, text=body)
            return httpx.Response(200, text=details)

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(transport)
        ) as client:
            result = await module.JobScout24Provider().fetch_new(
                {} if params is None else params, cursor, client
            )
        return result, requests

    return asyncio.run(run())


def test_public_fields_and_detail_fallback_are_preserved(monkeypatch):
    from jobhunt_core.harvest.normalize import normalize_offer

    result, requests = fetch({"default": page(card())}, monkeypatch=monkeypatch)

    assert result.complete and result.error is None and len(result.listings) == 1
    # Five keywords x two pages, then one detail page: the card has no abstract.
    assert len(requests) == 11
    assert requests[0] == "https://www.jobscout24.ch/en/jobs/?term=informatik&page=1"
    listing = result.listings[0]
    assert listing.external_id == uid(1)
    assert listing.url == f"https://www.jobscout24.ch/en/job/{uid(1)}/"
    assert listing.payload["date"] == "2026-12-10"
    assert listing.payload["_core_order"] == 0
    # Sorted on the original case, then folded for statistics; the
    # technologies come from title + description.
    assert listing.payload["_core_statistics_tags"] == [
        "large companies",
        "developer",
        "python",
    ]
    assert result.next_cursor["descriptions"] == {uid(1): "Build APIs and ship."}
    assert normalize_offer("jobscout24", listing.payload) == {
        "title": "Python Developer",
        "company": "ACME",
        "description": "Build APIs and ship.",
        "tags": ["Large companies", "developer", "python"],
        "salary": None,
        "location": "Zürich",
        "remote": False,
        "employment_type": "100%",
    }


def test_the_abstract_is_the_description_and_saves_the_detail(monkeypatch):
    result, requests = fetch(
        {"default": page(card(abstract="Ship Django services."))},
        monkeypatch=monkeypatch,
    )

    assert len(requests) == 10  # listing pages only: no detail page
    payload = result.listings[0].payload
    assert payload["_core_description"] == "Ship Django services."
    assert "django" in payload["_core_statistics_tags"]
    # The cursor caches only what cost a detail page.
    assert result.next_cursor["descriptions"] == {}
    assert result.next_cursor["detail_attempts"] == 0


def test_workload_and_home_office_never_become_plain_tags(monkeypatch):
    result, _requests = fetch(
        {"default": page(card(workload="80-100%", home_office="Hybrid"))},
        monkeypatch=monkeypatch,
        details=detail("plain text"),
    )
    payload = result.listings[0].payload

    assert payload["badges"] == ["80-100%", "Home office (Hybrid)", "Large companies"]
    from jobhunt_core.harvest.normalize import normalize_offer

    content = normalize_offer("jobscout24", payload)
    assert content["employment_type"] == "80-100%"
    assert content["tags"] == [
        "Home office (Hybrid)",
        "Large companies",
        "developer",
        "python",
    ]
    assert content["remote"] is True


def test_keywords_are_globally_deduplicated_and_reuse_the_cursor(monkeypatch):
    result, requests = fetch(
        {"default": page(card())},
        cursor={"descriptions": {uid(1): "Cached"}},
        monkeypatch=monkeypatch,
    )

    assert len(result.listings) == 1
    # No detail request: the cursor already had that description.
    assert len(requests) == 10
    assert result.next_cursor["items_seen"] == 1
    assert result.listings[0].payload["_core_description"] == "Cached"


def test_an_empty_page_stops_that_keyword_only(monkeypatch):
    pages = {"default": page()}
    pages[("informatik", 1)] = page(card(1))
    pages[("informatik", 2)] = page(card(2))
    result, requests = fetch(pages, monkeypatch=monkeypatch)

    listing_requests = [url for url in requests if "/en/jobs/" in url]
    # informatik exhausts both pages; the other four stop after their page 1.
    assert len(listing_requests) == 6
    assert {listing.external_id for listing in result.listings} == {uid(1), uid(2)}


def test_recent_order_is_date_descending_then_sweep_order(monkeypatch):
    pages = {"default": page()}
    pages[("informatik", 1)] = page(
        card(1, date="2026-12-05"),
        card(2, date="2026-12-09"),
        card(3, date="2026-12-05"),
    )
    result, _requests = fetch(pages, monkeypatch=monkeypatch)
    order = {
        listing.external_id: listing.payload["_core_order"]
        for listing in result.listings
    }

    assert order == {uid(2): 0, uid(1): 1, uid(3): 2}
    assert result.next_cursor["recent_items"] == 3


def test_a_result_without_detail_url_is_not_an_offer(monkeypatch):
    pages = {"default": page()}
    pages[("informatik", 1)] = page(card(1), card(2, detail=False))
    result, _requests = fetch(pages, monkeypatch=monkeypatch)

    assert [listing.external_id for listing in result.listings] == [uid(1)]
    # DT-148 E1: el resultado que no es oferta se cuenta en el cursor.
    assert result.complete and result.error is None
    assert result.next_cursor["invalid"] == 1


def test_an_empty_sweep_fails_instead_of_emptying_the_corpus(monkeypatch):
    from jobhunt_core.harvest.provider import ProviderResponseError

    with pytest.raises(ProviderResponseError, match="no cards"):
        fetch({"default": page()}, monkeypatch=monkeypatch)


def test_the_old_card_markup_is_no_longer_read(monkeypatch):
    """The pre-redesign `li.job-list-item` HTML yields nothing: a page without
    the JSON-LD results is an empty page, and five of them fail the sweep."""
    from jobhunt_core.harvest.provider import ProviderResponseError

    old = (
        '<ul><li class="job-list-item" data-job-id="1" data-job-detail-url="/x/">'
        '<a class="job-link-detail">Dev</a></li></ul>'
    )
    with pytest.raises(ProviderResponseError, match="no cards"):
        fetch({"default": old}, monkeypatch=monkeypatch)


def test_a_blocked_listing_is_a_failure_not_an_empty_page(monkeypatch):
    """DT-148 A8: el desafío sale a la PRIMERA y cuenta como bloqueo.

    Antes era un `ValueError`, que `_read` clasificaba como reintentable: la
    página que nos pedía parar recibía cuatro peticiones con espera
    exponencial, y al agotarse salía como «request failed (ValueError)» —
    HTTP 200, ningún estatus, ningún bloqueo contabilizado. Este test tenía
    que poner `MAX_RETRIES=0` para no esperar: eso era la pista.
    """
    from jobhunt_core.harvest.provider import (
        SOFT_BLOCK_STATUS,
        SoftBlocked,
        blocking_status,
    )

    peticiones = []
    with pytest.raises(SoftBlocked) as fallo:
        _result, peticiones = fetch(
            {"default": "<html>Attention Required! | Cloudflare</html>"},
            monkeypatch=monkeypatch,
        )

    assert blocking_status(fallo.value) == SOFT_BLOCK_STATUS
    assert peticiones == []  # no hubo cuatro intentos: no hubo ninguno de más


def test_a_challenge_detail_stops_the_detail_pass_and_travels(monkeypatch):
    """Y en el DETALLE: se deja de pedir en cuanto aparece el desafío."""
    from jobhunt_core.harvest.provider import SOFT_BLOCK_STATUS

    pages = {"default": page()}
    pages[("informatik", 1)] = page(*(card(i) for i in range(1, 6)))
    result, requests = fetch(
        pages, monkeypatch=monkeypatch, details="unusual traffic detected"
    )

    detalles = [url for url in requests if "/en/jobs/" not in url]
    assert len(detalles) == 1  # uno, no veinte con cuatro reintentos cada uno
    assert result.blocked_with == SOFT_BLOCK_STATUS
    assert result.error and not result.complete
    assert result.listings  # lo cosechado del listado se preserva


def test_a_page_with_jobs_may_mention_captcha(monkeypatch):
    pages = {"default": page()}
    pages[("informatik", 1)] = "<p>Solve the captcha on our form</p>" + page(card(1))
    result, _requests = fetch(pages, monkeypatch=monkeypatch)

    assert [listing.external_id for listing in result.listings] == [uid(1)]


@pytest.mark.parametrize(
    "cursor",
    [
        [],
        {"descriptions": []},
        {"descriptions": {"job-1": ""}},
        {"descriptions": {1: "x"}},
    ],
)
def test_corrupt_description_cursor_is_discarded_not_fatal(cursor, monkeypatch, caplog):
    """DT-148 A18: el cursor es CACHÉ nuestra, no configuración del scope.

    Tratarlo como permanente dejaba el scope fallando en CADA ventana sin
    contabilizar el fallo —el runner relanza `ProviderConfigError` antes de
    registrarlo—, el dispatcher lo reencolaba siempre y no existía vía de
    operador para reiniciarlo. Se descarta con un grito y se vuelve a pedir
    el detalle: una ventana más lenta, no una avería permanente.
    """
    with caplog.at_level("ERROR"):
        result, _requests = fetch(
            {"default": page(card())}, cursor=cursor, monkeypatch=monkeypatch
        )

    assert result.listings
    assert any("ilegible" in mensaje for mensaje in caplog.messages)


def test_invalid_scope_fails_before_network(monkeypatch):
    from jobhunt_core.harvest.provider import ProviderConfigError

    with pytest.raises(ProviderConfigError):
        fetch({}, params={"keyword": "python"}, monkeypatch=monkeypatch)


def test_cold_cursor_fetches_at_most_twenty_details(monkeypatch):
    pages = {"default": page()}
    pages[("informatik", 1)] = page(*(card(i) for i in range(1, 23)))
    result, requests = fetch(pages, monkeypatch=monkeypatch)

    assert len(result.listings) == 22
    assert len([url for url in requests if "/en/job/" in url]) == 20
    assert result.next_cursor["detail_attempts"] == 20
    assert result.next_cursor["details_fetched"] == 20
    assert result.listings[-1].payload["_core_description"] == ""


def test_location_defaults_to_switzerland_and_blank_folds_to_worldwide():
    from jobhunt_core.harvest.providers.native_jobscout24 import _location

    assert _location("") == "Switzerland"
    assert _location(None) == "Switzerland"
    assert _location("   ") == "Worldwide"
    assert _location("remote") == "Worldwide"
    assert _location("Vattiz") == "Vattiz"


def test_cards_parser_reads_the_search_results_json_ld():
    from jobhunt_core.harvest.providers.native_jobscout24 import _cards

    no_title = card(8, title="")
    bad_url = card(9)
    bad_url["item"]["url"] = "https://www.jobscout24.ch/en/company/acme/"
    cards, invalid = _cards(page(card(1, location="Bern"), no_title, bad_url))

    # A result is defined by its UUID detail URL AND its title.
    assert [row["id"] for row in cards] == [uid(1)] and invalid == 2
    assert cards[0]["company"] == "ACME"
    assert cards[0]["location"] == "Bern"
    assert cards[0]["badges"] == ["100%", "Large companies"]
    assert cards[0]["detail_path"] == f"/en/job/{uid(1)}/"


def test_location_falls_back_to_the_content_location():
    from jobhunt_core.harvest.providers.native_jobscout24 import _cards

    item = card(1, location=None)
    item["item"]["contentLocation"] = {
        "@type": "Place",
        "address": {"addressLocality": "Zug", "addressRegion": "ZG"},
    }
    assert _cards(page(item))[0][0]["location"] == "Zug, ZG"


def test_published_at_uses_the_card_date():
    from datetime import datetime, timezone

    from jobhunt_core.harvest.admission import publication_date

    assert publication_date("jobscout24", {"date": "2026-10-08"}) == datetime(
        2026, 10, 8, tzinfo=timezone.utc
    )
    assert publication_date("jobscout24", {"date": ""}) is None


def test_response_byte_budget_fails_closed(monkeypatch):
    from jobhunt_core.harvest.provider import ProviderResponseError
    from jobhunt_core.harvest.providers import native_jobscout24 as module

    monkeypatch.setattr(module, "MAX_RETRIES", 0)

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _request: httpx.Response(200, content=b"1234")
            )
        ) as client:
            return await module._read(client, "https://www.jobscout24.ch/x", 3)

    with pytest.raises(ProviderResponseError, match="byte budget"):
        asyncio.run(run())


def test_soft_block_detection_keeps_the_producers_whole_list():
    from jobhunt_core.harvest.providers.html_response import looks_like_soft_block

    assert looks_like_soft_block("page with cf-chl-bypass token")
    assert looks_like_soft_block("Please complete the captcha")
    assert looks_like_soft_block("ACCESS DENIED")
    # Widgets on legitimate application forms are not challenges.
    assert not looks_like_soft_block('<script src="/recaptcha/api.js">')
    assert not looks_like_soft_block("h-captcha-response")
    assert not looks_like_soft_block(None) and not looks_like_soft_block("")
