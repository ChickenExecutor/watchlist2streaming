"""Streamlit GUI: where can I watch the films on my Letterboxd watchlist in Germany?

Run with:  streamlit run app.py
"""

from __future__ import annotations

import hashlib
import html
import math
import os
from datetime import datetime, timedelta
from pathlib import Path

import streamlit as st

from watchlist2streaming import backends, letterboxd
from watchlist2streaming.cache import AvailabilityCache
from watchlist2streaming.filters import (
    SHOW_ALL,
    SHOW_MATCHING,
    SHOW_NONE,
    Filters,
    Row,
    all_providers,
    apply_filters,
    included_in_subscription,
    provider_coverage,
)
from watchlist2streaming.models import OFFER_LABELS, OFFER_TYPES, Offer
from watchlist2streaming.service import lookup_all
from watchlist2streaming.settings import Settings
from watchlist2streaming.watchlist import WatchlistError, parse_watchlist

COUNTRY = "DE"
DATA_DIR = Path(os.environ.get("W2S_DATA_DIR", Path(__file__).parent / "data"))
WATCHLIST_PATH = DATA_DIR / "watchlist.csv"
SETTINGS_PATH = DATA_DIR / "settings.json"
CACHE_PATH = DATA_DIR / "cache.json"
AUTO_SYNC_AFTER = timedelta(hours=12)
PAGE_SIZE = 24
COLUMNS = 4

st.set_page_config(page_title="Watchlist → Streaming (DE)", page_icon="🎬", layout="wide")

st.markdown(
    """
    <style>
    .w2s-offers { display:flex; flex-wrap:wrap; gap:6px; margin:2px 0 6px; }
    .w2s-chip { display:inline-flex; align-items:center; gap:5px; padding:2px 8px 2px 2px;
                border-radius:14px; border:1px solid rgba(128,128,128,.35);
                font-size:.78rem; text-decoration:none !important; color:inherit !important; }
    .w2s-chip img { width:24px; height:24px; border-radius:6px; }
    .w2s-chip.w2s-mine { border-color:#2e9e5b; background:rgba(46,158,91,.12); }
    .w2s-type { font-size:.72rem; text-transform:uppercase; letter-spacing:.04em; opacity:.7; margin-top:4px; }
    </style>
    """,
    unsafe_allow_html=True,
)


# --------------------------------------------------------------------- helpers
def secret(name: str) -> str:
    if os.environ.get(name):
        return os.environ[name]
    try:
        return str(st.secrets.get(name, ""))
    except Exception:  # no secrets.toml
        return ""


def load_settings() -> Settings:
    if "settings" not in st.session_state:
        st.session_state.settings = Settings.load(SETTINGS_PATH)
    return st.session_state.settings


def save_settings() -> None:
    st.session_state.settings.save(SETTINGS_PATH)


def chip(offer: Offer, mine: bool) -> str:
    logo = f'<img src="{html.escape(offer.logo)}" alt="">' if offer.logo else ""
    text = html.escape(offer.provider)
    if offer.price is not None:
        text += f" · {html.escape(offer.price_label())}"
    cls = "w2s-chip w2s-mine" if mine else "w2s-chip"
    title = html.escape(f"{OFFER_LABELS[offer.type]} on {offer.provider}" + (f" ({offer.quality})" if offer.quality else ""))
    inner = f"{logo}<span>{text}</span>"
    if offer.url:
        return f'<a class="{cls}" href="{html.escape(offer.url)}" target="_blank" title="{title}">{inner}</a>'
    return f'<span class="{cls}" title="{title}">{inner}</span>'


def offers_html(offers: list[Offer], subscriptions: set[str]) -> str:
    parts = []
    for offer_type in OFFER_TYPES:
        group = [o for o in offers if o.type == offer_type]
        if not group:
            continue
        chips = "".join(chip(o, offer_type == "flatrate" and o.provider in subscriptions) for o in group)
        parts.append(
            f'<div class="w2s-type">{OFFER_LABELS[offer_type]}</div><div class="w2s-offers">{chips}</div>'
        )
    return "".join(parts)


