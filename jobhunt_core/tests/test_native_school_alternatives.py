"""Las alternativas a los tablones aparcados de ZIS e ISB (2026-12-16): el blog
de SGIS y la API de SchoolSpring. Cero vacantes es un RESULTADO; una respuesta
irreconocible es un fallo, nunca «sin vacantes»."""

import asyncio
import json
from datetime import date

import httpx
import pytest

from jobhunt_core.harvest.normalize import normalize_offer
from jobhunt_core.harvest.provider import ProviderResponseError
from jobhunt_core.harvest.providers import native_schoolspring as ss
from jobhunt_core.harvest.providers import native_sgis as sgis

TODAY = date(2026, 12, 16)


async def _no_pause(_seconds):
    return None


@pytest.fixture(autouse=True)
def _sin_pausas(monkeypatch):
    monkeypatch.setattr(sgis, "_pause", _no_pause)
    monkeypatch.setattr(ss, "_pause", _no_pause)


def run(provider, routes):
    """Sirve `routes[url]` (texto, o un entero = código de error)."""
    requests = []

    def handler(request):
        url = str(request.url)
        requests.append(url)
        body = routes.get(url, 404)
        if isinstance(body, int):
            return httpx.Response(body, text="nope")
        return httpx.Response(200, text=body)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await provider.fetch_new({}, None, c)

    return asyncio.run(go()), requests


# --- SGIS ----------------------------------------------------------------


def sitemap(*entries):
    urls = "".join(
        f"<url><loc>{sgis.BASE_URL}{path}</loc><lastmod>{lastmod}</lastmod></url>"
        for path, lastmod in entries
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>'
    )


def post(headline, description):
    node = {
        "@context": "https://schema.org",
        "@type": "BlogPosting",
        "headline": headline,
        "description": description,
        "datePublished": "2026-11-17T10:25:24.115Z",
    }
    return (
        "<html><head><title>x</title>"
        f'<script type="application/ld+json">{json.dumps(node)}</script>'
        "</head><body></body></html>"
    )


def test_recent_posts_solo_de_los_colegios_vigilados_y_recientes():
    xml = sitemap(
        ("/post/zis-german-teacher", "2026-12-01"),
        ("/post/is-basel-eal-teacher", "2026-11-17"),
        ("/post/is-basel-old-post", "2025-01-10"),  # fuera de la ventana
        ("/post/le-rosey-teacher", "2026-12-10"),  # colegio no vigilado
        ("/post/zis-sin-fecha", ""),  # sin fecha: se lee y decide el cierre
    )
    posts = sgis.recent_posts(xml, TODAY)
    assert [(url.rsplit("/", 1)[-1], school[1]) for url, school in posts] == [
        ("zis-german-teacher", "zis_zurich"),
        ("is-basel-eal-teacher", "isb_basel"),
        ("zis-sin-fecha", "zis_zurich"),
    ]


@pytest.mark.parametrize(
    "body", ["<html><title>Down</title></html>", sitemap(), "no es xml"]
)
def test_un_sitemap_irreconocible_es_un_fallo(body):
    with pytest.raises(ProviderResponseError):
        sgis.recent_posts(body, TODAY)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Application closing date: 30 November 2026", date(2026, 11, 30)),
        ("Application closing date: 4th Jan. 2027", date(2027, 1, 4)),
        ("Application closing date: 4 January, 2027", date(2027, 1, 4)),
        ("Application closing date: ASAP", None),
        ("", None),
    ],
)
def test_fecha_de_cierre(text, expected):
    assert sgis.closing_date(text) == expected


def test_sgis_cosecha_lo_abierto_y_salta_lo_cerrado(monkeypatch):
    monkeypatch.setattr(sgis, "_today", lambda: TODAY)
    open_url = f"{sgis.BASE_URL}/post/is-basel-eal-teacher"
    closed_url = f"{sgis.BASE_URL}/post/zis-german-teacher"
    routes = {
        sgis.SITEMAP_URL: sitemap(
            ("/post/is-basel-eal-teacher", "2026-12-04"),
            ("/post/zis-german-teacher", "2026-07-14"),
        ),
        open_url: post(
            "IS Basel - Middle School EAL Teacher",
            "School: International School of Basel (ISB) - Start date: "
            "01 August 2027 - Application closing date: 04 January 2027",
        ),
        closed_url: post(
            "ZIS - German Teacher",
            "School: ZIS - Application closing date: 30 September 2026",
        ),
    }
    result, requests = run(sgis.SGISProvider(), routes)

    assert requests == [sgis.SITEMAP_URL, open_url, closed_url]
    assert result.complete and len(result.listings) == 1
    listing = result.listings[0]
    assert listing.external_id == "isb_basel:is-basel-eal-teacher"
    assert listing.url == open_url
    assert result.next_cursor["closed"] == 1
    content = normalize_offer(sgis.SOURCE_NAME, listing.payload)
    assert content["title"] == "Middle School EAL Teacher"
    assert content["company"] == "International School Basel"
    assert content["location"] == "Basel, CH"
    assert "closing date: 04 January 2027" in content["description"]
    assert content["tags"] == ["education", "international school", "isb_basel"]


