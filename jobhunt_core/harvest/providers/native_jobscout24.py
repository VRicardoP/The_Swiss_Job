"""JobScout24's bounded keyword sweep of its search-results pages.

The portal has no API. Since the redesign of late November 2026 the search page
is `/en/jobs/?term=<keyword>&page=<n>` (the old `/en/jobs/<keyword>/` path
redirects there), 20 results per page, and the `li.job-list-item` cards are
gone: the results travel in the page's JSON-LD `SearchResultsPage`, one
`ListItem` per offer with title, company, location, publication date, workload
and a short `abstract`. The abstract is the description, so the detail pages
are only fetched for the rare item without one. Identity is the UUID of the
detail URL (`/en/job/<uuid>/`): the old numeric `data-job-id` no longer exists.

The redesign dropped the recency ordering (`SortIndex=1` and every `sort`
variant are ignored: results come by relevance), so two pages per keyword are a
bounded sample, not "the newest". The bounds are kept as they were.
"""

import asyncio
import logging
import random
import re
from urllib.parse import quote, urlsplit

import httpx

from jobhunt_core.harvest.identity import register_extractor
from jobhunt_core.harvest.normalize import register_normalizer
from jobhunt_core.harvest.provider import (
    SOFT_BLOCK_STATUS,
    BaseProvider,
    ProviderConfigError,
    ProviderResponseError,
    SoftBlocked,
)
from jobhunt_core.harvest.providers.browser_headers import BROWSER_HEADERS
from jobhunt_core.harvest.providers.html_response import (
    job_posting_description,
    json_ld_nodes,
    looks_like_soft_block,
)
from jobhunt_core.harvest.providers.jobicy_metadata import (
    extract_tech_skills,
    normalize_location,
)
from jobhunt_core.harvest.types import FetchResult, RawListing

SOURCE_NAME = "jobscout24"
BASE_URL = "https://www.jobscout24.ch"
# The portal is generalist (~91k offers); the sweep narrows it to IT keywords.
KEYWORDS = ("informatik", "software", "python", "javascript", "devops")
MAX_PAGES_PER_KEYWORD = 2
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_DETAIL_BYTES = 2 * 1024 * 1024
MAX_RECENT_JOBS = 300
MAX_DETAIL_FETCHES = 20
MAX_DESCRIPTION_LENGTH = 500
MAX_TAGS_PER_JOB = 10
REQUEST_TIMEOUT_S = 30
REQUEST_PAUSE_S = 0.5
MAX_RETRIES = 3
RETRY_STATUSES = {429, 500, 502, 503, 504}

# The offer's identity: the UUID in its detail URL.
_DETAIL_PATH_RE = re.compile(r"^/[a-z]{2}/job/([0-9a-fA-F-]{36})/?$")
# Workload values ("100%", "80-100%", "80% - 100%") are the employment type.
_WORKLOAD_TAG_RE = re.compile(r"^\d+\s*%?(?:\s*-\s*\d+\s*%)?$")
HOME_OFFICE_PREFIX = "Home office"
logger = logging.getLogger(__name__)


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _listing_url(keyword: str, page: int) -> str:
    return f"{BASE_URL}/en/jobs/?term={quote(keyword, safe='')}&page={page}"


def _properties(item: dict) -> dict[str, str]:
    values = item.get("additionalProperty")
    if not isinstance(values, list):
        return {}
    return {
        prop["name"]: _text(prop.get("value"))
        for prop in values
        if isinstance(prop, dict) and isinstance(prop.get("name"), str)
    }


def _about(item: dict, kind: str) -> list[str]:
    values = item.get("about")
    if not isinstance(values, list):
        return []
    return [
        _text(node.get("name"))
        for node in values
        if isinstance(node, dict)
        and node.get("@type") == kind
        and _text(node.get("name"))
    ]


def _place(item: dict) -> str:
    place = item.get("contentLocation")
    address = place.get("address") if isinstance(place, dict) else None
    if not isinstance(address, dict):
        return ""
    parts = (_text(address.get("addressLocality")), _text(address.get("addressRegion")))
    return ", ".join(part for part in parts if part)