def offer_summary(offers: list[Offer], offer_type: str) -> str:
    return ", ".join(
        o.provider + (f" ({o.price_label()})" if o.price is not None else "")
        for o in offers
        if o.type == offer_type
    )


# --------------------------------------------------------------------- sidebar: data
settings = load_settings()

with st.sidebar:
    st.header("🎬 Watchlist")
    with st.form("letterboxd_sync", border=False):
        username = st.text_input(
            "Letterboxd username",
            value=settings.letterboxd_user,
            placeholder="e.g. keanude",
            help="Your watchlist must be public. It is read from letterboxd.com/<username>/watchlist/.",
        )
        sync_clicked = st.form_submit_button("⬇️ Sync from Letterboxd")

    last_sync = None
    if settings.last_sync:
        try:
            last_sync = datetime.fromisoformat(settings.last_sync)
        except ValueError:
            pass
    auto_sync = (
        bool(settings.letterboxd_user)
        and username.strip() == settings.letterboxd_user
        and not st.session_state.get("auto_sync_tried")
        and (last_sync is None or datetime.now() - last_sync > AUTO_SYNC_AFTER)
    )
    if sync_clicked or auto_sync:
        st.session_state.auto_sync_tried = True
        if not username.strip():
            st.error("Enter your Letterboxd username first.")
        else:
            with st.spinner("Reading your Letterboxd watchlist…"):
                try:
                    synced = letterboxd.sync_watchlist(username.strip(), WATCHLIST_PATH)
                except letterboxd.LetterboxdError as exc:
                    message = f"Sync failed: {exc}"
                    if WATCHLIST_PATH.exists():
                        message += " Showing your last saved watchlist."
                    st.error(message) if sync_clicked else st.warning(message)
                else:
                    settings.letterboxd_user = username.strip().lstrip("@")
                    settings.last_sync = datetime.now().isoformat(timespec="minutes")
                    last_sync = datetime.fromisoformat(settings.last_sync)
                    save_settings()
                    st.success(f"Synced {len(synced)} films.")
    if last_sync and settings.letterboxd_user:
        st.caption(f"Last synced {last_sync:%d.%m.%Y %H:%M} from @{settings.letterboxd_user}")

    with st.expander("…or upload watchlist.csv", expanded=not WATCHLIST_PATH.exists()):
        upload = st.file_uploader(
            "Letterboxd watchlist.csv",
            type="csv",
            help="Letterboxd → Settings → Data → Export your data, then use watchlist.csv from the zip. "
            "Works for private watchlists too.",
        )
    if upload is not None:
        raw = upload.getvalue()
        if st.session_state.get("uploaded_hash") != hashlib.sha1(raw).hexdigest():
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            WATCHLIST_PATH.write_bytes(raw)
            st.session_state.uploaded_hash = hashlib.sha1(raw).hexdigest()

    st.header("Data source")
    backend_ids = list(backends.BACKEND_LABELS)
    backend_id = st.radio(
        "Availability from",
        backend_ids,
        index=backend_ids.index(settings.backend) if settings.backend in backend_ids else 0,
        format_func=backends.BACKEND_LABELS.get,
    )
    if backend_id != settings.backend:
        settings.backend = backend_id
        save_settings()

    tmdb_key = ""
    if backend_id == "tmdb":
        tmdb_key = secret("TMDB_API_KEY")
        if not tmdb_key:
            tmdb_key = st.text_input(
                "TMDB API key or read access token",
                type="password",
                help="Free at themoviedb.org/settings/api. Set TMDB_API_KEY to skip this field.",
            )
    refresh = st.button("🔄 Refresh availability", help="Ignore the cache and look every film up again.")

# --------------------------------------------------------------------- load watchlist
st.title("Where can I watch my watchlist? 🇩🇪")

