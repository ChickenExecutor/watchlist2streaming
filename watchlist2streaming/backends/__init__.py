"""Availability backends. Each one turns (title, year) into offers for one country."""

from .base import Backend
from .justwatch import JustWatchBackend
from .tmdb import TMDBBackend

BACKEND_IDS = ("tmdb", "justwatch")  # the first one is the default

__all__ = ["Backend", "BACKEND_IDS", "JustWatchBackend", "TMDBBackend", "make_backend"]


TMDB_LANGUAGES = {
    "en": "en-US",
    "de": "de-DE",
    "fr": "fr-FR",
    "es": "es-ES",
    "it": "it-IT",
    "nl": "nl-NL",
    "pt": "pt-BR",
    "uk": "uk-UA",
    "ru": "ru-RU",
    "ar": "ar-SA",
    "fa": "fa-IR",
}


def make_backend(
    backend_id: str, *, tmdb_key: str | None = None, country: str = "DE", language: str = "en"
) -> Backend:
    """Build a backend. `language` (en/de) sets the language of titles and posters where supported."""
    if backend_id == "tmdb":
        return TMDBBackend(tmdb_key or "", country=country, language=TMDB_LANGUAGES.get(language, "en-US"))
    if backend_id == "justwatch":
        return JustWatchBackend(country=country)
    raise ValueError(f"Unknown backend: {backend_id}")
