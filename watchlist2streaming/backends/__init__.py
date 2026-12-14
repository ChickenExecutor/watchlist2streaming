"""Availability backends. Each one turns (title, year) into offers for one country."""

from .base import Backend
from .crosscheck import CrossCheckBackend
from .fallback import FallbackBackend
from .justwatch import JustWatchBackend
from .tmdb import TMDBBackend

BACKEND_IDS = ("justwatch", "tmdb")  # the first one is the default

__all__ = ["Backend", "BACKEND_IDS", "JustWatchBackend", "TMDBBackend", "backend_language", "make_backend"]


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
# more languages the data sources know: titles in a country's language (to find films on YouTube)
TITLE_LANGUAGES = {
    **TMDB_LANGUAGES,
    "cs": "cs-CZ", "da": "da-DK", "el": "el-GR", "fi": "fi-FI", "hu": "hu-HU", "ja": "ja-JP",
    "ko": "ko-KR", "no": "no-NO", "pl": "pl-PL", "sv": "sv-SE", "tr": "tr-TR",
}


def backend_language(backend_id: str, language: str) -> str:
    """The language code a backend is asked for, for an interface language (en, de, fr, ...)."""
    if backend_id == "tmdb":
        return TITLE_LANGUAGES.get(language, "en-US")
    return language if language in TITLE_LANGUAGES else "en"


def make_backend(
    backend_id: str, *, tmdb_key: str | None = None, country: str = "DE", language: str = "en",
    crosscheck: bool = True,
) -> Backend:
    """Build a backend. `language` (en, de, fr, ...) sets the language of titles and posters."""
    if backend_id == "tmdb":
        tmdb = TMDBBackend(tmdb_key or "", country=country, language=backend_language("tmdb", language))
        if not crosscheck:
            return tmdb
        second = JustWatchBackend(country=country, language="en")  # only its offers are used
        return CrossCheckBackend(tmdb, second)
    if backend_id == "justwatch":
        jw = JustWatchBackend(country=country, language=backend_language("justwatch", language))
        if tmdb_key and crosscheck:  # TMDB fills the gaps (pictures, runtime) when the server has a key
            return FallbackBackend(jw, TMDBBackend(tmdb_key, country=country, language=backend_language("tmdb", language)))
        return jw
    raise ValueError(f"Unknown backend: {backend_id}")
