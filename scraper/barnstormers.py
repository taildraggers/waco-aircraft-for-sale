"""Scraper for Waco aircraft listings on barnstormers.com.

Listings come from a Barnstormers advanced search on the ad headline "waco".
Only whole-aircraft-for-sale listings are published: each ad's title must
name a Waco - and not just Waco, Texas - and no other airplane make, and
titles that look like parts/accessories/services/rides/raffles are dropped.
Surviving titles are rewritten to a canonical "YEAR Waco MODEL" form, led by
the UPF-7, YMF and Taperwing lines, so every listing follows the same format.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup

from .common import (
    MIN_AIRCRAFT_PRICE,
    Listing,
    extract_date,
    extract_location,
    extract_price,
    fetch,
    format_aircraft_title,
    price_value,
)

SITE_NAME = "Barnstormers.com"
BASE = "https://www.barnstormers.com"
MAKE = "Waco"

# Barnstormers advanced search for ads whose headline contains "waco".
SEARCH_URLS = [
    f"{BASE}/cat_search.php?headline=waco&body=&part_num=&mfg=&model="
    "&user__profile__company=&user__last_name=&user__first_name="
    "&user__profile__country=&specialcase__state=&user__profile__city="
    "&user__profile__uzip=&specialcase__phone=&user__email=&my_cats__name="
    "&price__gte=&price__lte=&search_type=advanced&keyword=",
]

MAX_PAGES = 15
LISTING_LINK_RE = re.compile(r"^/classified-(\d+)-(.+)\.html$")
GENERIC_SITE_TITLE_SNIPPET = "barnstormers.com find aircraft"

_WACO_RE = re.compile(r"\bwaco\b", re.IGNORECASE)
# "Waco, TX" / "Waco Texas" is a city, not an airplane.
_WACO_CITY_RE = re.compile(r"\bwaco\s*,?\s*(?:tx|texas)\b", re.IGNORECASE)
_SEP = r"\s?-?\s?"
# Waco's three-letter designations (engine, wing/airframe, series), with the
# series number and any variant letter that follows ("UPF-7", "YMF-5D",
# "YKS 6", "YMF 5 D" - URL slugs read hyphens as spaces; a spaced-out letter
# only for C/D, since "A"/"B" are more often just words). Only known codes are accepted,
# so ordinary three-letter words never match.
_CODES = (
    "upf ypf zpf kpf ymf qcf rnf knf inf mnf onf ubf gxe "
    "ato bto cto jto pto qto rto kto "
    "ukc ykc ukc cjc ibc uic ujc yoc uoc "
    "uks yks zks vks dks eks aks "
    "eqc aqc yqc zqc dqc cqc uqc gqc "
    "agc zgc egc vgc ugc "
    "sre are hre zre cre ure "
    "cuc cto ctu"
).split()
_CODE_RE = re.compile(
    rf"\b({'|'.join(sorted(set(_CODES), key=len, reverse=True))}){_SEP}(\d{{1,2}})?"
    rf"(?:([a-d])|{_SEP}([cd]))?(?![\da-z])",
    re.IGNORECASE,
)
# The UPF-7's military trainer designation.
_PT14_RE = re.compile(rf"\bpt{_SEP}14(?!\d)", re.IGNORECASE)
# Named lines, most specific first.
_NAME_RULES = [
    (re.compile(r"taper\s*-?\s*wing", re.IGNORECASE), "Taperwing"),
    (re.compile(r"\baristocrat\b", re.IGNORECASE), "Aristocrat"),
    (re.compile(r"custom\s*cabin", re.IGNORECASE), "Custom Cabin"),
    (re.compile(r"standard\s*cabin", re.IGNORECASE), "Standard Cabin"),
    (re.compile(r"\bcabin\b", re.IGNORECASE), "Cabin"),
    (re.compile(rf"\bwaco{_SEP}(10|9)(?!\d)", re.IGNORECASE), None),
]
# Other makes. A "Waco" title naming one of these is a comparison, a mixed
# ad, or some other airplane located in Waco, and is dropped.
_OTHER_MAKE_RE = re.compile(
    r"stearman|great\s*lakes|tiger\s*moth|\bfleet\b|\bpitts\b|\bcub\b|piper|cessna|beech|mooney|cirrus",
    re.IGNORECASE,
)


def _extract_model(title: str) -> tuple[str, str] | None:
    if not _WACO_RE.search(_WACO_CITY_RE.sub("", title)) or _OTHER_MAKE_RE.search(title):
        return None
    parts = []
    match = _CODE_RE.search(title)
    if match:
        code, series, letter, spaced_letter = match.groups()
        letter = letter or spaced_letter
        parts.append(code.upper() + (f"-{series}" if series else "") + (letter.upper() if letter else ""))
    elif _PT14_RE.search(title):
        parts.append("PT-14")
    for pattern, canonical in _NAME_RULES:
        name_match = pattern.search(title)
        if name_match:
            parts.append(canonical or f"Waco {name_match.group(1)}")
            break
    model = " ".join(parts)
    # "Waco 10" already names the make.
    if model.startswith("Waco "):
        return "", model
    return MAKE, model


def _title_from_url(url: str) -> str:
    """Listing pages share a generic <title>/<h1>, but the URL slug is the ad's own title."""
    slug = url.rstrip("/").rsplit("/", 1)[-1]
    match = LISTING_LINK_RE.match("/" + slug)
    if not match:
        return unquote(slug)
    return unquote(match.group(2)).replace("-", " ").strip()


