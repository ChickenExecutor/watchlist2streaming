import string

from watchlist2streaming.i18n import STRINGS, translator


def placeholders(text):
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


def test_languages_have_the_same_texts_and_placeholders():
    english = STRINGS["en"]
    for language, table in STRINGS.items():
        assert table.keys() == english.keys(), language
        for key, text in table.items():
            assert placeholders(text) == placeholders(english[key]), (language, key)


def test_translator_formats_and_falls_back():
    assert translator("de")("sync_ok", count=3) == "3 Filme synchronisiert."
    assert translator("xx")("offer_rent") == "Rent"
