"""JustWatch backend: no key needed, includes rent/buy prices and direct links.

This uses JustWatch's undocumented GraphQL API (the one their website uses).
It can change or rate-limit without notice; if lookups start failing, switch
the app to the TMDB backend.
"""

from __future__ import annotations

import logging
from dataclasses import replace

import requests

from ..models import Availability, Offer, dedupe_offers, genres_from_justwatch, with_christmas
from .base import Candidate, new_session, pick_best, request_with_retry

GRAPHQL_URL = "https://apis.justwatch.com/graphql"
IMAGES = "https://images.justwatch.com"
SITE = "https://www.justwatch.com"

MONETIZATION = {
    "FLATRATE": "flatrate",
    "FLATRATE_AND_BUY": "flatrate",
    "FREE": "free",
    "ADS": "ads",
    "RENT": "rent",
    "BUY": "buy",
}

log = logging.getLogger(__name__)

QUERY_TEMPLATE = """
query GetSearchTitles(
  $searchTitlesFilter: TitleFilter!,
  $country: Country!,
  $language: Language!,
  $first: Int!,
  $offerFilter: OfferFilter!
) {
  popularTitles(
    country: $country
    filter: $searchTitlesFilter
    first: $first
    sortBy: POPULAR
    sortRandomSeed: 0
  ) {
    edges {
      node {
        id
        objectType
        content(country: $country, language: $language) {
          title
          originalReleaseYear
          runtime
          fullPath
          posterUrl(profile: S332, format: JPG)
          %(content_extra)s
        }
        offers(country: $country, platform: WEB, filter: $offerFilter) {
          monetizationType
          presentationType
          retailPriceValue
          currency
          standardWebURL
          %(extra)s
          package {
            clearName
            technicalName
            icon(profile: S100, format: PNG)
          }
        }
      }
    }
  }
}
"""

# Optional fields JustWatch may not know (it is an undocumented API): asked for first, dropped for good
# (until a restart) if refused. group -> (offer fields, content fields)
OPTIONAL_FIELDS = {
    "languages": ("audioLanguages subtitleLanguages", ""),
    "genres": ("", "genres { shortName }"),
}
_BROKEN: set[str] = set()  # field groups JustWatch refused


def build_query(groups) -> str:
    return QUERY_TEMPLATE % {
        "extra": " ".join(OPTIONAL_FIELDS[g][0] for g in groups),
        "content_extra": " ".join(OPTIONAL_FIELDS[g][1] for g in groups),
    }


QUERY = build_query(())


TITLE_QUERY = """
query GetTitleNode($id: ID!, $country: Country!, $language: Language!) {
  node(id: $id) {
    ... on MovieOrShow {
      content(country: $country, language: $language) {
        title
        posterUrl(profile: S332, format: JPG)
      }
    }
  }
}
"""


def _image(path: str | None) -> str | None:
    if not path:
        return None
    path = path.replace("{profile}", "s332").replace("{format}", "jpg")
    return path if path.startswith("http") else f"{IMAGES}{path}"


