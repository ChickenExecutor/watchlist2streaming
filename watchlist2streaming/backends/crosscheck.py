"""TMDB's offers, checked against JustWatch's: where the two disagree, the offer is flagged."""

from __future__ import annotations

import logging
from dataclasses import replace

from ..models import Availability, Offer, canonical_provider, dedupe_offers

log = logging.getLogger(__name__)

TMDB_ONLY = "tmdb_only"  # TMDB lists it, JustWatch does not
JW_ONLY = "jw_only"  # JustWatch lists it, TMDB does not


def _same(offer: Offer) -> tuple[str, str]:
    name = "".join(c for c in canonical_provider(offer.provider or "").lower() if c.isalnum())
    return name, offer.type


def merge(primary: Availability, other: Availability) -> Availability:
    """`primary` (TMDB) with every disagreement against `other` (JustWatch) marked in `Offer.check`."""
    if not (primary.found and other.found):
        return primary  # one of them does not know the film: nothing to compare
    theirs = {_same(o): o for o in other.offers}
    mine = {_same(o) for o in primary.offers}
    offers = []
    for o in primary.offers:
        match = theirs.get(_same(o))
        if match is None:
            offers.append(replace(o, check=TMDB_ONLY))
        else:  # confirmed: JustWatch also knows the languages (and the service's own page)
            offers.append(replace(o, audio=match.audio, subtitles=match.subtitles, url=match.url or o.url))
    offers += [replace(o, check=JW_ONLY) for o in other.offers if _same(o) not in mine]
    return replace(primary, offers=dedupe_offers(offers), runtime=primary.runtime or other.runtime,
                   genres=primary.genres or other.genres)


class CrossCheckBackend:
    """Looks a film up in both; answers like the primary backend (same id, so caches and settings stay)."""

    def __init__(self, primary, other) -> None:
        self.primary, self.other = primary, other
        self.id = primary.id + "+" + other.id  # its own cache: older, gap-ridden entries are not reused
        if hasattr(primary, "localize"):
            self.localize = primary.localize

    @property
    def country(self) -> str:
        return self.primary.country

    @property
    def language(self) -> str:
        return self.primary.language

    def lookup(self, title: str, year: int | None) -> Availability:
        result = self.primary.lookup(title, year)
        try:
            return merge(result, self.other.lookup(title, year))
        except Exception as exc:  # JustWatch is only the second opinion
            log.warning("Cross-check of %s failed: %s", title, exc)
            return result