if not WATCHLIST_PATH.exists():
    st.info(
        "Enter your **Letterboxd username** and click *Sync*, or upload your "
        "**watchlist.csv**, in the sidebar to get started."
    )
    st.stop()

try:
    entries = parse_watchlist(WATCHLIST_PATH)
except WatchlistError as exc:
    st.error(str(exc))
    st.stop()

if backend_id == "tmdb" and not tmdb_key:
    st.warning("Enter a TMDB API key in the sidebar, or switch to the JustWatch source.")
    st.stop()

# --------------------------------------------------------------------- lookups
watchlist_hash = hashlib.sha1(WATCHLIST_PATH.read_bytes()).hexdigest()
run_id = (backend_id, watchlist_hash)
if refresh or st.session_state.get("run_id") != run_id:
    backend = backends.make_backend(backend_id, tmdb_key=tmdb_key, country=COUNTRY)
    cache = AvailabilityCache(CACHE_PATH)
    bar = st.progress(0.0, text="Looking up films…")

    def progress(done: int, total: int, entry) -> None:
        bar.progress(done / max(total, 1), text=f"Looking up films… {done}/{total} ({entry.name})")

    st.session_state.results = lookup_all(entries, backend, cache, refresh=refresh, progress=progress)
    st.session_state.run_id = run_id
    bar.empty()

results = st.session_state.results
rows = [Row(e, results[e.key]) for e in entries if e.key in results]
providers = all_providers(rows)
subscriptions = set(settings.subscriptions)

# --------------------------------------------------------------------- sidebar: filters
with st.sidebar:
    st.header("My subscriptions")
    chosen = st.multiselect(
        "Services I pay for",
        options=sorted(set(providers) | subscriptions, key=str.casefold),
        default=sorted(subscriptions, key=str.casefold),
        help="Saved on this computer. Films included in them are marked green.",
    )
    if set(chosen) != subscriptions:
        settings.subscriptions = sorted(chosen, key=str.casefold)
        save_settings()
        subscriptions = set(chosen)

    st.header("Filters")
    query = st.text_input("🔎 Search film", placeholder="Title or year", key="search")
    offer_types = st.multiselect(
        "Offer type",
        OFFER_TYPES,
        default=list(OFFER_TYPES),
        format_func=OFFER_LABELS.get,
    )
    provider_filter = st.multiselect("Services", providers, placeholder="Any service")
    subscriptions_only = st.toggle(
        "Only my subscriptions",
        help="Keep only offers from services in 'My subscriptions'.",
        disabled=not subscriptions,
    )
    show = st.radio(
        "Show",
        [SHOW_MATCHING, SHOW_ALL, SHOW_NONE],
        format_func={
            SHOW_MATCHING: "Films with matching offers",
            SHOW_ALL: "All films",
            SHOW_NONE: "Films with no matching offer",
        }.get,
    )
    sort = st.selectbox(
        "Sort by",
        ["Recently added", "Oldest added", "Title", "Release year"],
    )

filters = Filters(
    query=query,
    offer_types=set(offer_types),
    providers=set(provider_filter),
    subscriptions=subscriptions,
    subscriptions_only=subscriptions_only and bool(subscriptions),
    show=show,
)
filtered = apply_filters(rows, filters)

sort_keys = {
    "Recently added": (lambda r: (r[0].entry.added.toordinal() if r[0].entry.added else 0), True),
    "Oldest added": (lambda r: (r[0].entry.added.toordinal() if r[0].entry.added else 0), False),
    "Title": (lambda r: r[0].entry.name.casefold(), False),
    "Release year": (lambda r: r[0].entry.year or 0, True),
}
key_fn, reverse = sort_keys[sort]
filtered.sort(key=key_fn, reverse=reverse)

# --------------------------------------------------------------------- summary
streaming_free = sum(1 for r in rows if included_in_subscription(r, subscriptions))
any_offer = sum(1 for r in rows if r.availability.offers)
errors = [r for r in rows if r.availability.error]