class JustWatchBackend:
    id = "justwatch"
    cache_id = "justwatch.3"  # .3: genres; .2: audio and subtitle languages. Older cached results lack them

    def __init__(
        self,
        country: str = "DE",
        language: str = "de",  # language of the titles; offers depend on the country only
        session: requests.Session | None = None,
    ) -> None:
        self.country = country
        self.language = language
        self.session = session or new_session()
        self._kinds = ["MOVIE"]  # object types a search asks for
        self._localize_broken = False  # set when JustWatch refuses the title-only query

    def _query(self, title: str, language: str) -> dict:
        wanted = [g for g in OPTIONAL_FIELDS if g not in _BROKEN]
        try:
            return self._query_with(title, language, build_query(wanted))
        except (RuntimeError, requests.HTTPError) as exc:
            if not wanted:
                raise
            # a schema error (GraphQL answers those with HTTP 400 or an "errors" list), or an outage.
            # The plain query tells which; if it works, find the field group that is refused.
            data = self._query_with(title, language, QUERY)
            for group in wanted:
                try:
                    self._query_with(title, language, build_query([group]))
                except (RuntimeError, requests.HTTPError):
                    _BROKEN.add(group)
                    log.warning("JustWatch refused the %s fields (%s): going without them", group, exc)
            return data

    def _query_with(self, title: str, language: str, query: str) -> dict:
        payload = {
            "operationName": "GetSearchTitles",
            "query": query,
            "variables": {
                "searchTitlesFilter": {"searchQuery": title, "objectTypes": self._kinds},
                "country": self.country,
                "language": language,
                "first": 8,
                "offerFilter": {"bestOnly": True},
            },
        }
        response = request_with_retry(self.session, "POST", GRAPHQL_URL, json=payload)
        data = response.json()
        if data.get("errors"):
            raise RuntimeError(f"JustWatch API error: {data['errors'][0].get('message')}")
        return data

    def _search(self, title: str) -> list[Candidate]:
        try:
            data = self._query(title, self.language)
        except RuntimeError:
            if self.language == "en":
                raise
            # JustWatch may not have titles in every language: ask in English instead
            data = self._query(title, "en")
        edges = (((data.get("data") or {}).get("popularTitles") or {}).get("edges")) or []
        candidates = []
        for i, edge in enumerate(edges):
            node = edge.get("node") or {}
            if node.get("objectType") not in (None, *self._kinds):
                continue
            content = node.get("content") or {}
            candidates.append(
                Candidate(
                    titles=[content.get("title", "")],
                    year=content.get("originalReleaseYear"),
                    payload=node,
                    rank=i,
                )
            )
        return candidates

    def lookup(self, title: str, year: int | None) -> Availability:
        best = pick_best(self._search(title), title, year)
        if best is None:
            return Availability.not_found()
        return self._availability(best.payload)

    def search_titles(self, title: str) -> list[Availability]:
        """Films and series matching a search, best first (for a one-off check; nothing is cached)."""
        self._kinds = ["MOVIE", "SHOW"]
        return [replace(self._availability(c.payload), kind="show" if c.payload.get("objectType") == "SHOW" else "movie")
                for c in self._search(title)[:6]]

    def _availability(self, node: dict) -> Availability:
        content = node.get("content") or {}

        offers: list[Offer] = []
        for o in node.get("offers") or []:
            offer_type = MONETIZATION.get(o.get("monetizationType", ""))
            if offer_type is None:  # e.g. CINEMA
                continue
            package = o.get("package") or {}
            offers.append(
                Offer(
                    provider=package.get("clearName") or package.get("technicalName") or "?",
                    type=offer_type,
                    price=o.get("retailPriceValue") if offer_type in ("rent", "buy") else None,
                    currency=o.get("currency"),
                    url=o.get("standardWebURL"),
                    logo=_image(package.get("icon")),
                    quality=o.get("presentationType"),
                    audio=[str(x) for x in o.get("audioLanguages") or []] or None,
                    subtitles=[str(x) for x in o.get("subtitleLanguages") or []] or None,
                )
            )

        full_path = content.get("fullPath")
        genres = genres_from_justwatch(content.get("genres"))
        return Availability(
            found=True,
            title=content.get("title"),
            year=content.get("originalReleaseYear"),
            poster=_image(content.get("posterUrl")),
            link=f"{SITE}{full_path}" if full_path else None,
            offers=dedupe_offers(offers),
            ref=node.get("id"),
            runtime=content.get("runtime") or None,
            genres=with_christmas(genres, content.get("title")),
        )

    def localize(self, ref: str) -> dict:
        """Title and poster in this language, without the offers (a much smaller answer)."""
        if self._localize_broken:
            raise RuntimeError("JustWatch title query unavailable")
        payload = {
            "operationName": "GetTitleNode",
            "query": TITLE_QUERY,
            "variables": {"id": ref, "country": self.country, "language": self.language},
        }
        data = request_with_retry(self.session, "POST", GRAPHQL_URL, json=payload).json()
        content = ((data.get("data") or {}).get("node") or {}).get("content")
        if data.get("errors") or not content:
            # the undocumented API may not take this query (or this language): stop asking
            self._localize_broken = True
            raise RuntimeError("JustWatch title query failed")
        return {"title": content.get("title"), "poster": _image(content.get("posterUrl"))}