def _card(element) -> dict | None:
    """One result as the payload the rest of the module reads, or None."""
    item = element.get("item") if isinstance(element, dict) else None
    if not isinstance(item, dict):
        return None
    path = urlsplit(_text(item.get("url"))).path
    match = _DETAIL_PATH_RE.match(path)
    title = _text(item.get("name"))
    if not match or not title:
        return None
    props = _properties(item)
    badges = [value for value in (props.get("workload"),) if value]
    if props.get("homeOffice"):
        badges.append(f"{HOME_OFFICE_PREFIX} ({props['homeOffice']})")
    badges += _about(item, "DefinedTerm")
    companies = _about(item, "Organization")
    return {
        "id": match.group(1).lower(),
        "title": title,
        "company": companies[0] if companies else "",
        "location": props.get("location") or _place(item),
        "detail_path": path,
        "badges": badges,
        "date": _text(item.get("datePublished"))[:10],
        "abstract": _text(item.get("abstract"))[:MAX_DESCRIPTION_LENGTH],
    }


def _cards(html: str) -> tuple[list[dict], int]:
    """The page's results and how many were not offers, or a failure when an
    empty page looks like a block."""
    cards, invalid = [], 0
    for node in json_ld_nodes(html):
        entity = (
            node.get("mainEntity") if node.get("@type") == "SearchResultsPage" else None
        )
        elements = entity.get("itemListElement") if isinstance(entity, dict) else None
        for element in elements if isinstance(elements, list) else ():
            card = _card(element)
            if card is None:
                invalid += 1
            else:
                cards.append(card)
    # Only an empty parse can be a block: a page that produced jobs may
    # legitimately mention "captcha" in its own content.
    if not cards and looks_like_soft_block(html):
        # `SoftBlocked`, no `ValueError`: `_read` reintentaba cuatro veces
        # contra una página que nos pide parar, y al agotarse perdía el motivo
        # (HTTP 200 ⇒ ningún bloqueo contabilizado) — DT-148 A8.
        raise SoftBlocked("JobScout24 returned a soft-block/CAPTCHA page")
    return cards, invalid


def _description(html: str) -> str:
    return job_posting_description(html, max_length=MAX_DESCRIPTION_LENGTH)


def _workload(raw: dict) -> str:
    badges = raw.get("badges")
    if not isinstance(badges, list):
        return ""
    return next(
        (
            badge
            for badge in badges
            if isinstance(badge, str) and _WORKLOAD_TAG_RE.match(badge)
        ),
        "",
    )


def _badge_tags(raw: dict) -> list[str]:
    workload = _workload(raw)
    badges = raw.get("badges") if isinstance(raw.get("badges"), list) else []
    return [
        badge
        for badge in badges
        if isinstance(badge, str) and badge and badge != workload
    ]


def _tags(raw: dict) -> list[str]:
    """Badges plus the technologies the title and description mention.

    Cards carry no skill list, so the producer enriches the badges with
    word-boundary matches over title + description.
    """
    extracted = extract_tech_skills(
        _text(raw.get("title")),
        _text(raw.get("_core_description")),
        word_boundaries=True,
    )
    return sorted(set(_badge_tags(raw) + extracted))


def _location(value) -> str:
    """The card's location, or Switzerland when the card carries none.

    A present-but-blank component folds to Worldwide, exactly as the producer's
    shared location helper does.
    """
    text = value if isinstance(value, str) else ""
    if not text:
        return "Switzerland"
    return normalize_location(text) or "Worldwide"


def _remote(raw: dict) -> bool:
    lowered = [badge.lower() for badge in _badge_tags(raw)]
    return any("home office" in badge or "remote" in badge for badge in lowered)


def _url(raw: dict) -> str:
    path = raw.get("detail_path")
    return f"{BASE_URL}{path}" if isinstance(path, str) and path else ""


def _content(raw: dict) -> dict:
    return {
        "title": _text(raw.get("title")),
        "company": _text(raw.get("company")),
        "description": _text(raw.get("_core_description")),
        "location": _location(raw.get("location")),
        "tags": _tags(raw),
        "remote": _remote(raw),
        "salary": None,
        "employment_type": _workload(raw) or None,
    }


