"""TMDB backend: official API, free key, watch-provider data supplied by JustWatch.

TMDB tells which services offer a film per country, but not prices or
direct links to the services. Get a key at https://www.themoviedb.org/settings/api
(either the v3 "API Key" or the v4 "Read Access Token" works).
"""

from __future__ import annotations

import requests

from ..models import Availability, Offer, dedupe_offers, genres_from_tmdb, with_christmas
from .base import Candidate, new_session, pick_best, request_with_retry

API = "https://api.themoviedb.org/3"
IMAGES = "https://image.tmdb.org/t/p"
TMDB_TYPES = ("flatrate", "free", "ads", "rent", "buy")


def _genres(details: dict) -> list[str]:
    """Our genre keys of a TMDB film or series; "christmas" from TMDB's keywords (or a Christmas title)."""
    keywords = details.get("keywords") or {}
    names = [k.get("name", "") for k in (keywords.get("keywords") or keywords.get("results") or [])]
    christmas = any("christmas" in n.lower() for n in names)
    return with_christmas(genres_from_tmdb(details.get("genres")), details.get("title") or details.get("name"), christmas)


def _year(date_str: str | None) -> int | None:
    try:
        return int((date_str or "")[:4])
    except ValueError:
        return None


class TMDBBackend:
    id = "tmdb"
    cache_id = "tmdb.2"  # .2: results carry genres

    def __init__(
        self,
        api_key: str,
        country: str = "DE",
        language: str = "en-US",
        session: requests.Session | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("A TMDB API key or read access token is required")
        self.country = country
        self.language = language
        self.session = session or new_session()
        self._params: dict[str, str] = {}
        if api_key.startswith("eyJ"):  # v4 read access token (a JWT)
            self.session.headers["Authorization"] = f"Bearer {api_key}"
        else:
            self._params["api_key"] = api_key

    def _get(self, path: str, **params: object) -> dict:
        response = request_with_retry(
            self.session, "GET", f"{API}{path}", params={**self._params, **params}
        )
        return response.json()

    def _search(self, title: str, year: int | None) -> list[Candidate]:
        attempts = [{"primary_release_year": year}] if year else []
        attempts.append({})  # fall back to a search without year
        for extra in attempts:
            # Search in English: Letterboxd titles are English, which makes matching reliable.
            data = self._get(
                "/search/movie",
                query=title,
                language="en-US",
                include_adult="false",
                **extra,
            )
            results = data.get("results") or []
            if results:
                return [
                    Candidate(
                        titles=[r.get("title", ""), r.get("original_title", "")],
                        year=_year(r.get("release_date")),
                        payload=r,
                        rank=i,
                    )
                    for i, r in enumerate(results[:10])
                ]
        return []

    def lookup(self, title: str, year: int | None) -> Availability:
        best = pick_best(self._search(title, year), title, year)
        if best is None:
            return Availability.not_found()
        movie = best.payload

        # One call for the title/poster in the chosen language and the watch providers.
        details = self._get(
            f"/movie/{movie['id']}",
            language=self.language,
            append_to_response="watch/providers,keywords",
        )
        providers = details.get("watch/providers") or {}
        region = (providers.get("results") or {}).get(self.country) or {}

        offers: list[Offer] = []
        for offer_type in TMDB_TYPES:
            for p in region.get(offer_type) or []:
                offers.append(
                    Offer(
                        provider=p.get("provider_name", "?"),
                        type=offer_type,
                        logo=f"{IMAGES}/w92{p['logo_path']}" if p.get("logo_path") else None,
                        url=region.get("link"),
                    )
                )

        poster = details.get("poster_path") or movie.get("poster_path")
        return Availability(
            found=True,
            title=details.get("title") or movie.get("title"),
            year=best.year,
            poster=f"{IMAGES}/w342{poster}" if poster else None,
            link=region.get("link") or f"https://www.themoviedb.org/movie/{movie['id']}",
            offers=dedupe_offers(offers),
            ref=str(movie["id"]),
            runtime=details.get("runtime") or None,
            genres=_genres(details),
        )

    def search_titles(self, title: str) -> list[Availability]:
        """Films and series matching a search, best first (for a one-off check; nothing is cached)."""
        data = self._get("/search/multi", query=title, language=self.language, include_adult="false")
        hits = [r for r in data.get("results") or [] if r.get("media_type") in ("movie", "tv")][:5]
        found = []
        for hit in hits:
            movie = hit["media_type"] == "movie"
            details = self._get(f"/{hit['media_type']}/{hit['id']}", language=self.language,
                                append_to_response="watch/providers")
            region = ((details.get("watch/providers") or {}).get("results") or {}).get(self.country) or {}
            offers = [
                Offer(provider=p.get("provider_name", "?"), type=offer_type,
                      logo=f"{IMAGES}/w92{p['logo_path']}" if p.get("logo_path") else None, url=region.get("link"))
                for offer_type in TMDB_TYPES for p in region.get(offer_type) or []
            ]
            poster = details.get("poster_path") or hit.get("poster_path")
            runtime = details.get("runtime") if movie else (details.get("episode_run_time") or [None])[0]
            found.append(Availability(
                found=True,
                title=details.get("title") if movie else details.get("name"),
                year=_year(details.get("release_date") if movie else details.get("first_air_date")),
                poster=f"{IMAGES}/w342{poster}" if poster else None,
                link=region.get("link") or f"https://www.themoviedb.org/{hit['media_type']}/{hit['id']}",
                offers=dedupe_offers(offers), runtime=runtime or None, kind="movie" if movie else "show",
            ))
        return found

    def localize(self, ref: str) -> dict:
        details = self._get(f"/movie/{int(ref)}", language=self.language)
        poster = details.get("poster_path")
        return {"title": details.get("title"), "poster": f"{IMAGES}/w342{poster}" if poster else None}
