"""Availability backends. Each one turns (title, year) into offers for one country."""

from .base import Backend
from .justwatch import JustWatchBackend
from .tmdb import TMDBBackend

BACKEND_LABELS = {
    "justwatch": "JustWatch (prices & direct links, no key)",
    "tmdb": "TMDB (official API, needs free key)",
}

__all__ = ["Backend", "BACKEND_LABELS", "JustWatchBackend", "TMDBBackend", "make_backend"]


def make_backend(backend_id: str, *, tmdb_key: str | None = None, country: str = "DE") -> Backend:
    if backend_id == "tmdb":
        return TMDBBackend(tmdb_key or "", country=country)
    if backend_id == "justwatch":
        return JustWatchBackend(country=country)
    raise ValueError(f"Unknown backend: {backend_id}")
