"""Optional grouping of streaming services by where you pay for them.

With grouping on, the many add-on channels collapse into one entry per store
("Paramount+ Amazon Channel" → "Amazon Channels") and ad-supported or basic
tiers count as the main service ("Netflix basic with Ads" → "Netflix").
"""

from __future__ import annotations

import re
from dataclasses import replace

from .models import Availability, Offer, dedupe_offers

AMAZON_CHANNELS = "Amazon Channels"
APPLE_TV_CHANNELS = "Apple TV Channels"

_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(amazon|prime video) channels?$", re.I), AMAZON_CHANNELS),
    (re.compile(r"\bapple tv(\+| plus)? channels?$", re.I), APPLE_TV_CHANNELS),
]
_AD_TIER = re.compile(r"\s+(?:(?:basic|standard|premium)\s+)?with\s+ads$", re.I)
# one service, several spellings (across data sources and rebrandings): the first dialog stores the right-hand names
_RENAMES = {
    "max": "HBO Max",
    "disney+": "Disney Plus",
    "prime video": "Amazon Prime Video",
    "amazon prime": "Amazon Prime Video",
}


def group_provider(name: str) -> str:
    """The grouped name of a service; unchanged if no rule applies."""
    name = name.strip()
    for pattern, group in _RULES:
        if pattern.search(name):
            return group
    base = _AD_TIER.sub("", name) or name
    return _RENAMES.get(base.casefold(), base)


def group_offers(offers: list[Offer]) -> list[Offer]:
    """Rename offers to their group and keep one (the cheapest) per group and offer type."""
    grouped = [replace(o, provider=group_provider(o.provider)) for o in offers]
    return dedupe_offers(grouped)


def group_availability(availability: Availability) -> Availability:
    return replace(availability, offers=group_offers(availability.offers))


def group_names(names: set[str] | list[str]) -> set[str]:
    return {group_provider(n) for n in names}


def subscribed(provider: str, subscriptions: set[str]) -> bool:
    """True if `provider` is covered by the subscriptions.

    A subscription may name a single service or a group, so subscribing to
    "Amazon Channels" while grouping was on still matches the individual
    channels after grouping is turned off again.
    """
    return provider in subscriptions or group_provider(provider) in subscriptions
