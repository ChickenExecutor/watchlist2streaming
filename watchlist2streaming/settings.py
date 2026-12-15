"""Persist the user's choices (subscriptions, backend) between runs."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .models import canonical_provider


@dataclass
class Settings:
    subscriptions: list[str] = field(default_factory=list)
    subscriptions_asked: bool = False  # the "which subscriptions do you have?" dialog was answered or skipped
    backend: str = "justwatch"  # TMDB needs a key (and is cross-checked against JustWatch)
    letterboxd_user: str = ""
    last_sync: str = ""  # ISO timestamp of the last successful Letterboxd sync
    letterboxd_tos_ack: bool = False  # user acknowledged the Terms of Use warning for syncing
    language: str = "en"
    country: str = "DE"  # where streaming offers are looked up
    page_size: int = 24  # films per page in the card view; 0 = all
    simplify_services: bool = False  # group channels/ad tiers, see grouping.py
    show_youtube: bool = True  # include films that are free on YouTube (display only)
    shown_languages: list[str] = field(default_factory=list)  # audio/subtitle languages to show; none = all
    show_ratings: bool = True  # Letterboxd ratings (only fetched after letterboxd_tos_ack)

    @classmethod
    def load(cls, path: str | Path) -> "Settings":
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return cls()
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        settings = cls(**known)
        # older files may spell a service the old way ("Max"): one spelling is stored
        settings.subscriptions = list(dict.fromkeys(canonical_provider(str(s)) for s in settings.subscriptions))
        return settings

    def save(self, path: str | Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=2, ensure_ascii=False), encoding="utf-8")