def test_sgis_sin_posts_es_vacio_verificado():
    result, _ = run(
        sgis.SGISProvider(), {sgis.SITEMAP_URL: sitemap(("/post/other", "2026-12-01"))}
    )
    assert result.complete and result.listings == ()
    assert result.next_cursor["verified_empty"] is True


def test_sgis_posts_irreconocibles_son_un_fallo():
    url = f"{sgis.BASE_URL}/post/zis-x"
    routes = {
        sgis.SITEMAP_URL: sitemap(("/post/zis-x", "2026-12-01")),
        url: "<html><head><title>Redesign</title></head></html>",
    }
    with pytest.raises(ProviderResponseError):
        run(sgis.SGISProvider(), routes)


def test_sgis_un_post_borrado_no_tumba_la_pasada():
    ok = f"{sgis.BASE_URL}/post/zis-ok"
    routes = {
        sgis.SITEMAP_URL: sitemap(("/post/zis-gone", ""), ("/post/zis-ok", "")),
        ok: post("ZIS - Maths Teacher", "Application closing date: ASAP"),
    }
    result, _ = run(sgis.SGISProvider(), routes)
    assert [listing.url for listing in result.listings] == [ok]
    assert result.next_cursor["invalid"] == 1


# --- SchoolSpring --------------------------------------------------------


def envelope(value):
    return json.dumps({"success": True, "message": "", "value": value})


def test_schoolspring_lista_y_describe():
    job = {
        "jobId": 5739612,
        "employer": "Adliswil Campus",
        "title": "Female Soccer Coach (Girls Ages 12&#x2013;14)",
        "location": "Adliswil, Outside US and Canada",
        "displayDate": "2026-05-27T05:00:00",
    }
    detail = f"{ss.API_URL}/5739612?domainName={ss.DOMAIN}"
    routes = {
        ss._list_url(1): envelope({"page": 1, "size": 50, "jobsList": [job]}),
        detail: envelope(
            {"jobInfo": {"jobDescription": "<p>We are seeking a&nbsp;coach.</p>"}}
        ),
    }
    result, requests = run(ss.SchoolSpringProvider(), routes)

    assert requests == [ss._list_url(1), detail]
    assert result.complete and len(result.listings) == 1
    listing = result.listings[0]
    assert listing.external_id == "zis_zurich:5739612"
    assert listing.url == "https://zurichinternational.schoolspring.com/?jobid=5739612"
    content = normalize_offer(ss.SOURCE_NAME, listing.payload)
    assert content["title"] == "Female Soccer Coach (Girls Ages 12–14)"
    assert content["location"] == "Adliswil, CH"
    assert content["description"] == "We are seeking a coach."


def test_schoolspring_detalle_fallido_conserva_la_oferta():
    job = {"jobId": 7, "title": "Teacher", "location": "Zurich, X"}
    result, _ = run(
        ss.SchoolSpringProvider(),
        {ss._list_url(1): envelope({"jobsList": [job]})},  # el detalle da 404
    )
    assert len(result.listings) == 1
    assert result.listings[0].payload["description"] is None


def test_schoolspring_vacio_es_resultado():
    result, _ = run(
        ss.SchoolSpringProvider(), {ss._list_url(1): envelope({"jobsList": []})}
    )
    assert result.complete and result.listings == ()


@pytest.mark.parametrize(
    "body",
    [
        "<html>maintenance</html>",
        json.dumps({"success": False, "value": None}),
        envelope({"page": 1}),
    ],
)
def test_schoolspring_respuesta_irreconocible_es_un_fallo(body):
    with pytest.raises(ProviderResponseError):
        run(ss.SchoolSpringProvider(), {ss._list_url(1): body})


def test_schoolspring_entradas_sin_identidad_son_un_fallo():
    with pytest.raises(ProviderResponseError):
        run(
            ss.SchoolSpringProvider(),
            {ss._list_url(1): envelope({"jobsList": [{"title": "x"}]})},
        )
