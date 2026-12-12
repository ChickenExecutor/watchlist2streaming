"""Common pieces for availability backends."""

from __future__ import annotations

import re
import time
import unicodedata
from dataclasses import dataclass
from typing import Any, Protocol

import requests

from ..models import Availability

USER_AGENT = "watchlist2streaming/1.0"


class Backend(Protocol):
    #: Short id, used as cache namespace.
    id: str

    def lookup(self, title: str, year: int | None) -> Availability:
        """Find the film and return its offers in the configured country."""

    # Optional: def localize(self, ref: str) -> dict
    #   Title ("title") and poster ("poster") of a film found earlier (Availability.ref)
    #   in the configured language, without looking up its offers again.


def normalize_title(title: str) -> str:
    text = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    text = text.lower().replace("&", "and")
    text = re.sub(r"^(the|a|an|der|die|das)\s+", "", text)
    return re.sub(r"[^a-z0-9]+", "", text)


@dataclass
class Candidate:
    """A search hit, reduced to what matching needs."""

    titles: list[str]
    year: int | None
    payload: Any
    rank: int = 0


def pick_best(candidates: list[Candidate], title: str, year: int | None) -> Candidate | None:
    """Pick the search hit that best matches a Letterboxd title and year.

    Year closeness weighs most (Letterboxd years can be off by one against
    other databases), then an exact title match, then the search rank.
    """
    if not candidates:
        return None
    wanted = normalize_title(title)

    def score(c: Candidate) -> float:
        s = 0.0
        if year is not None and c.year is not None:
            diff = abs(c.year - year)
            s += {0: 10, 1: 6}.get(diff, -10 if diff > 3 else 0)
        if wanted and any(normalize_title(t) == wanted for t in c.titles if t):
            s += 8
        s -= c.rank * 0.5
        return s

    best = max(candidates, key=score)
    # Reject hits that are clearly a different film.
    if year is not None and best.year is not None and abs(best.year - year) > 3:
        if not any(normalize_title(t) == wanted for t in best.titles if t):
            return None
    return best


def request_with_retry(
    session: requests.Session, method: str, url: str, *, retries: int = 3, **kwargs: Any
) -> requests.Response:
    """Send a request, backing off on HTTP 429 / 5xx."""
    kwargs.setdefault("timeout", 20)
    delay = 1.0
    for attempt in range(retries + 1):
        response = session.request(method, url, **kwargs)
        if response.status_code == 429 or response.status_code >= 500:
            if attempt == retries:
                break
            wait = float(response.headers.get("Retry-After") or delay)
            time.sleep(min(wait, 30))
            delay *= 2
            continue
        break
    response.raise_for_status()
    return response


def new_session() -> requests.Session:
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    return session