def register_handlers() -> None:
    register_normalizer(SOURCE_NAME, _content)
    register_extractor(
        SOURCE_NAME,
        lambda raw: (_text(raw.get("title")), _text(raw.get("company"))),
    )


async def _pause() -> None:
    await asyncio.sleep(random.uniform(REQUEST_PAUSE_S, REQUEST_PAUSE_S * 2))


async def _read(http, url: str, byte_limit: int, parser=None):
    for attempt in range(MAX_RETRIES + 1):
        try:
            async with http.stream(
                "GET",
                url,
                headers=BROWSER_HEADERS,
                timeout=REQUEST_TIMEOUT_S,
                follow_redirects=True,
            ) as response:
                if response.status_code in RETRY_STATUSES:
                    raise httpx.HTTPStatusError(
                        "retryable response",
                        request=response.request,
                        response=response,
                    )
                response.raise_for_status()
                chunks, size = [], 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > byte_limit:
                        raise ProviderResponseError(
                            f"{SOURCE_NAME}: response exceeds byte budget"
                        )
                    chunks.append(chunk)
            text = b"".join(chunks).decode("utf-8")
            return parser(text) if parser else text
        except ProviderResponseError:
            raise
        except (httpx.HTTPError, UnicodeError, ValueError) as exc:
            retryable = not isinstance(exc, httpx.HTTPStatusError) or (
                exc.response.status_code in RETRY_STATUSES
            )
            if not retryable or attempt == MAX_RETRIES:
                raise ProviderResponseError(
                    f"{SOURCE_NAME}: request failed ({type(exc).__name__})"
                ) from None
            await asyncio.sleep(min(2**attempt, 30))
    raise AssertionError("unreachable")


def _cached_descriptions(cursor) -> dict[str, str]:
    if cursor is None:
        return {}
    if not isinstance(cursor, dict):
        # DT-148 A18: el cursor es CACHÉ que escribe este mismo código, no
        # configuración del scope. Tratarlo como `ProviderConfigError` dejaba el
        # scope fallando en CADA ventana sin contabilizar el fallo (el runner
        # relanza ese error antes de registrarlo), el dispatcher lo reencolaba
        # siempre y nadie podía reiniciarlo sin tocar un parámetro semántico.
        # Un cursor ilegible se DESCARTA con un grito y se parte de cero.
        logger.error("%s: cursor ilegible, se descarta y se parte de cero", SOURCE_NAME)
        return {}
    values = cursor.get("descriptions", {})
    if not isinstance(values, dict) or any(
        not isinstance(key, str)
        or not key
        or not isinstance(value, str)
        or not value
        or len(value) > MAX_DESCRIPTION_LENGTH
        for key, value in values.items()
    ):
        logger.error(
            "%s: caché de descripciones ilegible, se descarta y se vuelve a "
            "pedir el detalle",
            SOURCE_NAME,
        )
        return {}
    return values


async def _fill_descriptions(http, retained, cached):
    """Completa las descripciones que falten, dentro del tope de detalles.

    Devuelve `(descriptions, attempts, fetched, soft_block)`. Vive fuera de
    `fetch_new` porque es otra responsabilidad —el barrido del listado ya
    terminó— y porque dejarla dentro llevó la función a grado E de radon al
    añadirle el corte por desafío (DT-148 A8).
    """
    retained_ids = {card["id"] for card in retained}
    descriptions = {key: value for key, value in cached.items() if key in retained_ids}
    attempts = fetched = 0
    soft_block = None
    for card in retained:
        identity = card["id"]
        url = _url(card)
        if identity in descriptions or not url or attempts >= MAX_DETAIL_FETCHES:
            continue
        attempts += 1
        await _pause()
        try:
            description = await _read(http, url, MAX_DETAIL_BYTES, _description)
        except SoftBlocked:
            # El portal nos está diciendo que paremos: se deja de pedir
            # detalles AHORA (antes se seguía hasta los 20 del tope) y el
            # bloqueo viaja al runner (DT-148 A8).
            logger.error(
                "%s: desafío anti-bot en el detalle de %r — se detiene el "
                "pase de detalles",
                SOURCE_NAME,
                identity,
            )
            soft_block = SOFT_BLOCK_STATUS
            break
        except (httpx.HTTPError, ProviderResponseError):
            logger.warning("%s: detail fetch failed for %r", SOURCE_NAME, identity)
            continue
        if description:
            descriptions[identity] = description
            fetched += 1
    return descriptions, attempts, fetched, soft_block