m1, m2, m3, m4 = st.columns(4)
m1.metric("Films on watchlist", len(entries))
m2.metric("Available somewhere", any_offer)
m3.metric("In my subscriptions", streaming_free if subscriptions else "–")
m4.metric("Shown", len(filtered))

if errors:
    with st.expander(f"⚠️ {len(errors)} lookup(s) failed — click Refresh to retry"):
        for r in errors:
            st.write(f"**{r.entry.name}** ({r.entry.year}): {r.availability.error}")

tab_cards, tab_table, tab_services = st.tabs(["🎞️ Films", "📋 Table", "📺 Services"])

# --------------------------------------------------------------------- cards
with tab_cards:
    if not filtered:
        st.info("No films match these filters.")
    else:
        pages = math.ceil(len(filtered) / PAGE_SIZE)
        page = 1
        if pages > 1:
            page = st.columns([1, 4])[0].number_input(f"Page (of {pages})", 1, pages, 1)
        chunk = filtered[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]
        for start in range(0, len(chunk), COLUMNS):
            cols = st.columns(COLUMNS)
            for col, (row, offers) in zip(cols, chunk[start : start + COLUMNS]):
                a = row.availability
                with col.container(border=True):
                    if a.poster:
                        st.image(a.poster, width="stretch")
                    st.markdown(f"**{html.escape(row.entry.name)}** ({row.entry.year or '?'})")
                    mine = included_in_subscription(row, subscriptions)
                    if mine:
                        st.caption(f"✅ Included in {', '.join(mine)}")
                    if a.error:
                        st.caption("⚠️ Lookup failed")
                    elif not a.found:
                        st.caption("❔ Not found in the database")
                    elif not a.offers:
                        st.caption("Not available in Germany right now")
                    if offers:
                        st.markdown(offers_html(offers, subscriptions), unsafe_allow_html=True)
                    hidden = len(a.offers) - len(offers)
                    if hidden > 0:
                        st.caption(f"+{hidden} offer(s) hidden by filters")
                    links = []
                    if row.entry.uri:
                        links.append(f"[Letterboxd]({row.entry.uri})")
                    if a.link:
                        links.append(f"[{'JustWatch' if 'justwatch' in a.link else 'TMDB'}]({a.link})")
                    if links:
                        st.caption(" · ".join(links))

# --------------------------------------------------------------------- table
with tab_table:
    table = [
        {
            "Title": row.entry.name,
            "Year": row.entry.year,
            "Added": row.entry.added,
            **{OFFER_LABELS[t]: offer_summary(offers, t) for t in OFFER_TYPES},
            "Letterboxd": row.entry.uri or None,
            "Details": row.availability.link,
        }
        for row, offers in filtered
    ]
    st.dataframe(
        table,
        width="stretch",
        hide_index=True,
        column_config={
            "Year": st.column_config.NumberColumn(format="%d"),
            "Letterboxd": st.column_config.LinkColumn(display_text="open"),
            "Details": st.column_config.LinkColumn(display_text="open"),
        },
    )

# --------------------------------------------------------------------- services overview
with tab_services:
    st.caption(
        "How many films of your whole watchlist each service has right now — "
        "useful for deciding which subscription to get."
    )
    kind = st.radio(
        "Offer type",
        list(OFFER_TYPES),
        format_func=OFFER_LABELS.get,
        horizontal=True,
        key="coverage_type",
    )
    coverage = provider_coverage(rows, kind)
    if not coverage:
        st.info("No offers of this type.")
    else:
        st.dataframe(
            [
                {"Service": name, "Films": count, "Mine": "✅" if name in subscriptions else ""}
                for name, count in coverage
            ],
            width="stretch",
            hide_index=True,
            column_config={
                "Films": st.column_config.ProgressColumn(
                    min_value=0, max_value=len(entries), format="%d"
                ),
            },
        )

st.caption(
    "Streaming data by JustWatch (directly, or via TMDB). Availability changes often; "
    "results are cached for 24 hours."
)
