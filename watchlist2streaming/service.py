"""Look up a whole watchlist, in parallel and through the cache."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from typing import Callable

from .backends.base import Backend
from .cache import AvailabilityCache
from .models import Availability, WatchlistEntry

ProgressCallback = Callable[[int, int, WatchlistEntry], None]


def cache_id(backend: Backend) -> str:
    """The cache namespace of a backend: its id, with a version when its results gained new details."""
    return getattr(backend, "cache_id", backend.id)


def cache_key(backend: Backend, entry: WatchlistEntry) -> str:
    country = getattr(backend, "country", "")
    language = getattr(backend, "language", "")
    return f"{cache_id(backend)}:{country}:{language}:{entry.key}"


def _other_languages(
    backend: Backend, cache: AvailabilityCache, wanted: set[str]
) -> dict[str, tuple[Availability, float]]:
    """Fresh cached results for these entry keys in another language, newest first."""
    prefix = f"{cache_id(backend)}:{getattr(backend, 'country', '')}:"
    own = getattr(backend, "language", "")
    found: dict[str, tuple[Availability, float]] = {}
    for key, value, stamp in cache.fresh_items(prefix):
        language, _, entry_key = key[len(prefix):].partition(":")
        if language == own or entry_key not in wanted or value.error:
            continue
        if entry_key not in found or stamp > found[entry_key][1]:
            found[entry_key] = (value, stamp)
    return found


def _localized(backend: Backend, base: Availability) -> Availability:
    """`base` (another language) with its title and poster in the backend's language.

    Availability does not depend on the language, so the offers are kept.
    """
    if not base.found:
        return base
    local = backend.localize(base.ref)
    # everything else (offers, runtime, ...) doesn't depend on the language
    return replace(base, title=local.get("title") or base.title, poster=local.get("poster") or base.poster)


def lookup_all(
    entries: list[WatchlistEntry],
    backend: Backend,
    cache: AvailabilityCache | None = None,
    *,
    refresh: bool = False,
    max_workers: int = 6,
    progress: ProgressCallback | None = None,
) -> dict[str, Availability]:
    """Return availability per entry key. Failed lookups are reported, not cached.

    A film already looked up in another language (and still fresh) only gets its title
    fetched again, when the backend can do that (`localize`).
    """
    results: dict[str, Availability] = {}
    todo: list[WatchlistEntry] = []
    for entry in entries:
        cached = None if (refresh or cache is None) else cache.get(cache_key(backend, entry))
        if cached is not None:
            results[entry.key] = cached
        else:
            todo.append(entry)

    done = len(results)
    total = len(entries)
    if progress and todo:
        progress(done, total, todo[0])

    others: dict[str, tuple[Availability, float]] = {}
    if todo and cache is not None and not refresh and hasattr(backend, "localize"):
        others = _other_languages(backend, cache, {e.key for e in todo})

    def work(entry: WatchlistEntry) -> tuple[Availability, float | None]:
        base = others.get(entry.key)
        if base is not None and (base[0].ref or not base[0].found):
            try:
                return _localized(backend, base[0]), base[1]  # keeps the time of the real check
            except Exception:  # fall back to a full lookup
                pass
        try:
            return backend.lookup(entry.name, entry.year), None
        except Exception as exc:  # network, API changes, ...
            return Availability.failed(f"{type(exc).__name__}: {exc}"), None

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(work, entry): entry for entry in todo}
        for future in as_completed(futures):
            entry = futures[future]
            result, stamp = future.result()
            results[entry.key] = result
            if cache is not None and result.error is None:
                cache.set(cache_key(backend, entry), result, stamp)
            done += 1
            if progress:
                progress(done, total, entry)

    if cache is not None and todo:
        cache.save()
    return results