async def _sweep(http) -> tuple[list[dict], set, int, int]:
    """Every keyword's pages: `(rows, seen ids, invalid results, pages)`."""
    rows, seen, invalid, pages = [], set(), 0, 0
    for keyword in KEYWORDS:
        for page in range(1, MAX_PAGES_PER_KEYWORD + 1):
            if pages:
                await _pause()
            pages += 1
            cards, skipped = await _read(
                http, _listing_url(keyword, page), MAX_RESPONSE_BYTES, _cards
            )
            invalid += skipped
            if not cards:
                if page == 1:
                    logger.warning(
                        "%s: keyword %r returned no results (check the "
                        "JSON-LD SearchResultsPage of the search page)",
                        SOURCE_NAME,
                        keyword,
                    )
                break
            fresh = [card for card in cards if card["id"] not in seen]
            seen.update(card["id"] for card in fresh)
            rows += fresh
    return rows, seen, invalid, pages


def _listings(rows, retained, descriptions) -> list[RawListing]:
    # The producer sorts the served cache by date, descending, with a stable
    # sort — so equal dates keep sweep order. That final order is what
    # `_core_order` carries.
    recent_order = {
        card["id"]: index
        for index, card in enumerate(
            sorted(retained, key=lambda card: card["date"], reverse=True)
        )
    }
    next_order = len(recent_order)
    listings = []
    for card in rows:
        identity = card["id"]
        payload = {
            **card,
            "_core_description": card["abstract"] or descriptions.get(identity, ""),
        }
        order = recent_order.get(identity)
        if order is None:
            order, next_order = next_order, next_order + 1
        payload["_core_order"] = order
        payload["_core_statistics_tags"] = [tag.lower() for tag in _tags(payload)]
        listings.append(
            RawListing(external_id=identity, url=_url(card), payload=payload)
        )
    return listings


class JobScout24Provider(BaseProvider):
    name = SOURCE_NAME

    def __init__(self):
        register_handlers()

    async def fetch_new(self, params, cursor, http):
        if not isinstance(params, dict) or params:
            raise ProviderConfigError("JobScout24 scope has no query parameters")
        cached = _cached_descriptions(cursor)
        rows, seen, invalid, pages = await _sweep(http)
        if not rows:
            # Five IT searches on a generalist board returning nothing is a
            # redesign or a block, so the run must fail instead of silently
            # emptying the corpus (the November 2026 redesign did exactly that).
            raise ProviderResponseError(f"{SOURCE_NAME}: sweep produced no cards")
        if invalid:
            logger.warning("%s: %d results that are not offers", SOURCE_NAME, invalid)

        retained = rows[:MAX_RECENT_JOBS]
        # The abstract is the description; only an item without one costs a
        # detail page, and only that detail goes to the cursor cache.
        descriptions, attempts, fetched, soft_block = await _fill_descriptions(
            http, [card for card in retained if not card["abstract"]], cached
        )
        return FetchResult(
            tuple(_listings(rows, retained, descriptions)),
            {
                "items_seen": len(seen),
                "invalid": invalid,
                "recent_items": len(retained),
                "details_cached": len(descriptions),
                "detail_attempts": attempts,
                "details_fetched": fetched,
                "descriptions": descriptions,
            },
            pages_fetched=pages,
            # DT-148 E1: un item ilegible NO congela `last_complete_at`. Antes
            # bastaba uno para marcar el barrido incompleto, y un anuncio
            # permanente dejaba el scope «parcial para siempre» — lo que además
            # impedía que el kill-switch reseteara su contador de bloqueos. El
            # recuento viaja en el cursor y `health` vigila la PROPORCIÓN.
            complete=soft_block is None,
            error="soft_block" if soft_block is not None else None,
            blocked_with=soft_block,
        )
