"""JustWatch first; TMDB (when it has a key) fills in what JustWatch lacks: poster, runtime, or the whole film."""

from __future__ import annotations

import logging
from dataclasses import replace

from ..models import Availability

log = logging.getLogger(__name__)


def fill(primary: Availability, other: Availability) -> Availability:
    """`primary` with its gaps filled from `other` (offers stay the primary's own)."""
    if not other.found:
        return primary
    return replace(
        primary,
        poster=primary.poster or other.poster,
        runtime=primary.runtime or other.runtime,
        year=primary.year or other.year,
        title=primary.title or other.title,
        genres=primary.genres or other.genres,
    )


class FallbackBackend:
    """Answers like the primary backend (same id, so caches and settings stay)."""

    def __init__(self, primary, other) -> None:
        self.primary, self.other = primary, other
        self.id = primary.id
        self.cache_id = getattr(primary, "cache_id", primary.id) + "+" + other.id  # its own cache: older, gap-ridden entries are not reused
        if hasattr(primary, "localize"):
            self.localize = primary.localize

    @property
    def country(self) -> str:
        return self.primary.country

    @property
    def language(self) -> str:
        return self.primary.language

    def _second(self, title: str, year: int | None) -> Availability | None:
        try:
            return self.other.lookup(title, year)
        except Exception as exc:
            log.warning("TMDB fallback for %s failed: %s", title, exc)
            return None

    def lookup(self, title: str, year: int | None) -> Availability:
        try:
            result = self.primary.lookup(title, year)
        except Exception:
            second = self._second(title, year)
            if second is None or not second.found:
                raise
            return replace(second, ref=None)  # its id is TMDB's: no use for the primary's localize
        if result.found and result.poster and result.runtime and result.genres:
            return result
        second = self._second(title, year)
        if second is None or not second.found:
            return result
        if not result.found:
            return replace(second, ref=None)
        return fill(result, second)
