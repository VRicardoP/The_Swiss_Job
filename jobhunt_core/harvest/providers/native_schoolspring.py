"""ZIS openings from its applicant-tracking board on SchoolSpring (2026-12-16).

Why it exists: zis.ch answers with a Cloudflare challenge, which this harvester
does not evade, so the school's own board (`swiss_schools_zis`) is parked. ZIS
publishes its openings on PowerSchool's SchoolSpring; its former TalentEd URL
(zurichinternational.tedk12.com) now redirects there for most clients.

How: the public job board at zurichinternational.schoolspring.com is a SPA
that reads `api.schoolspring.com` WITHOUT authentication (no robots.txt on the
API host; the board's own robots.txt disallows nothing). The list gives id,
title, campus and date; the detail of each job adds its description.

Same contract as the rest of the school family: an empty list is the NORMAL
state, and a response we cannot recognise is a failure, never "no vacancies".
"""

import html
import json

import httpx

from jobhunt_core.harvest.identity import register_extractor
from jobhunt_core.harvest.normalize import register_normalizer
from jobhunt_core.harvest.provider import (
    BaseProvider,
    ProviderConfigError,
    ProviderResponseError,
)
from jobhunt_core.harvest.providers.browser_headers import MAX_PAGES_PARAM
from jobhunt_core.harvest.providers.native_swiss_schools import (
    PAGE_PAUSE_S,
    _content,
    _pause,
    _read,
    _text,
)
from jobhunt_core.harvest.providers.rss_text import strip_html_tags
from jobhunt_core.harvest.types import FetchResult, RawListing

SOURCE_NAME = "swiss_schools_zis_schoolspring"
API_URL = "https://api.schoolspring.com/api/Jobs"
DOMAIN = "zurichinternational.schoolspring.com"
SCHOOL_ID = "zis_zurich"
SCHOOL_NAME = "Zurich International School"
CITY = "Zurich"
PAGE_SIZE = 50
# ZIS lists a handful of openings; four pages is far above any month seen.
MAX_PAGES = 4
MAX_DESCRIPTION_CHARS = 5000


def _list_url(page: int) -> str:
    # Every filter must be present, even empty: the SPA sends them all.
    filters = "&".join(
        f"{name}="
        for name in (
            "keyword",
            "location",
            "category",
            "gradelevel",
            "jobtype",
            "organization",
            "swLat",
            "swLon",
            "neLat",
            "neLon",
        )
    )
    return (
        f"{API_URL}/GetPagedJobsWithSearch?domainName={DOMAIN}&{filters}"
        f"&page={page}&size={PAGE_SIZE}&sortDateAscending=false"
    )


def _value(text: str) -> dict:
    """The `value` of a `{"success": true, ...}` envelope, or a failure."""
    try:
        body = json.loads(text)
    except ValueError as exc:
        raise ProviderResponseError("SchoolSpring answered non-JSON") from exc
    if (
        not isinstance(body, dict)
        or body.get("success") is not True
        or not isinstance(body.get("value"), dict)
    ):
        raise ProviderResponseError("SchoolSpring envelope not recognised")
    return body["value"]


def jobs_of(text: str) -> list[dict]:
    jobs = _value(text).get("jobsList")
    if not isinstance(jobs, list):
        raise ProviderResponseError("SchoolSpring list without jobsList")
    return jobs


def job_row(job: dict) -> dict | None:
    """The listing a list entry describes; None when it lacks id or title."""
    if not isinstance(job, dict):
        return None
    job_id = job.get("jobId")
    title = html.unescape(_text(job.get("title")))
    if type(job_id) is not int or not title:
        return None
    # "Adliswil, Outside US and Canada": the campus town, then a US-centric
    # region label that says nothing here.
    town = _text(job.get("location")).split(",", 1)[0].strip()
    return {
        "source_id": str(job_id),
        "title": title,
        "company": SCHOOL_NAME,
        "location": f"{town or CITY}, CH",
        "url": f"https://{DOMAIN}/?jobid={job_id}",
        "school_id": SCHOOL_ID,
        "language": "en",
        "campus": _text(job.get("employer")) or None,
        "date_published": _text(job.get("displayDate")) or None,
    }


def description_of(text: str) -> str | None:
    info = _value(text).get("jobInfo")
    raw = info.get("jobDescription") if isinstance(info, dict) else None
    if not isinstance(raw, str):
        return None
    return strip_html_tags(html.unescape(raw))[:MAX_DESCRIPTION_CHARS] or None


def register_handlers() -> None:
    register_normalizer(SOURCE_NAME, _content)
    register_extractor(
        SOURCE_NAME, lambda raw: (_text(raw.get("title")), _text(raw.get("company")))
    )


async def _list(http) -> tuple[list[dict], int, int]:
    """(rows, invalid entries, pages read)."""
    rows, invalid, pages = [], 0, 0
    for page in range(1, MAX_PAGES + 1):
        if pages:
            await _pause(PAGE_PAUSE_S)
        jobs = jobs_of(await _read(http, _list_url(page)))
        pages += 1
        for job in jobs:
            row = job_row(job)
            if row is None:
                invalid += 1
            else:
                rows.append(row)
        if len(jobs) < PAGE_SIZE:
            break
    return rows, invalid, pages


async def _describe(http, rows: list[dict]) -> None:
    """Adds each job's description. A missing detail keeps the listing."""
    for row in rows:
        await _pause(PAGE_PAUSE_S)
        try:
            text = await _read(
                http, f"{API_URL}/{row['source_id']}?domainName={DOMAIN}"
            )
            row["description"] = description_of(text)
        except (httpx.HTTPStatusError, ProviderResponseError):
            # El detalle es un adorno: la oferta ya está identificada.
            row["description"] = None


class SchoolSpringProvider(BaseProvider):
    """ZIS through SchoolSpring. Zero vacancies is a RESULT."""

    name = SOURCE_NAME
    SEMANTIC_PARAMS = ()

    def __init__(self):
        register_handlers()

    async def fetch_new(self, params, cursor, http):
        if not isinstance(params, dict) or set(params) - {MAX_PAGES_PARAM}:
            raise ProviderConfigError(f"{SOURCE_NAME} scope takes no query parameters")
        rows, invalid, pages = await _list(http)
        if invalid and not rows:
            raise ProviderResponseError("SchoolSpring jobs have no usable identity")
        await _describe(http, rows)
        listings = tuple(
            RawListing(
                external_id=f"{SCHOOL_ID}:{row['source_id']}",
                url=row["url"],
                payload=row,
            )
            for row in rows
        )
        return FetchResult(
            listings,
            {
                "pages": pages,
                "vacancies": len(listings),
                "invalid": invalid,
                "verified_empty": not listings,
            },
            pages_fetched=pages + len(rows),
            complete=True,
        )
