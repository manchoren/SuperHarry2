"""Host-side public search for an already approved browser task."""

import json
import os
import re
from urllib.parse import parse_qs, urlsplit

from .browser_tasks import validate_browser_url

from .search_provider_limits import MwmblLimiterError, configured_mwmbl_limiter
from .search_providers import create_search_provider, SearchProviderUnavailable


class NoUsableSearchResults(SearchProviderUnavailable):
    """A valid search returned no pages eligible for browsing."""


def search_mwmbl_urls(
    query,
    *,
    mediator,
    authorized,
    cancelled,
    environ=None,
    limiter_factory=configured_mwmbl_limiter,
):
    """Return a small ordered URL list using only the host mediator and ledger."""
    environment = os.environ if environ is None else environ
    try:
        limiter = limiter_factory(environ=environment)
    except MwmblLimiterError as error:
        raise SearchProviderUnavailable(str(error)) from error

    def mediated_get(url):
        return mediator.retrieve_browser(
            {"method": "GET", "url": url}, authorized=authorized, cancelled=cancelled,
        )

    provider = create_search_provider(
        environment.get("WEB_SEARCH_PROVIDER", "mwmbl"), mediated_get, limiter,
        endpoint=environment.get("MWMBL_SEARCH_ENDPOINT"), max_results=5,
    )
    results = provider.search(query)
    urls = [result.url for result in results]
    if not urls:
        raise NoUsableSearchResults("Mwmbl did not return any usable public pages.")
    return urls


def commons_image_search_url(keywords):
    from urllib.parse import urlencode

    return "https://commons.wikimedia.org/w/api.php?" + urlencode({
        "action": "query", "format": "json", "formatversion": 2, "generator": "search",
        "gsrnamespace": 6, "gsrlimit": 6, "prop": "imageinfo", "iiprop": "url|mime",
        "iiurlwidth": 800, "gsrsearch": keywords,
    })


def is_commons_image_search(url):
    if not isinstance(url, str) or not url.startswith("https://commons.wikimedia.org/w/api.php?"):
        return False
    query = parse_qs(urlsplit(url).query).get("gsrsearch")
    return bool(query and url == commons_image_search_url(query[0]))


def commons_candidates(body):
    data = json.loads(body)
    if not isinstance(data, dict) or "error" in data:
        raise ValueError("Commons API error")
    query = data.get("query", {} if data.get("batchcomplete") is True else None)
    pages = query.get("pages", []) if isinstance(query, dict) else None
    if not isinstance(pages, list) or any(
        not isinstance(page, dict) or type(page.get("index")) is not int for page in pages
    ):
        raise ValueError("Invalid Commons pages")
    images = []
    for page in sorted(pages, key=lambda item: item["index"]):
        entries = page.get("imageinfo")
        if not isinstance(entries, list) or not entries or not isinstance(entries[0], dict):
            continue
        info = entries[0]
        if info.get("mime") not in ("image/jpeg", "image/png"):
            continue
        for raw in (info.get("thumburl"), info.get("url")):
            if not isinstance(raw, str):
                continue
            url = raw.partition("?")[0]
            if len(url) > 512 or not re.fullmatch(
                r"https://(?:thumb|upload)\.wikimedia\.org/wikipedia/commons/[\w./%~-]+\.(?:jpe?g|png)",
                url, re.ASCII | re.I,
            ):
                continue
            try:
                validate_browser_url(url)
            except ValueError:
                continue
            if url not in images:
                images.append(url)
            break
        if len(images) == 4:
            break
    return images
