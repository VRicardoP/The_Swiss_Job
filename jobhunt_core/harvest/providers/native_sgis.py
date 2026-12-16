"""SGIS — the vacancies that ZIS and ISB publish on the Swiss Group of
International Schools blog (2026-12-16).

Why it exists: zis.ch and isbasel.ch answer every request with a Cloudflare
challenge, which this harvester does not evade, so their own boards
(`swiss_schools_zis`, `swiss_schools_isb`) are parked. Both schools also post
each opening on sgischools.com, a Wix site with no challenge.

How: the blog's sitemap lists EVERY post with its `lastmod` (the RSS feed only
carries the latest 20, across all schools, so a ZIS post falls out of it within
days). Each school's posts share a slug prefix (`/post/zis-`,
`/post/is-basel-`). A recent post is fetched and read from its `BlogPosting`
JSON-LD: headline, and a description that states the school, start date and
"Application closing date". A post whose closing date has passed is skipped:
the blog never deletes or re-labels old openings.

Same contract as the rest of the school family: no posts for a school is the
NORMAL state, and a sitemap or post we cannot recognise is a failure, never
"no vacancies".
"""

import re
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from jobhunt_core.harvest.identity import register_extractor
from jobhunt_core.harvest.normalize import register_normalizer
from jobhunt_core.harvest.provider import (
    BaseProvider,
    ProviderConfigError,
    ProviderResponseError,
)
from jobhunt_core.harvest.providers.browser_headers import MAX_PAGES_PARAM
from jobhunt_core.harvest.providers.html_response import json_ld_nodes
from jobhunt_core.harvest.providers.native_swiss_schools import (
    PAGE_PAUSE_S,
    _content,
    _pause,
    _read,
    _text,
)
from jobhunt_core.harvest.types import FetchResult, RawListing

SOURCE_NAME = "swiss_schools_sgis"
BASE_URL = "https://www.sgischools.com"
SITEMAP_URL = f"{BASE_URL}/blog-posts-sitemap.xml"
_SITEMAP_NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
# (slug prefix, school_id, school name, city). The school_id is the watchlist
# identity, the same one the parked boards used.
SCHOOLS = (
    ("/post/zis-", "zis_zurich", "Zurich International School", "Zurich"),
    ("/post/is-basel-", "isb_basel", "International School Basel", "Basel"),
)
# A school opening is posted months ahead of its start; older posts are long
# closed. Bounds the per-run fetches (each post page weighs ~1.4 MB).
MAX_POST_AGE_DAYS = 180
MAX_POSTS = 30
_CLOSING_RE = re.compile(
    r"closing date\s*:?\s*(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+)\.?,?\s+(\d{4})",
    re.IGNORECASE,
)
_ZURICH = ZoneInfo("Europe/Zurich")


def _today() -> date:
    return datetime.now(_ZURICH).date()


