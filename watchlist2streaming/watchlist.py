"""Read a Letterboxd watchlist export (watchlist.csv)."""

from __future__ import annotations

import csv
import io
from datetime import date
from pathlib import Path
from typing import IO

from .models import WatchlistEntry

REQUIRED_COLUMNS = {"Name", "Year"}


class WatchlistError(ValueError):
    pass


def _parse_date(value: str) -> date | None:
    try:
        return date.fromisoformat(value.strip())
    except (ValueError, AttributeError):
        return None


def _parse_year(value: str) -> int | None:
    try:
        return int(str(value).strip())
    except ValueError:
        return None


def parse_watchlist(source: str | Path | bytes | IO[str]) -> list[WatchlistEntry]:
    """Parse a Letterboxd watchlist CSV from a path, raw bytes or a text stream."""
    if isinstance(source, bytes):
        stream: IO[str] = io.StringIO(source.decode("utf-8-sig"))
    elif isinstance(source, (str, Path)):
        stream = io.StringIO(Path(source).read_text(encoding="utf-8-sig"))
    else:
        stream = source

    reader = csv.DictReader(stream)
    missing = REQUIRED_COLUMNS - set(reader.fieldnames or [])
    if missing:
        raise WatchlistError(
            f"Not a Letterboxd watchlist export: missing column(s) {', '.join(sorted(missing))}"
        )

    entries: list[WatchlistEntry] = []
    seen: set[str] = set()
    for row in reader:
        name = (row.get("Name") or "").strip()
        if not name:
            continue
        entry = WatchlistEntry(
            added=_parse_date(row.get("Date", "")),
            name=name,
            year=_parse_year(row.get("Year", "")),
            uri=(row.get("Letterboxd URI") or "").strip(),
        )
        if entry.key in seen:
            continue
        seen.add(entry.key)
        entries.append(entry)
    return entries
