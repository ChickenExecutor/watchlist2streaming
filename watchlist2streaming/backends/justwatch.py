"""JustWatch backend: no key needed, includes rent/buy prices and direct links.

This uses JustWatch's undocumented GraphQL API (the one their website uses).
It can change or rate-limit without notice; if lookups start failing, switch
the app to the TMDB backend.
"""

from __future__ import annotations

import requests

from ..models import Availability, Offer, dedupe_offers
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

QUERY = """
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
          fullPath
          posterUrl(profile: S332, format: JPG)
        }
        offers(country: $country, platform: WEB, filter: $offerFilter) {
          monetizationType
          presentationType
          retailPriceValue
          currency
          standardWebURL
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


def _image(path: str | None) -> str | None:
    if not path:
        return None
    path = path.replace("{profile}", "s332").replace("{format}", "jpg")
    return path if path.startswith("http") else f"{IMAGES}{path}"


class JustWatchBackend:
    id = "justwatch"

    def __init__(
        self,
        country: str = "DE",
        language: str = "de",  # language of the titles; offers depend on the country only
        session: requests.Session | None = None,
    ) -> None:
        self.country = country
        self.language = language
        self.session = session or new_session()

    def _query(self, title: str, language: str) -> dict:
        payload = {
            "operationName": "GetSearchTitles",
            "query": QUERY,
            "variables": {
                "searchTitlesFilter": {"searchQuery": title, "objectTypes": ["MOVIE"]},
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
            if node.get("objectType") not in (None, "MOVIE"):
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
        node = best.payload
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
                )
            )

        full_path = content.get("fullPath")
        return Availability(
            found=True,
            title=content.get("title"),
            year=content.get("originalReleaseYear"),
            poster=_image(content.get("posterUrl")),
            link=f"{SITE}{full_path}" if full_path else None,
            offers=dedupe_offers(offers),
        )