def _find_listing_links(html: str) -> set[str]:
    soup = BeautifulSoup(html, "lxml")
    links = set()
    for a in soup.find_all("a", href=True):
        href = urlparse(urljoin(BASE, a["href"])).path
        if LISTING_LINK_RE.match(href):
            links.add(urljoin(BASE, href))
    return links


def _page_url(search_url: str, page: int) -> str:
    """Build a search results page's URL directly by setting its page=<n>
    query parameter, rather than hunting for "Next" links - Barnstormers'
    pager renders as bare page-number buttons with no "Next" text or
    rel="next" for a link-following heuristic to find.
    """
    if page <= 1:
        return search_url
    parts = urlparse(search_url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "page"]
    query.append(("page", str(page)))
    return urlunparse(parts._replace(query=urlencode(query)))


def _debug_dump_hrefs(html: str, limit: int = 25) -> None:
    soup = BeautifulSoup(html, "lxml")
    hrefs = [a["href"] for a in soup.find_all("a", href=True)]
    interesting = [h for h in hrefs if "classified" in h.lower() or "waco" in h.lower()]
    sample = interesting[:limit] or hrefs[:limit]
    print(f"  [debug] {len(hrefs)} total <a href> on page; sample: {sample}")


def _parse_detail_page(url: str, html: str) -> Listing | None:
    soup = BeautifulSoup(html, "lxml")

    title_tag = soup.find("h1") or soup.find("title")
    title = title_tag.get_text(strip=True) if title_tag else None
    if title:
        title = re.sub(r"\s*[\|\-]\s*Barnstormers.*$", "", title, flags=re.IGNORECASE).strip()
    if not title or GENERIC_SITE_TITLE_SNIPPET in title.lower():
        title = _title_from_url(url)
    if not title:
        return None

    text = soup.get_text(" ", strip=True)

    formatted_title = format_aircraft_title(title, text, _extract_model)
    if not formatted_title:
        return None
    title = formatted_title

    price = extract_price(text)
    value = price_value(price)
    if value is not None and value < MIN_AIRCRAFT_PRICE:
        return None
    location = extract_location(text)
    date_posted = extract_date(text)

    return Listing(
        title=title,
        price=price,
        location=location,
        date_posted=date_posted,
        site=SITE_NAME,
        url=url,
    )


def scrape() -> list[Listing]:
    print(f"[{SITE_NAME}] starting scrape")
    all_links: set[str] = set()

    for search_url in SEARCH_URLS:
        seen_this_search: set[str] = set()
        for page in range(1, MAX_PAGES + 1):
            url = _page_url(search_url, page)
            html = fetch(url)
            if not html:
                break
            links = _find_listing_links(html)
            new_links = links - seen_this_search
            print(f"  [search page {page}]: {len(links)} links ({len(new_links)} new)")
            if page == 1 and not links:
                _debug_dump_hrefs(html)
            seen_this_search |= links
            if not new_links:
                break
        all_links |= seen_this_search

    print(f"[{SITE_NAME}] {len(all_links)} unique listing URLs found")

    listings: list[Listing] = []
    for url in sorted(all_links):
        html = fetch(url)
        if not html:
            continue
        listing = _parse_detail_page(url, html)
        if listing:
            listings.append(listing)

    print(f"[{SITE_NAME}] parsed {len(listings)} listings")
    return listings
