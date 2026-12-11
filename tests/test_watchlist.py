from datetime import date

import pytest

from watchlist2streaming.watchlist import WatchlistError, parse_watchlist


def test_parses_letterboxd_export(sample_csv):
    entries = parse_watchlist(sample_csv)
    assert len(entries) == 7
    first = entries[0]
    assert first.name == "American Psycho"
    assert first.year == 2000
    assert first.added == date(2023, 1, 5)
    assert first.uri == "https://boxd.it/28Vs"


def test_quoted_titles_with_commas():
    csv = (
        b"Date,Name,Year,Letterboxd URI\n"
        b'2026-11-21,"Synecdoche, New York",2008,https://boxd.it/23zw\n'
    )
    [entry] = parse_watchlist(csv)
    assert entry.name == "Synecdoche, New York"


def test_handles_bom_missing_year_and_duplicates():
    csv = (
        "﻿Date,Name,Year,Letterboxd URI\n"
        "2026-11-21,Clayface,,https://boxd.it/RTVm\n"
        "2026-11-21,Clayface,,https://boxd.it/RTVm\n"
    ).encode()
    [entry] = parse_watchlist(csv)
    assert entry.year is None


def test_rejects_other_csv():
    with pytest.raises(WatchlistError):
        parse_watchlist(b"foo,bar\n1,2\n")
