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
from watchlist2streaming import ratings as lb_ratings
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
    matching_offers,
    provider_coverage,
)
from watchlist2streaming.grouping import group_availability, group_names, group_provider
from watchlist2streaming.i18n import LANGUAGES, is_rtl, translator
from watchlist2streaming.models import OFFER_TYPES, Offer
from watchlist2streaming.service import lookup_all
from watchlist2streaming.settings import Settings
from watchlist2streaming.swipe import SwipeDeck
from watchlist2streaming.watchlist import WatchlistError, parse_watchlist

COUNTRY = "DE"
DATA_DIR = Path(os.environ.get("W2S_DATA_DIR", Path(__file__).parent / "data"))
WATCHLIST_PATH = DATA_DIR / "watchlist.csv"
SETTINGS_PATH = DATA_DIR / "settings.json"
CACHE_PATH = DATA_DIR / "cache.json"
RATINGS_PATH = DATA_DIR / "ratings.json"
AUTO_SYNC_AFTER = timedelta(hours=12)
PAGE_SIZES = (12, 24, 48, 96, 0)  # 0 = all films on one page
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
    .w2s-rating { color:#00b020; font-weight:600; white-space:nowrap; }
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


def offer_label(offer_type: str) -> str:
    return t(f"offer_{offer_type}")


def chip(offer: Offer, mine: bool) -> str:
    logo = f'<img src="{html.escape(offer.logo)}" alt="">' if offer.logo else ""
    text = html.escape(offer.provider)
    if offer.price is not None:
        text += f" · {html.escape(offer.price_label())}"
    cls = "w2s-chip w2s-mine" if mine else "w2s-chip"
    tooltip = t("offer_on", type=offer_label(offer.type), provider=offer.provider)
    if offer.quality:
        tooltip += f" ({offer.quality})"
    inner = f"{logo}<span>{text}</span>"
    if offer.url:
        return (
            f'<a class="{cls}" href="{html.escape(offer.url)}" target="_blank" '
            f'title="{html.escape(tooltip)}">{inner}</a>'
        )
    return f'<span class="{cls}" title="{html.escape(tooltip)}">{inner}</span>'


def offers_html(offers: list[Offer], subscriptions: set[str]) -> str:
    parts = []
    for offer_type in OFFER_TYPES:
        group = [o for o in offers if o.type == offer_type]
        if not group:
            continue
        chips = "".join(chip(o, offer_type == "flatrate" and o.provider in subscriptions) for o in group)
        parts.append(
            f'<div class="w2s-type">{html.escape(offer_label(offer_type))}</div>'
            f'<div class="w2s-offers">{chips}</div>'
        )
    return "".join(parts)


def offer_summary(offers: list[Offer], offer_type: str) -> str:
    return ", ".join(
        o.provider + (f" ({o.price_label()})" if o.price is not None else "")
        for o in offers
        if o.type == offer_type
    )


def rating_html(row: Row) -> str:
    rating = ratings.get(row.entry.key)
    if not rating or rating.value is None:
        return ""
    return f' <span class="w2s-rating" title="{html.escape(t("rating_title"))}">★ {rating.label()}</span>'


def display_title(row: Row) -> str:
    """Letterboxd's (English) title, or the data source's title in the chosen language.

    TMDB answers in the chosen language; JustWatch always answers in German.
    """
    localized = language == "de" or (language != "en" and backend_id == "tmdb")
    if localized and row.availability.found and row.availability.title:
        return row.availability.title
    return row.entry.name


# --------------------------------------------------------------------- language
settings = load_settings()

with st.sidebar:
    language_ids = list(LANGUAGES)
    language = st.selectbox(
        "🌐 Language",
        language_ids,
        index=language_ids.index(settings.language) if settings.language in language_ids else 0,
        format_func=LANGUAGES.get,
        key="language",
    )
    if language != settings.language:
        settings.language = language
        save_settings()

t = translator(language)
if is_rtl(language):
    st.markdown(
        """
        <style>
        [data-testid="stMain"], [data-testid="stSidebarContent"] { direction: rtl; text-align: right; }
        .w2s-chip { direction: ltr; }
        </style>
        """,
        unsafe_allow_html=True,
    )

# --------------------------------------------------------------------- sidebar: watchlist
with st.sidebar:
    st.header(t("watchlist"))
    if not settings.letterboxd_tos_ack:
        st.warning(t("tos_warning"))
        if st.checkbox(t("tos_ack"), key="tos_ack"):
            settings.letterboxd_tos_ack = True
            save_settings()
            st.rerun()  # hide the warning right away
    sync_enabled = settings.letterboxd_tos_ack

    with st.form("letterboxd_sync", border=False):
        username = st.text_input(
            t("lb_username"),
            value=settings.letterboxd_user,
            placeholder=t("lb_username_placeholder"),
            help=t("lb_username_help"),
            disabled=not sync_enabled,
        )
        sync_clicked = st.form_submit_button(t("sync_button"), disabled=not sync_enabled)
    if sync_enabled:
        st.caption(t("tos_reminder"))

    last_sync = None
    if settings.last_sync:
        try:
            last_sync = datetime.fromisoformat(settings.last_sync)
        except ValueError:
            pass
    auto_sync = (
        sync_enabled
        and bool(settings.letterboxd_user)
        and username.strip() == settings.letterboxd_user
        and not st.session_state.get("auto_sync_tried")
        and (last_sync is None or datetime.now() - last_sync > AUTO_SYNC_AFTER)
    )
    if sync_clicked or auto_sync:
        st.session_state.auto_sync_tried = True
        if not username.strip():
            st.error(t("sync_need_username"))
        else:
            with st.spinner(t("sync_running")):
                try:
                    synced = letterboxd.sync_watchlist(username.strip(), WATCHLIST_PATH)
                except letterboxd.LetterboxdError as exc:
                    message = t("sync_failed", error=exc)
                    if WATCHLIST_PATH.exists():
                        message += t("sync_failed_fallback")
                    st.error(message) if sync_clicked else st.warning(message)
                else:
                    settings.letterboxd_user = username.strip().lstrip("@")
                    settings.last_sync = datetime.now().isoformat(timespec="minutes")
                    last_sync = datetime.fromisoformat(settings.last_sync)
                    save_settings()
                    st.success(t("sync_ok", count=len(synced)))
    if last_sync and settings.letterboxd_user:
        st.caption(
            t("last_sync", when=last_sync.strftime(t("date_format")), user=settings.letterboxd_user)
        )

    with st.expander(t("upload_expander"), expanded=not WATCHLIST_PATH.exists()):
        upload = st.file_uploader(t("upload_label"), type="csv", help=t("upload_help"), key="upload")
    if upload is not None:
        raw = upload.getvalue()
        if st.session_state.get("uploaded_hash") != hashlib.sha1(raw).hexdigest():
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            WATCHLIST_PATH.write_bytes(raw)
            st.session_state.uploaded_hash = hashlib.sha1(raw).hexdigest()

    show_ratings = st.toggle(
        t("lb_ratings"),
        value=settings.show_ratings,
        help=t("lb_ratings_help"),
        disabled=not sync_enabled,
        key="show_ratings",
    )
    if sync_enabled and show_ratings != settings.show_ratings:
        settings.show_ratings = show_ratings
        save_settings()
    if not sync_enabled:
        st.caption(t("lb_ratings_need_ack"))

    # ----------------------------------------------------------------- data source
    st.header(t("data_source"))
    backend_ids = list(backends.BACKEND_IDS)
    backend_id = st.radio(
        t("availability_from"),
        backend_ids,
        index=backend_ids.index(settings.backend) if settings.backend in backend_ids else 0,
        format_func=lambda b: t(f"backend_{b}"),
        key="backend",
    )
    if backend_id != settings.backend:
        settings.backend = backend_id
        save_settings()

    tmdb_key = ""
    if backend_id == "tmdb":
        tmdb_key = secret("TMDB_API_KEY")
        if not tmdb_key:
            tmdb_key = st.text_input(
                t("tmdb_key"), type="password", help=t("tmdb_key_help"), key="tmdb_key"
            )
    refresh = st.button(t("refresh"), help=t("refresh_help"))

# --------------------------------------------------------------------- load watchlist
st.title(t("page_title"))

if not WATCHLIST_PATH.exists():
    st.info(t("get_started"))
    st.stop()

try:
    entries = parse_watchlist(WATCHLIST_PATH)
except WatchlistError as exc:
    st.error(str(exc))
    st.stop()

if backend_id == "tmdb" and not tmdb_key:
    st.warning(t("tmdb_key_missing"))
    st.stop()

# --------------------------------------------------------------------- lookups
watchlist_hash = hashlib.sha1(WATCHLIST_PATH.read_bytes()).hexdigest()
backend = backends.make_backend(backend_id, tmdb_key=tmdb_key, country=COUNTRY, language=language)
run_id = (backend_id, getattr(backend, "language", ""), watchlist_hash)
if refresh or st.session_state.get("run_id") != run_id:
    cache = AvailabilityCache(CACHE_PATH)
    bar = st.progress(0.0)

    def progress(done: int, total: int, entry) -> None:
        bar.progress(done / max(total, 1), text=t("looking_up", done=done, total=total, name=entry.name))

    st.session_state.results = lookup_all(entries, backend, cache, refresh=refresh, progress=progress)
    st.session_state.run_id = run_id
    bar.empty()

results = st.session_state.results

ratings: dict[str, lb_ratings.Rating] = {}
if sync_enabled and settings.show_ratings:
    if refresh or st.session_state.get("ratings_run") != watchlist_hash:
        bar = st.progress(0.0)

        def rating_progress(done: int, total: int) -> None:
            bar.progress(done / max(total, 1), text=t("loading_ratings", done=done, total=total))

        st.session_state.ratings, st.session_state.ratings_error = lb_ratings.fetch_ratings(
            entries, lb_ratings.RatingCache(RATINGS_PATH), progress=rating_progress
        )
        st.session_state.ratings_run = watchlist_hash
        bar.empty()
    ratings = st.session_state.ratings

# --------------------------------------------------------------------- sidebar: subscriptions
with st.sidebar:
    st.header(t("my_subscriptions"))
    simplify = st.toggle(
        t("simplify_services"),
        value=settings.simplify_services,
        help=t("simplify_services_help"),
        key="simplify_services",
    )
    if simplify != settings.simplify_services:
        settings.simplify_services = simplify
        save_settings()
        # names change between grouped and single services: start these widgets afresh
        for key in ("subscriptions", "provider_filter"):
            st.session_state.pop(key, None)

rows = [Row(e, results[e.key]) for e in entries if e.key in results]
if simplify:
    rows = [Row(r.entry, group_availability(r.availability)) for r in rows]
providers = all_providers(rows)
stored_subscriptions = set(settings.subscriptions)
# what the user sees and what offers are compared against
subscriptions = (group_names(stored_subscriptions) if simplify else stored_subscriptions)

with st.sidebar:
    chosen = st.multiselect(
        t("services_i_pay_for"),
        options=sorted(set(providers) | subscriptions, key=str.casefold),
        default=sorted(subscriptions, key=str.casefold),
        help=t("services_i_pay_for_help"),
        key="subscriptions",
    )
    if set(chosen) != subscriptions:
        if simplify:
            # keep single services whose group is still chosen, add newly chosen groups
            kept = {s for s in stored_subscriptions if group_provider(s) in chosen}
            added = set(chosen) - group_names(stored_subscriptions)
            new_subscriptions = kept | added
        else:
            new_subscriptions = set(chosen)
        settings.subscriptions = sorted(new_subscriptions, key=str.casefold)
        save_settings()
        subscriptions = set(chosen)

    st.header(t("filters"))
    query = st.text_input(t("search"), placeholder=t("search_placeholder"), key="search")
    offer_types = st.multiselect(
        t("offer_type"),
        OFFER_TYPES,
        default=list(OFFER_TYPES),
        format_func=offer_label,
        key="offer_types",
    )
    provider_filter = st.multiselect(
        t("services"), providers, placeholder=t("any_service"), key="provider_filter"
    )
    subscriptions_only = st.toggle(
        t("only_my_subscriptions"),
        help=t("only_my_subscriptions_help"),
        disabled=not subscriptions,
        key="subscriptions_only",
    )
    show = st.radio(
        t("show"),
        [SHOW_MATCHING, SHOW_ALL, SHOW_NONE],
        format_func=lambda s: t(f"show_{s}"),
        key="show",
    )
    sort = st.selectbox(
        t("sort_by"),
        ["added_desc", "added_asc", "title", "year", "rating"],
        format_func=lambda s: t(f"sort_{s}"),
        key="sort",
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


def _added(item) -> int:
    added = item[0].entry.added
    return added.toordinal() if added else 0


sort_keys = {
    "added_desc": (_added, True),
    "added_asc": (_added, False),
    "title": (lambda r: display_title(r[0]).casefold(), False),
    "year": (lambda r: r[0].entry.year or 0, True),
    "rating": (lambda r: getattr(ratings.get(r[0].entry.key), "value", None) or -1.0, True),
}
key_fn, reverse = sort_keys[sort]
filtered.sort(key=key_fn, reverse=reverse)

# --------------------------------------------------------------------- summary
streaming_free = sum(1 for r in rows if included_in_subscription(r, subscriptions))
any_offer = sum(1 for r in rows if r.availability.offers)
errors = [r for r in rows if r.availability.error]

m1, m2, m3, m4 = st.columns(4)
m1.metric(t("metric_total"), len(entries))
m2.metric(t("metric_available"), any_offer)
m3.metric(t("metric_mine"), streaming_free if subscriptions else "–")
m4.metric(t("metric_shown"), len(filtered))

if sync_enabled and settings.show_ratings and st.session_state.get("ratings_error"):
    st.caption(t("ratings_failed", error=st.session_state.ratings_error))

if errors:
    with st.expander(t("lookup_errors", count=len(errors))):
        for r in errors:
            st.write(f"**{r.entry.name}** ({r.entry.year}): {r.availability.error}")

# A segmented control instead of st.tabs: it keeps the chosen view when a button
# (e.g. in the swipe view) reruns the script, and only the chosen view is built.
view = st.segmented_control(
    t("view"),
    ["films", "swipe", "table", "services"],
    format_func=lambda v: t(f"tab_{v}"),
    default="films",
    key="view",
    label_visibility="collapsed",
) or "films"

# --------------------------------------------------------------------- cards
if view == "films":
    if not filtered:
        st.info(t("no_matches"))
    else:
        size_col, page_col, _ = st.columns([1, 1, 3])
        page_size = size_col.selectbox(
            t("per_page"),
            PAGE_SIZES,
            index=PAGE_SIZES.index(settings.page_size) if settings.page_size in PAGE_SIZES else 1,
            format_func=lambda n: t("all") if n == 0 else str(n),
            key="page_size",
        )
        if page_size != settings.page_size:
            settings.page_size = page_size
            save_settings()

        size = page_size or len(filtered)
        pages = math.ceil(len(filtered) / size)
        page = 1
        if pages > 1:
            if st.session_state.get("page", 1) > pages:  # fewer pages after a filter change
                st.session_state.page = 1
            page = page_col.number_input(
                t("page_of", pages=pages), min_value=1, max_value=pages, key="page"
            )
        chunk = filtered[(page - 1) * size : page * size]
        for start in range(0, len(chunk), COLUMNS):
            cols = st.columns(COLUMNS)
            for col, (row, offers) in zip(cols, chunk[start : start + COLUMNS]):
                a = row.availability
                with col.container(border=True):
                    if a.poster:
                        st.image(a.poster, width="stretch")
                    title = display_title(row)
                    st.markdown(
                        f"**{html.escape(title)}** ({row.entry.year or '?'}){rating_html(row)}",
                        unsafe_allow_html=True,
                    )
                    if title != row.entry.name:
                        st.caption(row.entry.name)
                    mine = included_in_subscription(row, subscriptions)
                    if mine:
                        st.caption(t("included_in", services=", ".join(mine)))
                    if a.error:
                        st.caption(t("lookup_failed"))
                    elif not a.found:
                        st.caption(t("not_found"))
                    elif not a.offers:
                        st.caption(t("not_available"))
                    if offers:
                        st.markdown(offers_html(offers, subscriptions), unsafe_allow_html=True)
                    hidden = len(a.offers) - len(offers)
                    if hidden > 0:
                        st.caption(t("hidden_offers", count=hidden))
                    links = []
                    if row.entry.uri:
                        links.append(f"[Letterboxd]({row.entry.uri})")
                    if a.link:
                        links.append(f"[{'JustWatch' if 'justwatch' in a.link else 'TMDB'}]({a.link})")
                    if links:
                        st.caption(" · ".join(links))

# --------------------------------------------------------------------- swipe
def offers_for(row: Row) -> list[Offer]:
    """Offers that pass the current filters, or all of them if none do."""
    return matching_offers(row, filters) or row.availability.offers


def swipe_answer(yes: bool) -> None:
    st.session_state.swipe_deck.answer(yes)


def swipe_reset() -> None:
    st.session_state.pop("swipe_deck", None)
    st.session_state.pop("swipe_done", None)


if view == "swipe":
    deck: SwipeDeck | None = st.session_state.get("swipe_deck")
    rows_by_key = {r.entry.key: r for r in rows}
    if deck is not None:
        # films that left the watchlist since the deck was dealt count as "no"
        while deck.current is not None and deck.current not in rows_by_key:
            deck.answer(False)

    if deck is None:
        st.caption(t("swipe_intro"))
        if not filtered:
            st.info(t("swipe_empty"))
        elif st.button(t("swipe_start", count=len(filtered)), type="primary", key="swipe_start"):
            st.session_state.swipe_deck = SwipeDeck.new([r.entry.key for r, _ in filtered])
            st.rerun()
    elif deck.finished or st.session_state.get("swipe_done"):
        chosen_rows = [rows_by_key[k] for k in deck.yes if k in rows_by_key]
        if chosen_rows:
            st.subheader(t("swipe_result", count=len(chosen_rows)))
            for row in chosen_rows:
                with st.container(border=True):
                    if row.availability.poster:
                        poster_col, info_col = st.columns([1, 5])
                        poster_col.image(row.availability.poster, width=80)
                    else:
                        info_col = st.container()
                    info_col.markdown(
                        f"**{html.escape(display_title(row))}** ({row.entry.year or '?'}){rating_html(row)}",
                        unsafe_allow_html=True,
                    )
                    info_col.markdown(offers_html(offers_for(row), subscriptions), unsafe_allow_html=True)
            with st.expander(t("swipe_copy")):
                st.code(
                    "\n".join(
                        f"{display_title(r)} ({r.entry.year or '?'})"
                        + (f" – {', '.join(sorted({o.provider for o in offers_for(r)}))}" if offers_for(r) else "")
                        for r in chosen_rows
                    ),
                    language=None,
                )
        else:
            st.info(t("swipe_result_none"))
        st.button(t("swipe_restart"), on_click=swipe_reset, key="swipe_restart")
    else:
        row = rows_by_key[deck.current]
        st.progress(
            deck.position / len(deck.keys),
            text=t("swipe_progress", done=deck.position + 1, total=len(deck.keys)),
        )
        _, middle, _ = st.columns([1, 2, 1])
        with middle:
            with st.container(border=True):
                if row.availability.poster:
                    st.image(row.availability.poster, width="stretch")
                st.markdown(
                    f"### {html.escape(display_title(row))} ({row.entry.year or '?'}){rating_html(row)}",
                    unsafe_allow_html=True,
                )
                mine = included_in_subscription(row, subscriptions)
                if mine:
                    st.caption(t("included_in", services=", ".join(mine)))
                st.markdown(offers_html(offers_for(row), subscriptions), unsafe_allow_html=True)
            no_col, undo_col, yes_col = st.columns(3)
            no_col.button(t("swipe_no"), on_click=swipe_answer, args=(False,), width="stretch", key="swipe_no")
            undo_col.button(
                t("swipe_undo"), on_click=deck.undo, disabled=not deck.answers, width="stretch", key="swipe_undo"
            )
            yes_col.button(
                t("swipe_yes"), on_click=swipe_answer, args=(True,), type="primary", width="stretch", key="swipe_yes"
            )
            finish_col, restart_col = st.columns(2)
            if finish_col.button(t("swipe_finish"), width="stretch", key="swipe_finish"):
                st.session_state.swipe_done = True
                st.rerun()
            restart_col.button(t("swipe_restart"), on_click=swipe_reset, width="stretch", key="swipe_restart")

# --------------------------------------------------------------------- table
if view == "table":
    table = [
        {
            t("col_title"): display_title(row),
            t("col_year"): row.entry.year,
            **({t("col_rating"): getattr(ratings.get(row.entry.key), "value", None)} if ratings else {}),
            t("col_added"): row.entry.added,
            **{offer_label(ot): offer_summary(offers, ot) for ot in OFFER_TYPES},
            "Letterboxd": row.entry.uri or None,
            t("col_details"): row.availability.link,
        }
        for row, offers in filtered
    ]
    st.dataframe(
        table,
        width="stretch",
        hide_index=True,
        column_config={
            t("col_year"): st.column_config.NumberColumn(format="%d"),
            t("col_rating"): st.column_config.NumberColumn(format="★ %.1f"),
            "Letterboxd": st.column_config.LinkColumn(display_text=t("open")),
            t("col_details"): st.column_config.LinkColumn(display_text=t("open")),
        },
    )

# --------------------------------------------------------------------- services overview
if view == "services":
    st.caption(t("services_caption"))
    kind = st.radio(
        t("offer_type"),
        list(OFFER_TYPES),
        format_func=offer_label,
        horizontal=True,
        key="coverage_type",
    )
    coverage = provider_coverage(rows, kind)
    if not coverage:
        st.info(t("no_offers_of_type"))
    else:
        st.dataframe(
            [
                {
                    t("col_service"): name,
                    t("col_films"): count,
                    t("col_mine"): "✅" if name in subscriptions else "",
                }
                for name, count in coverage
            ],
            width="stretch",
            hide_index=True,
            column_config={
                t("col_films"): st.column_config.ProgressColumn(
                    min_value=0, max_value=len(entries), format="%d"
                ),
            },
        )

st.caption(t("footer"))
