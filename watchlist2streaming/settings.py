"""Persist the user's choices (subscriptions, backend) between runs."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass
class Settings:
    subscriptions: list[str] = field(default_factory=list)
    subscriptions_asked: bool = False  # the "which subscriptions do you have?" dialog was answered or skipped
    backend: str = "tmdb"  # needs a TMDB key; JustWatch works without one
    letterboxd_user: str = ""
    last_sync: str = ""  # ISO timestamp of the last successful Letterboxd sync
    letterboxd_tos_ack: bool = False  # user acknowledged the Terms of Use warning for syncing
    language: str = "en"
    country: str = "DE"  # where streaming offers are looked up
    page_size: int = 24  # films per page in the card view; 0 = all
    simplify_services: bool = False  # group channels/ad tiers, see grouping.py
    show_ratings: bool = True  # Letterboxd ratings (only fetched after letterboxd_tos_ack)

    @classmethod
    def load(cls, path: str | Path) -> "Settings":
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return cls()
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**known)

    def save(self, path: str | Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=2, ensure_ascii=False), encoding="utf-8")
