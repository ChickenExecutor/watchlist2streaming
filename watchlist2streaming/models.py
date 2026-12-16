"""Data models shared by the watchlist loader, backends and the GUI."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from datetime import date

# Offer types, in the order they are shown in the GUI.
OFFER_TYPES: tuple[str, ...] = ("flatrate", "free", "ads", "rent", "buy")

OFFER_LABELS: dict[str, str] = {
    "flatrate": "Subscription",
    "free": "Free",
    "ads": "Free with ads",
    "rent": "Rent",
    "buy": "Buy",
}


@dataclass(frozen=True)
class WatchlistEntry:
    """One row of a Letterboxd watchlist export."""

    added: date | None
    name: str
    year: int | None
    uri: str

    @property
    def key(self) -> str:
        return f"{self.name.strip().lower()}|{self.year or ''}"


@dataclass
class Offer:
    """A way to watch a film on one service: by subscription, free, rent or buy."""

    provider: str
    type: str  # one of OFFER_TYPES
    price: float | None = None
    currency: str | None = None
    url: str | None = None
    logo: str | None = None
    quality: str | None = None
    audio: list[str] | None = None  # audio languages (ISO codes), if the data source knows
    subtitles: list[str] | None = None
    check: str | None = None  # "tmdb_only" / "jw_only": the two data sources disagree

    def price_label(self) -> str:
        if self.price is None:
            return ""
        symbol = "€" if (self.currency or "EUR") == "EUR" else (self.currency or "")
        return f"{self.price:.2f} {symbol}".replace(".", ",")


_OFFER_FIELDS = ("provider", "type", "price", "currency", "url", "logo", "quality", "audio", "subtitles", "check")
_AVAILABILITY_FIELDS = ("title", "year", "poster", "link", "error", "ref", "runtime", "kind")


@dataclass
class Availability:
    """What a backend found for one watchlist entry."""

    found: bool
    title: str | None = None
    year: int | None = None
    poster: str | None = None
    link: str | None = None
    offers: list[Offer] = field(default_factory=list)
    error: str | None = None
    ref: str | None = None  # the data source's own id for the film, to fetch other languages
    runtime: int | None = None  # minutes, if the data source knows
    kind: str | None = None  # "movie" / "show" (only set by title searches)

    def to_dict(self) -> dict:
        return asdict(self)

    def to_compact_dict(self) -> dict:
        """Like `to_dict` without empty values: much smaller when thousands of films are stored and sent."""
        data: dict = {"found": self.found}
        for name in _AVAILABILITY_FIELDS:
            value = getattr(self, name)
            if value not in (None, ""):
                data[name] = value
        data["offers"] = [
            {name: value for name in _OFFER_FIELDS if (value := getattr(o, name)) not in (None, [], "")}
            for o in self.offers
        ]
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "Availability":
        known = cls.__dataclass_fields__
        data = {k: v for k, v in data.items() if k in known}
        data["offers"] = [_membership(Offer(**o)) for o in data.get("offers", [])]
        return cls(**data)

    @classmethod
    def not_found(cls) -> "Availability":
        return cls(found=False)

    @classmethod
    def failed(cls, message: str) -> "Availability":
        return cls(found=False, error=message)


# One service, several spellings (across data sources and rebrandings). Only renames: unlike
# grouping.group_provider this never merges channels or ad tiers.
_RENAMES = {
    "max": "HBO Max",
    "disney+": "Disney Plus",
    "prime video": "Amazon Prime Video",
    "amazon prime": "Amazon Prime Video",
}


def canonical_provider(name: str) -> str:
    """The one spelling of a service's name that is stored and compared ("Max" -> "HBO Max")."""
    name = name.strip()
    return _RENAMES.get(name.casefold(), name)


# "Free" services that need a library card: for most people that is a membership, not free
LIBRARY_SERVICES = ("filmfriend", "onleihe", "kanopy", "hoopla")


def _membership(offer: Offer) -> Offer:
    """Library services count as subscriptions (turn them on in Settings if you have a card)."""
    if offer.type in ("free", "ads") and any(n in (offer.provider or "").lower() for n in LIBRARY_SERVICES):
        return replace(offer, type="flatrate")
    return offer


def dedupe_offers(offers: list[Offer]) -> list[Offer]:
    """Keep one offer per (provider, type): the cheapest one if prices are known."""
    best: dict[tuple[str, str], Offer] = {}
    for offer in offers:
        offer = _membership(offer)
        if canonical_provider(offer.provider) != offer.provider:
            offer = replace(offer, provider=canonical_provider(offer.provider))
        key = (offer.provider, offer.type)
        current = best.get(key)
        if current is None:
            best[key] = offer
        elif offer.price is not None and (current.price is None or offer.price < current.price):
            best[key] = offer
    order = {t: i for i, t in enumerate(OFFER_TYPES)}
    return sorted(best.values(), key=lambda o: (order.get(o.type, 99), o.price or 0, o.provider))
