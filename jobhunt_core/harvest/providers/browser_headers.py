"""Shared request headers and page budget of the native producers.

These headers present the harvest as Chrome 131, which it is not. Signing as
`SwissJobHunter/1.0` was measured on 2026-12-29 (R-58 of DT-151): every other
working source accepted it, but ISP's Workday answered 429 to 5 of 6 requests
against 0 of 6 with these headers. The owner decided to keep
them for the sources that work; do not add more browser traits to get past a block.

Accept-Encoding is deliberately absent: httpx negotiates the codecs it can
actually decompress.
"""

_CHROME_MAJOR = "131"

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
DEFAULT_ACCEPT_LANGUAGE = "de-CH,de;q=0.9,fr;q=0.8,en;q=0.7"

BROWSER_HEADERS = {
    "User-Agent": DEFAULT_USER_AGENT,
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": DEFAULT_ACCEPT_LANGUAGE,
    "Sec-CH-UA": (
        f'"Chromium";v="{_CHROME_MAJOR}", '
        f'"Google Chrome";v="{_CHROME_MAJOR}", '
        '"Not?A_Brand";v="24"'
    ),
    "Sec-CH-UA-Mobile": "?0",
    "Sec-CH-UA-Platform": '"Linux"',
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
}

MAX_PAGES_PARAM = "max_pages"


def swept(exhausted: bool, pages: int, budget: int) -> bool:
    """Did the sweep do the whole job? One rule for every provider (DT-148 E2).

    The listing running out (`exhausted`) or reaching the page budget —declared
    by the scope or the provider's own cap— is a COMPLETE harvest: it is the
    work the sweep set out to do (D7). Only `exhausted` can back `exhaustive`.
    Measured 2026-12-09: gastrojob and myscience fill their undeclared cap
    every sweep; a declared-only rule would leave them partial forever.
    """
    return exhausted or pages >= budget


def page_budget(params, cap):
    """Declared page budget of a scope, or None. Operational, never semantic.

    Sweeping a declared budget counts as a COMPLETE harvest: it is exactly the
    work the scope asked for. Validation happens before any request, so a typo
    is a permanent configuration error instead of a silently truncated sweep.
    """
    from jobhunt_core.harvest.provider import ProviderConfigError

    if MAX_PAGES_PARAM not in params:
        return None
    budget = params[MAX_PAGES_PARAM]
    if type(budget) is not int or not 0 < budget <= cap:
        raise ProviderConfigError(
            f"{MAX_PAGES_PARAM} must be an integer between 1 and {cap}"
        )
    return budget
