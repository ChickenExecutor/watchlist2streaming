import json
import string

from watchlist2streaming.backends import TMDB_LANGUAGES
from watchlist2streaming.i18n import LANGUAGES, LOCALES_DIR, STRINGS, is_rtl, translator


def placeholders(text):
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


def test_languages_have_the_same_texts_and_placeholders():
    english = STRINGS["en"]
    assert set(STRINGS) == set(LANGUAGES)
    for language, table in STRINGS.items():
        assert table.keys() == english.keys(), language
        for key, text in table.items():
            assert placeholders(text) == placeholders(english[key]), (language, key)
            assert text.strip(), (language, key)


def test_locale_files_are_complete_and_consistent():
    # Each file must cover every English key (it may carry extra ones for the other branch),
    # and texts present in more than one file must use the same placeholders.
    files = sorted(LOCALES_DIR.glob("*.json"))
    assert {path.stem for path in files} == set(LANGUAGES) - {"en", "de"}
    reference = None
    for path in files:
        table = json.loads(path.read_text(encoding="utf-8"))
        assert set(STRINGS["en"]) <= set(table), path.name
        if reference is None:
            reference = table
        assert table.keys() == reference.keys(), path.name
        for key, text in table.items():
            assert placeholders(text) == placeholders(reference[key]), (path.name, key)


def test_every_language_has_a_tmdb_locale_and_a_date_format():
    for language in LANGUAGES:
        assert language in TMDB_LANGUAGES
        assert "%Y" in translator(language)("date_format")


def test_translator_formats_and_falls_back():
    assert translator("de")("sync_ok", count=3) == "3 Filme synchronisiert."
    assert translator("fr")("sync_ok", count=3) == "3 films synchronisés."
    assert translator("xx")("offer_rent") == "Rent"


def test_right_to_left_languages():
    assert is_rtl("ar") and is_rtl("fa")
    assert not is_rtl("en") and not is_rtl("de")
