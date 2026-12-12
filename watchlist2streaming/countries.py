"""Countries a profile can choose: where streaming offers are looked up.

The names are shown in the browser's language (Intl.DisplayNames); the language
is the one most video titles there are in (for finding films on YouTube).
"""

from __future__ import annotations

DEFAULT_COUNTRY = "DE"

# code -> main language (ISO 639-1)
COUNTRY_LANGUAGES: dict[str, str] = {
    "AR": "es", "AT": "de", "AU": "en", "BE": "nl", "BR": "pt", "CA": "en", "CH": "de", "CZ": "cs",
    "DE": "de", "DK": "da", "ES": "es", "FI": "fi", "FR": "fr", "GB": "en", "GR": "el", "HU": "hu",
    "IE": "en", "IN": "en", "IT": "it", "JP": "ja", "KR": "ko", "LU": "fr", "MX": "es", "NL": "nl",
    "NO": "no", "NZ": "en", "PL": "pl", "PT": "pt", "SE": "sv", "TR": "tr", "UA": "uk", "US": "en",
    "ZA": "en",
}
COUNTRIES: tuple[str, ...] = tuple(sorted(COUNTRY_LANGUAGES))


def country_language(country: str) -> str:
    return COUNTRY_LANGUAGES.get((country or "").upper(), "en")