class _NoDTD(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise ProviderResponseError("sitemap with DTD is unsupported")


def _school_of(path: str):
    return next((school for school in SCHOOLS if path.startswith(school[0])), None)


def recent_posts(xml: str, today: date) -> list[tuple[str, tuple]]:
    """(post URL, school) of the watched schools' posts modified recently.

    Raises when the document is not a sitemap: an unrecognised page is not
    "no posts"."""
    try:
        root = ET.fromstring(xml, parser=ET.XMLParser(target=_NoDTD()))
    except (ET.ParseError, ValueError) as exc:
        raise ProviderResponseError("SGIS sitemap is not XML") from exc
    urls = root.findall(f"{_SITEMAP_NS}url")
    if root.tag != f"{_SITEMAP_NS}urlset" or not urls:
        raise ProviderResponseError("SGIS sitemap has no posts")
    oldest = today - timedelta(days=MAX_POST_AGE_DAYS)
    out = []
    for url in urls:
        loc = _text(url.findtext(f"{_SITEMAP_NS}loc"))
        school = _school_of(loc.removeprefix(BASE_URL))
        if not loc.startswith(BASE_URL + "/post/") or school is None:
            continue
        lastmod = _text(url.findtext(f"{_SITEMAP_NS}lastmod"))[:10]
        try:
            if date.fromisoformat(lastmod) < oldest:
                continue
        except ValueError:
            pass  # sin fecha: se lee el post y decide su fecha de cierre
        out.append((loc, school))
    return out[:MAX_POSTS]


def closing_date(text: str) -> date | None:
    match = _CLOSING_RE.search(text or "")
    if not match:
        return None
    day, month, year = match.groups()
    for pattern in ("%d %B %Y", "%d %b %Y"):
        try:
            return datetime.strptime(f"{day} {month} {year}", pattern).date()
        except ValueError:
            continue
    return None


def post_row(html: str, url: str, school: tuple) -> dict | None:
    """The vacancy a post describes, or None when the page has no
    `BlogPosting` (a redesign or an error page)."""
    node = next(
        (n for n in json_ld_nodes(html) if n.get("@type") == "BlogPosting"), None
    )
    headline = _text(node.get("headline")) if node else ""
    if not headline:
        return None
    _prefix, school_id, school_name, city = school
    description = _text(node.get("description"))
    # "IS Basel - Middle School EAL Teacher": the label before the dash is the
    # school, already in `company`.
    title = headline.split(" - ", 1)[1].strip() if " - " in headline else headline
    return {
        "source_id": url.rstrip("/").rsplit("/", 1)[-1],
        "title": title or headline,
        "company": school_name,
        "location": f"{city}, CH",
        "url": url,
        "school_id": school_id,
        "language": "en",
        "description": description or None,
        "date_published": _text(node.get("datePublished")) or None,
        "closing_date": (c.isoformat() if (c := closing_date(description)) else None),
    }


def register_handlers() -> None:
    register_normalizer(SOURCE_NAME, _content)
    register_extractor(
        SOURCE_NAME, lambda raw: (_text(raw.get("title")), _text(raw.get("company")))
    )


async def _read_posts(http, posts, today):
    """Rows of the open posts plus counts of the closed and unreadable ones."""
    rows, closed, unreadable = [], 0, 0
    for url, school in posts:
        await _pause(PAGE_PAUSE_S)
        try:
            html = await _read(http, url)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 404:
                raise
            unreadable += 1  # borrado entre el sitemap y la lectura
            continue
        row = post_row(html, url, school)
        if row is None:
            unreadable += 1
        elif row["closing_date"] and date.fromisoformat(row["closing_date"]) < today:
            closed += 1
        else:
            rows.append(row)
    return rows, closed, unreadable


class SGISProvider(BaseProvider):
    """ZIS and ISB openings from the SGIS blog. Zero vacancies is a RESULT."""

    name = SOURCE_NAME
    SEMANTIC_PARAMS = ()

    def __init__(self):
        register_handlers()

    async def fetch_new(self, params, cursor, http):
        if not isinstance(params, dict) or set(params) - {MAX_PAGES_PARAM}:
            raise ProviderConfigError(f"{SOURCE_NAME} scope takes no query parameters")
        today = _today()
        posts = recent_posts(await _read(http, SITEMAP_URL), today)
        rows, closed, unreadable = await _read_posts(http, posts, today)
        if posts and unreadable == len(posts):
            raise ProviderResponseError("SGIS posts are no longer recognisable")
        listings = tuple(
            RawListing(
                external_id=f"{row['school_id']}:{row['source_id']}",
                url=row["url"],
                payload=row,
            )
            for row in rows
        )
        return FetchResult(
            listings,
            {
                "posts": len(posts),
                "vacancies": len(listings),
                "closed": closed,
                "invalid": unreadable,
                "verified_empty": not listings,
            },
            pages_fetched=1 + len(posts),
            complete=True,
        )
