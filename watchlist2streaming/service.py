"""Look up a whole watchlist, in parallel and through the cache."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable

from .backends.base import Backend
from .cache import AvailabilityCache
from .models import Availability, WatchlistEntry

ProgressCallback = Callable[[int, int, WatchlistEntry], None]


def cache_key(backend: Backend, entry: WatchlistEntry) -> str:
    country = getattr(backend, "country", "")
    language = getattr(backend, "language", "")
    return f"{backend.id}:{country}:{language}:{entry.key}"


def lookup_all(
    entries: list[WatchlistEntry],
    backend: Backend,
    cache: AvailabilityCache | None = None,
    *,
    refresh: bool = False,
    max_workers: int = 6,
    progress: ProgressCallback | None = None,
) -> dict[str, Availability]:
    """Return availability per entry key. Failed lookups are reported, not cached."""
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

    def work(entry: WatchlistEntry) -> Availability:
        try:
            return backend.lookup(entry.name, entry.year)
        except Exception as exc:  # network, API changes, ...
            return Availability.failed(f"{type(exc).__name__}: {exc}")

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(work, entry): entry for entry in todo}
        for future in as_completed(futures):
            entry = futures[future]
            result = future.result()
            results[entry.key] = result
            if cache is not None and result.error is None:
                cache.set(cache_key(backend, entry), result)
            done += 1
            if progress:
                progress(done, total, entry)

    if cache is not None and todo:
        cache.save()
    return results
