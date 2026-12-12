"""User-interface texts.

English and German live in this file. The other languages are JSON files in
``locales/`` (one per language code) with the same keys as English; a locale
file may also carry keys that this app does not use, which are ignored.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

LANGUAGES = {
    "en": "English",
    "de": "Deutsch",
    "fr": "Français",
    "es": "Español",
    "it": "Italiano",
    "nl": "Nederlands",
    "pt": "Português",
    "uk": "Українська",
    "ru": "Русский",
    "ar": "العربية",
    "fa": "فارسی",
}
RTL_LANGUAGES = frozenset({"ar", "fa"})
DEFAULT_LANGUAGE = "en"
LOCALES_DIR = Path(__file__).parent / "locales"

STRINGS: dict[str, dict[str, str]] = {
    "en": {
        "page_title": "Where can I watch my watchlist?",
        "language": "🌐 Language",
        # watchlist / sync
        "watchlist": "🎬 Watchlist",
        "lb_username": "Letterboxd username",
        "lb_username_placeholder": "e.g. your-username",
        "lb_username_help": "Your watchlist must be public. It is read from letterboxd.com/<username>/watchlist/.",
        "sync_button": "⬇️ Sync from Letterboxd",
        "tos_warning": (
            "**Heads-up:** syncing reads your watchlist directly from the letterboxd.com website. "
            "Letterboxd's Terms of Use may not allow automated access like this, so use it at your "
            "own risk. The CSV export below is the officially supported way."
        ),
        "tos_ack": "I understand, enable syncing",
        "tos_reminder": "⚠️ Syncing may violate Letterboxd's Terms of Use.",
        "sync_need_username": "Enter your Letterboxd username first.",
        "sync_running": "Reading your Letterboxd watchlist…",
        "sync_failed": "Sync failed: {error}",
        "sync_failed_fallback": " Showing your last saved watchlist.",
        "sync_ok": "Synced {count} films.",
        "last_sync": "Last synced {when} from @{user}",
        "upload_expander": "…or upload watchlist.csv",
        "upload_label": "Letterboxd watchlist.csv",
        "upload_help": (
            "Letterboxd → Settings → Data → Export your data, then use watchlist.csv from the zip. "
            "Works for private watchlists too."
        ),
        "get_started": (
            "Enter your **Letterboxd username** and click *Sync*, or upload your "
            "**watchlist.csv**, in the sidebar to get started."
        ),
        # data source
        "data_source": "Data source",
        "availability_from": "Availability from",
        "backend_justwatch": "JustWatch (prices & direct links, no key)",
        "backend_tmdb": "TMDB (official API, needs free key)",
        "tmdb_key": "TMDB API key or read access token",
        "tmdb_key_help": "Free at themoviedb.org/settings/api. Set TMDB_API_KEY to skip this field.",
        "tmdb_key_missing": "Enter a TMDB API key in the sidebar, or switch to the JustWatch source.",
        "refresh": "🔄 Refresh availability",
        "refresh_help": "Ignore the cache and look every film up again.",
        "looking_up": "Looking up films… {done}/{total} ({name})",
        # subscriptions & filters
        "my_subscriptions": "My subscriptions",
        "services_i_pay_for": "Services I pay for",
        "services_i_pay_for_help": "Saved on this computer. Films included in them are marked green.",
        "simplify_services": "Simplify services",
        "simplify_services_help": (
            "Group services by where you pay: all Amazon Channels become 'Amazon Channels', all Apple TV "
            "Channels become 'Apple TV Channels', and ad or basic tiers count as the main service "
            "(e.g. 'Netflix basic with Ads' → 'Netflix')."
        ),
        "filters": "Filters",
        "search": "🔎 Search film",
        "search_placeholder": "Title or year",
        "offer_type": "Offer type",
        "services": "Services",
        "any_service": "Any service",
        "only_my_subscriptions": "Only my subscriptions",
        "only_my_subscriptions_help": "Keep only offers from services in 'My subscriptions'.",
        "show": "Show",
        "show_matching": "Films with matching offers",
        "show_all": "All films",
        "show_none": "Films with no matching offer",
        "sort_by": "Sort by",
        "sort_added_desc": "Recently added",
        "sort_added_asc": "Oldest added",
        "sort_title": "Title",
        "sort_year": "Release year",
        # Letterboxd ratings
        "lb_ratings": "⭐ Show Letterboxd ratings",
        "lb_ratings_help": (
            "Loads each film's average rating from letterboxd.com: one request per film, cached for "
            "a week. Like syncing, this may violate Letterboxd's Terms of Use."
        ),
        "lb_ratings_need_ack": "Confirm the Letterboxd notice to load ratings.",
        "loading_ratings": "Loading Letterboxd ratings… {done}/{total}",
        "ratings_failed": "Some Letterboxd ratings could not be loaded ({error}). They are retried next time.",
        "sort_rating": "Letterboxd rating",
        "col_rating": "Rating",
        "rating_title": "Average Letterboxd rating (out of 5)",
        # swipe
        "tab_swipe": "🃏 Swipe",
        "swipe_intro": "Go through the films the current filters show, one at a time, and say yes to what you'd watch. You get a list at the end, which is saved below.",
        "swipe_hint": "Swipe right for yes, left for no, or use the buttons or arrow keys.",
        "swipe_start": "Start ({count} films)",
        "swipe_empty": "No films match the current filters.",
        "swipe_yes": "✓ Yes",
        "swipe_no": "✗ No",
        "swipe_undo": "↶ Undo",
        "swipe_progress": "{done} of {total}",
        "swipe_finish": "Show my list",
        "swipe_restart": "Start over",
        "swipe_result": "You'd watch {count} film(s):",
        "swipe_result_none": "You didn't say yes to any film this time.",
        "swipe_copy": "List as text",
        # movie night (lite version)
        "night_title": "🍿 Movie night",
        "night_start": "Start movie night",
        "night_code_placeholder": "Code",
        "night_join": "Join",
        "night_continue": "Continue movie night {code}",
        "night_share": "Others join from their own profile with this code (Swipe → Join).",
        "night_leave": "Leave",
        "night_leave_confirm": "Leave this movie night?",
        "night_matches": "Matches ({count})",
        "night_back": "Back to swiping",
        "night_match": "It's a match!",
        "night_match_note": "Everyone said yes.",
        "night_keep_swiping": "Keep swiping",
        "night_show_matches": "Show matches",
        "night_no_matches": "No matches yet.",
        "night_votes": "Most yes votes",
        "night_yes_by": "Yes: {names}",
        "night_waiting": "Waiting for {names} to finish.",
        "night_all_done": "Everyone is done.",
        "night_done_swiping": "You've swiped all films.",
        # offer types
        "offer_flatrate": "Subscription",
        "offer_free": "Free",
        "offer_ads": "Free with ads",
        "offer_rent": "Rent",
        "offer_buy": "Buy",
        "offer_on": "{type} on {provider}",
        # metrics
        "metric_total": "Films on watchlist",
        "metric_available": "Available somewhere",
        "metric_mine": "In my subscriptions",
        "metric_shown": "Shown",
        "lookup_errors": "⚠️ {count} lookup(s) failed. Click Refresh to retry.",
        # tabs
        "view": "View",
        "tab_films": "🎞️ Films",
        "tab_table": "📋 Table",
        "tab_services": "📺 Services",
        # cards
        "no_matches": "No films match these filters.",
        "per_page": "Films per page",
        "all": "All",
        "page_of": "Page (of {pages})",
        "included_in": "✅ Included in {services}",
        "lookup_failed": "⚠️ Lookup failed",
        "not_found": "❔ Not found in the database",
        "not_available": "Not available in Germany right now",
        "hidden_offers": "+{count} offer(s) hidden by filters",
        # table
        "col_title": "Title",
        "col_year": "Year",
        "col_added": "Added",
        "col_details": "Details",
        "open": "open",
        # services tab
        "services_caption": (
            "How many films of your whole watchlist each service has right now. "
            "Useful for deciding which subscription to get."
        ),
        "no_offers_of_type": "No offers of this type.",
        "col_service": "Service",
        "col_films": "Films",
        "col_mine": "Mine",
        "footer": (
            "Streaming data by JustWatch (directly, or via TMDB). Availability changes often; "
            "results are cached for 24 hours."
        ),
        # lightweight web version
        "app_name": "Watchlist → Streaming",
        "profile": "Profile",
        "choose_profile": "Who's watching?",
        "new_profile": "New profile",
        "new_profile_placeholder": "Your name",
        "create": "Create",
        "password": "Password",
        "login": "Log in",
        "login_failed": "Wrong password.",
        "settings": "Settings",
        "close": "Close",
        "filters_button": "Filters",
        "reset_filters": "Reset filters",
        "status_queued": "Update queued…",
        "status_sync": "Syncing from Letterboxd…",
        "status_running": "Updating availability… {done}/{total}",
        "status_updated": "Updated {when}",
        "status_never": "Not looked up yet.",
        "status_error": "Update failed: {error}",
        "pending": "Waiting for lookup…",
        "upload_done": "Watchlist uploaded: {count} films.",
        "sync_started": "Sync started.",
        "get_started_lite": "Open ⚙️ Settings to sync from Letterboxd or upload your watchlist.csv.",
        "page_x_of_y": "Page {page} of {pages}",
        "previous": "Previous",
        "next": "Next",
        "save": "Save",
        "saved": "Saved.",
        "add_service_placeholder": "Add a service…",
        "subscriptions_help_lite": "Saved in your profile. Films included in them are marked green.",
        "lookup_errors_lite": "⚠️ {count} lookup(s) failed.",
        "retry": "Retry",
        "profile_password": "Password (at least 4 characters)",
        "password_too_short": "The password needs at least 4 characters.",
        "passwords_dont_match": "The passwords don't match.",
        "repeat_password": "Repeat password",
        "unlock": "Unlock",
        "unlock_prompt": "Enter the password for this profile.",
        "back": "Back",
        "set_password_title": "Set a password",
        "set_password_note": "Profiles now need a password. Choose one for {name}.",
        "profile_section": "Profile",
        "change_password": "Change password",
        "current_password": "Current password",
        "new_password": "New password",
        "password_changed": "Password changed. Other devices need the new password.",
        "log_out_profile": "Log out of this profile",
        "delete_profile": "Delete profile",
        "delete_profile_note": (
            "Deletes this profile with its watchlist, settings and subscriptions for good, and takes it "
            "out of movie nights. Enter the profile password to confirm."
        ),
        "delete_profile_confirm": "Really delete {name}? This can't be undone.",
        "profile_deleted": "{name} was deleted.",
        "delete_profile_admin_note": "If you are the only admin, the oldest remaining profile becomes admin.",
        "admin_title": "Manage profiles",
        "admin_note": (
            "As admin you can rename profiles, set a new password (e.g. when one was forgotten), "
            "give or take admin rights and delete profiles. You can't open other profiles."
        ),
        "admin_you": "you",
        "admin_rename": "Rename",
        "admin_saved": "Saved.",
        "admin_set_password": "Set password",
        "admin_password_set": "New password set for {name}. They are logged out on all devices.",
        "admin_make": "Make admin",
        "admin_remove": "Remove admin",
        "backend_unavailable": "not set up",
        "tmdb_not_configured": "TMDB needs an API key on the server: set TMDB_API_KEY in w2s.env (desktop) or /etc/watchlist2streaming.env (Pi), then restart the server.",
        "saved_title": "Saved",
        "saved_note": "Every finished swipe and the matches of every movie night are kept here.",
        "saved_swipe": "Swipe · {date}",
        "saved_night": "Movie night · {date}",
        "saved_count": "{count} film(s)",
        "saved_with": "with {names}",
        "saved_delete": "Delete",
        "saved_delete_all": "Delete all saved",
        "saved_delete_all_confirm": "Delete all saved swipe results and movie night matches?",
        "list_watchlist": "Watchlist",
        "metric_total_lists": "Films in the chosen lists",
        "lists_title": "📋 Lists",
        "lists_help": "Add Letterboxd lists next to your watchlist. Choose which lists to show with the buttons above the films.",
        "list_add_link": "Add a public list by its link",
        "list_link_placeholder": "letterboxd.com/user/list/name/",
        "list_add": "Add",
        "list_added": "List added. Its films are being read from Letterboxd.",
        "list_need_ack": "Confirm the Letterboxd notice in the Watchlist section to add list links.",
        "list_synced": "synced {when}",
        "list_syncing": "waiting to be read…",
        "list_imported": "imported {when}",
        "list_delete_confirm": "Remove the list {name}?",
        "list_import": "…or import lists from your Letterboxd export",
        "list_import_help": "Letterboxd → Settings → Data → Export your data, then choose the .zip here. Importing again replaces lists with the same name. Works for private lists too.",
        "list_import_button": "Import chosen lists",
        "list_import_done": "{count} list(s) imported.",
        "list_on": "📋 {names}",
        "night_intro": "Swipe together: everyone swipes on their own phone, and a film everyone says yes to is a match. Whoever starts it chooses which lists and streaming services count before swiping begins.",
        "night_empty": "No films in this movie night.",
        "night_on_lists": "📋 On the lists of {names}",
        "night_lobby_host": "Choose what goes into the deck, then start. Nobody can join or change anything after the start.",
        "night_lobby_wait": "Waiting for {name} to start. This is what {name} chose:",
        "night_opt_lists": "Lists",
        "night_opt_services": "Streaming services",
        "night_opt_no_services": "No subscriptions set.",
        "night_opt_any_service": "No streaming service chosen, so every streaming service counts.",
        "night_opt_free": "Free films (free or with ads)",
        "night_opt_rent_buy": "Also films to rent or buy",
        "night_deck_count": "{count} film(s) in the deck",
        "night_begin": "Start swiping",
        "yt_title": "Free films on YouTube",
        "yt_status": "{films} free films from {sources} channel(s), last read {date}.",
        "yt_not_scanned": "The channels haven't been read yet.",
        "yt_searches": "Searches left today: {left} of {budget} · {searched} films searched so far",
        "yt_untrust": "No longer trust",
        "yt_untrust_confirm": "Stop showing films from {name}?",
        "yt_searching": "Searching…",
        "yt_last_search": "Last search {date}: {searched} searched, {found} found, {waiting} still waiting.",
        "yt_no_search_yet": "No search yet. It starts by itself when no refresh is running.",
        "yt_search_now": "Search now",
        "yt_sources": "Channels read every week",
        "yt_disclaimer": "YouTube links are found automatically and may be unofficial (pirated or fake) uploads.",
        "yt_found_title": "Found by search",
        "yt_found_note": "Block a channel if its videos are fake or not the film.",
        "yt_open_channel": "Open channel",
        "yt_block": "Block channel",
        "yt_block_confirm": "Never show films from {name} again?",
        "yt_nothing_found": "Nothing found by searching yet.",
        "yt_blocked_title": "Blocked channels",
        "yt_unblock": "Unblock",
        "night_opt_youtube": "Free films on YouTube (may be unofficial uploads)",
        "yt_fake": "Fake",
        "yt_fake_title": "Mark as fake and block the uploader",
        "yt_fake_confirm": "Is this YouTube video fake or not the film? It will be hidden for everyone, and films from its uploader too.",
        "yt_fake_blocked": "Thanks! {name} is blocked for everyone.",
        "yt_fake_hidden": "Thanks! The video is hidden for everyone.",
        "yt_hidden_title": "Videos marked as fake",
        "yt_show_again": "Show again",
        "yt_by": "by {name}",
        "yt_waiting_title": "Waiting to be searched ({count})",
        "yt_waiting_note": "Up to {budget} films are searched per day, in this order: about {days} more day(s).",
        "yt_never_searched": "not searched yet",
        "yt_searched_on": "not found on {date}",
        "yt_waiting_more": "… and {count} more",
        "yt_search_film": "Search now",
        "yt_film_found": "Found on YouTube: {title}",
        "yt_film_not_found": "Not on YouTube: {title}",
        "yt_beyond_confirm": "Today's {budget} searches are used up. Search anyway? It uses YouTube's reserve (about {left} more searches possible today).",
        "yt_extra_status": "Extra searches by admins today: {count} · about {left} more possible",
        "yt_quota_exhausted": "YouTube's quota for today is used up. Searching continues after 9:00 (CET).",
        "date_format": "%Y-%m-%d %H:%M",
    },
    "de": {
        "page_title": "Wo kann ich meine Watchlist schauen? 🇩🇪",
        "language": "🌐 Sprache",
        "watchlist": "🎬 Watchlist",
        "lb_username": "Letterboxd-Benutzername",
        "lb_username_placeholder": "z. B. dein-benutzername",
        "lb_username_help": (
            "Deine Watchlist muss öffentlich sein. Sie wird von "
            "letterboxd.com/<benutzername>/watchlist/ gelesen."
        ),
        "sync_button": "⬇️ Von Letterboxd synchronisieren",
        "tos_warning": (
            "**Hinweis:** Beim Synchronisieren wird deine Watchlist direkt von der Website "
            "letterboxd.com gelesen. Die Nutzungsbedingungen von Letterboxd erlauben solche "
            "automatisierten Zugriffe möglicherweise nicht. Die Nutzung erfolgt auf eigenes Risiko. "
            "Der CSV-Export unten ist der offiziell vorgesehene Weg."
        ),
        "tos_ack": "Verstanden, Synchronisieren aktivieren",
        "tos_reminder": "⚠️ Synchronisieren verstößt möglicherweise gegen die Nutzungsbedingungen von Letterboxd.",
        "sync_need_username": "Gib zuerst deinen Letterboxd-Benutzernamen ein.",
        "sync_running": "Lese deine Letterboxd-Watchlist…",
        "sync_failed": "Synchronisieren fehlgeschlagen: {error}",
        "sync_failed_fallback": " Es wird deine zuletzt gespeicherte Watchlist angezeigt.",
        "sync_ok": "{count} Filme synchronisiert.",
        "last_sync": "Zuletzt synchronisiert am {when} von @{user}",
        "upload_expander": "…oder watchlist.csv hochladen",
        "upload_label": "Letterboxd watchlist.csv",
        "upload_help": (
            "Letterboxd → Settings → Data → Export your data, dann watchlist.csv aus der ZIP-Datei "
            "verwenden. Funktioniert auch für private Watchlists."
        ),
        "get_started": (
            "Gib in der Seitenleiste deinen **Letterboxd-Benutzernamen** ein und klicke auf "
            "*Synchronisieren*, oder lade deine **watchlist.csv** hoch."
        ),
        "data_source": "Datenquelle",
        "availability_from": "Verfügbarkeit von",
        "backend_justwatch": "JustWatch (Preise & direkte Links, ohne Schlüssel)",
        "backend_tmdb": "TMDB (offizielle API, kostenloser Schlüssel nötig)",
        "tmdb_key": "TMDB-API-Schlüssel oder Read Access Token",
        "tmdb_key_help": (
            "Kostenlos unter themoviedb.org/settings/api. Mit der Umgebungsvariable "
            "TMDB_API_KEY entfällt dieses Feld."
        ),
        "tmdb_key_missing": (
            "Gib in der Seitenleiste einen TMDB-API-Schlüssel ein oder wechsle zur Quelle JustWatch."
        ),
        "refresh": "🔄 Verfügbarkeit aktualisieren",
        "refresh_help": "Cache ignorieren und alle Filme neu abfragen.",
        "looking_up": "Filme werden abgefragt… {done}/{total} ({name})",
        "my_subscriptions": "Meine Abos",
        "services_i_pay_for": "Dienste, die ich abonniert habe",
        "services_i_pay_for_help": (
            "Wird auf diesem Computer gespeichert. Filme, die darin enthalten sind, werden grün markiert."
        ),
        "simplify_services": "Dienste zusammenfassen",
        "simplify_services_help": (
            "Dienste danach gruppieren, wo du bezahlst: alle Amazon Channels werden zu „Amazon Channels“, "
            "alle Apple TV Channels zu „Apple TV Channels“, und Tarife mit Werbung oder Basis-Tarife zählen "
            "zum Hauptdienst (z. B. „Netflix basic with Ads“ → „Netflix“)."
        ),
        "filters": "Filter",
        "search": "🔎 Film suchen",
        "search_placeholder": "Titel oder Jahr",
        "offer_type": "Angebotsart",
        "services": "Dienste",
        "any_service": "Alle Dienste",
        "only_my_subscriptions": "Nur meine Abos",
        "only_my_subscriptions_help": "Nur Angebote von Diensten aus „Meine Abos“ anzeigen.",
        "show": "Anzeigen",
        "show_matching": "Filme mit passenden Angeboten",
        "show_all": "Alle Filme",
        "show_none": "Filme ohne passendes Angebot",
        "sort_by": "Sortieren nach",
        "sort_added_desc": "Zuletzt hinzugefügt",
        "sort_added_asc": "Zuerst hinzugefügt",
        "sort_title": "Titel",
        "sort_year": "Erscheinungsjahr",
        # Letterboxd ratings
        "lb_ratings": "⭐ Letterboxd-Bewertungen anzeigen",
        "lb_ratings_help": (
            "Lädt die Durchschnittsbewertung jedes Films von letterboxd.com: eine Anfrage pro Film, "
            "eine Woche zwischengespeichert. Wie das Synchronisieren verstößt das möglicherweise gegen "
            "die Nutzungsbedingungen von Letterboxd."
        ),
        "lb_ratings_need_ack": "Bestätige den Letterboxd-Hinweis, um Bewertungen zu laden.",
        "loading_ratings": "Lade Letterboxd-Bewertungen… {done}/{total}",
        "ratings_failed": "Einige Letterboxd-Bewertungen konnten nicht geladen werden ({error}). Sie werden beim nächsten Mal erneut versucht.",
        "sort_rating": "Letterboxd-Bewertung",
        "col_rating": "Bewertung",
        "rating_title": "Durchschnittliche Letterboxd-Bewertung (von 5)",
        # swipe
        "tab_swipe": "🃏 Swipen",
        "swipe_intro": "Geh die Filme, die die aktuellen Filter zeigen, einzeln durch und sag Ja zu allem, was du schauen würdest. Am Ende bekommst du eine Liste, die unten gespeichert wird.",
        "swipe_hint": "Nach rechts wischen für Ja, nach links für Nein, oder die Knöpfe bzw. Pfeiltasten nutzen.",
        "swipe_start": "Starten ({count} Filme)",
        "swipe_empty": "Keine Filme passen zu den aktuellen Filtern.",
        "swipe_yes": "✓ Ja",
        "swipe_no": "✗ Nein",
        "swipe_undo": "↶ Zurück",
        "swipe_progress": "{done} von {total}",
        "swipe_finish": "Meine Liste zeigen",
        "swipe_restart": "Neu starten",
        "swipe_result": "Du würdest {count} Film(e) schauen:",
        "swipe_result_none": "Diesmal hast du zu keinem Film Ja gesagt.",
        "swipe_copy": "Liste als Text",
        # movie night (lite version)
        "night_title": "🍿 Filmabend",
        "night_start": "Filmabend starten",
        "night_code_placeholder": "Code",
        "night_join": "Beitreten",
        "night_continue": "Filmabend {code} fortsetzen",
        "night_share": "Andere treten mit diesem Code aus ihrem eigenen Profil bei (Swipen → Beitreten).",
        "night_leave": "Verlassen",
        "night_leave_confirm": "Diesen Filmabend verlassen?",
        "night_matches": "Matches ({count})",
        "night_back": "Zurück zum Swipen",
        "night_match": "Es ist ein Match!",
        "night_match_note": "Alle haben Ja gesagt.",
        "night_keep_swiping": "Weiter swipen",
        "night_show_matches": "Matches zeigen",
        "night_no_matches": "Noch keine Matches.",
        "night_votes": "Die meisten Ja-Stimmen",
        "night_yes_by": "Ja: {names}",
        "night_waiting": "Warte auf {names}.",
        "night_all_done": "Alle sind fertig.",
        "night_done_swiping": "Du hast alle Filme geswipt.",
        "offer_flatrate": "Im Abo",
        "offer_free": "Kostenlos",
        "offer_ads": "Kostenlos mit Werbung",
        "offer_rent": "Leihen",
        "offer_buy": "Kaufen",
        "offer_on": "{type} bei {provider}",
        "metric_total": "Filme auf der Watchlist",
        "metric_available": "Irgendwo verfügbar",
        "metric_mine": "In meinen Abos",
        "metric_shown": "Angezeigt",
        "lookup_errors": "⚠️ {count} Abfrage(n) fehlgeschlagen. Zum Wiederholen auf Aktualisieren klicken.",
        "view": "Ansicht",
        "tab_films": "🎞️ Filme",
        "tab_table": "📋 Tabelle",
        "tab_services": "📺 Dienste",
        "no_matches": "Keine Filme passen zu diesen Filtern.",
        "per_page": "Filme pro Seite",
        "all": "Alle",
        "page_of": "Seite (von {pages})",
        "included_in": "✅ Enthalten in {services}",
        "lookup_failed": "⚠️ Abfrage fehlgeschlagen",
        "not_found": "❔ Nicht in der Datenbank gefunden",
        "not_available": "Derzeit in Deutschland nicht verfügbar",
        "hidden_offers": "+{count} Angebot(e) durch Filter ausgeblendet",
        "col_title": "Titel",
        "col_year": "Jahr",
        "col_added": "Hinzugefügt",
        "col_details": "Details",
        "open": "öffnen",
        "services_caption": (
            "Wie viele Filme deiner gesamten Watchlist jeder Dienst gerade hat. "
            "Hilft bei der Entscheidung, welches Abo sich lohnt."
        ),
        "no_offers_of_type": "Keine Angebote dieser Art.",
        "col_service": "Dienst",
        "col_films": "Filme",
        "col_mine": "Meins",
        "footer": (
            "Streaming-Daten von JustWatch (direkt oder über TMDB). Die Verfügbarkeit ändert sich oft; "
            "Ergebnisse werden 24 Stunden zwischengespeichert."
        ),
        "app_name": "Watchlist → Streaming",
        "profile": "Profil",
        "choose_profile": "Wer schaut?",
        "new_profile": "Neues Profil",
        "new_profile_placeholder": "Dein Name",
        "create": "Anlegen",
        "password": "Passwort",
        "login": "Anmelden",
        "login_failed": "Falsches Passwort.",
        "settings": "Einstellungen",
        "close": "Schließen",
        "filters_button": "Filter",
        "reset_filters": "Filter zurücksetzen",
        "status_queued": "Aktualisierung geplant…",
        "status_sync": "Synchronisiere von Letterboxd…",
        "status_running": "Verfügbarkeit wird aktualisiert… {done}/{total}",
        "status_updated": "Aktualisiert {when}",
        "status_never": "Noch nicht abgefragt.",
        "status_error": "Aktualisierung fehlgeschlagen: {error}",
        "pending": "Wartet auf Abfrage…",
        "upload_done": "Watchlist hochgeladen: {count} Filme.",
        "sync_started": "Synchronisierung gestartet.",
        "get_started_lite": "Öffne ⚙️ Einstellungen, um von Letterboxd zu synchronisieren oder deine watchlist.csv hochzuladen.",
        "page_x_of_y": "Seite {page} von {pages}",
        "previous": "Zurück",
        "next": "Weiter",
        "save": "Speichern",
        "saved": "Gespeichert.",
        "add_service_placeholder": "Dienst hinzufügen…",
        "subscriptions_help_lite": "Wird in deinem Profil gespeichert. Filme, die darin enthalten sind, werden grün markiert.",
        "lookup_errors_lite": "⚠️ {count} Abfrage(n) fehlgeschlagen.",
        "retry": "Erneut versuchen",
        "profile_password": "Passwort (mindestens 4 Zeichen)",
        "password_too_short": "Das Passwort braucht mindestens 4 Zeichen.",
        "passwords_dont_match": "Die Passwörter stimmen nicht überein.",
        "repeat_password": "Passwort wiederholen",
        "unlock": "Entsperren",
        "unlock_prompt": "Gib das Passwort für dieses Profil ein.",
        "back": "Zurück",
        "set_password_title": "Passwort festlegen",
        "set_password_note": "Profile brauchen jetzt ein Passwort. Lege eins für {name} fest.",
        "profile_section": "Profil",
        "change_password": "Passwort ändern",
        "current_password": "Aktuelles Passwort",
        "new_password": "Neues Passwort",
        "password_changed": "Passwort geändert. Andere Geräte brauchen das neue Passwort.",
        "log_out_profile": "Von diesem Profil abmelden",
        "delete_profile": "Profil löschen",
        "delete_profile_note": (
            "Löscht dieses Profil mit Watchlist, Einstellungen und Abos endgültig und nimmt es aus "
            "Filmabenden heraus. Gib zur Bestätigung das Profil-Passwort ein."
        ),
        "delete_profile_confirm": "{name} wirklich löschen? Das lässt sich nicht rückgängig machen.",
        "profile_deleted": "{name} wurde gelöscht.",
        "delete_profile_admin_note": "Wenn du die einzige Admin-Person bist, wird das älteste verbleibende Profil Admin.",
        "admin_title": "Profile verwalten",
        "admin_note": (
            "Als Admin kannst du Profile umbenennen, ein neues Passwort setzen (z. B. wenn es vergessen "
            "wurde), Adminrechte vergeben oder entziehen und Profile löschen. Andere Profile öffnen "
            "kannst du nicht."
        ),
        "admin_you": "du",
        "admin_rename": "Umbenennen",
        "admin_saved": "Gespeichert.",
        "admin_set_password": "Passwort setzen",
        "admin_password_set": "Neues Passwort für {name} gesetzt. Das Profil ist auf allen Geräten abgemeldet.",
        "admin_make": "Zum Admin machen",
        "admin_remove": "Adminrechte entziehen",
        "backend_unavailable": "nicht eingerichtet",
        "tmdb_not_configured": "TMDB braucht einen API-Schlüssel auf dem Server: TMDB_API_KEY in w2s.env (Desktop) oder /etc/watchlist2streaming.env (Pi) eintragen und den Server neu starten.",
        "saved_title": "Gespeichert",
        "saved_note": "Jede beendete Swipe-Runde und die Matches jedes Filmabends landen hier.",
        "saved_swipe": "Swipen · {date}",
        "saved_night": "Filmabend · {date}",
        "saved_count": "{count} Film(e)",
        "saved_with": "mit {names}",
        "saved_delete": "Löschen",
        "saved_delete_all": "Alle gespeicherten löschen",
        "saved_delete_all_confirm": "Alle gespeicherten Swipe-Ergebnisse und Filmabend-Matches löschen?",
        "list_watchlist": "Watchlist",
        "metric_total_lists": "Filme in den gewählten Listen",
        "lists_title": "📋 Listen",
        "lists_help": "Füge Letterboxd-Listen neben deiner Watchlist hinzu. Welche Listen angezeigt werden, wählst du mit den Knöpfen über den Filmen.",
        "list_add_link": "Öffentliche Liste per Link hinzufügen",
        "list_link_placeholder": "letterboxd.com/user/list/name/",
        "list_add": "Hinzufügen",
        "list_added": "Liste hinzugefügt. Ihre Filme werden von Letterboxd gelesen.",
        "list_need_ack": "Bestätige den Letterboxd-Hinweis im Abschnitt Watchlist, um Listen-Links hinzuzufügen.",
        "list_synced": "synchronisiert {when}",
        "list_syncing": "wird gleich gelesen…",
        "list_imported": "importiert {when}",
        "list_delete_confirm": "Liste {name} entfernen?",
        "list_import": "…oder Listen aus deinem Letterboxd-Export importieren",
        "list_import_help": "Letterboxd → Settings → Data → Export your data, dann hier die .zip-Datei wählen. Erneutes Importieren ersetzt Listen mit gleichem Namen. Funktioniert auch für private Listen.",
        "list_import_button": "Gewählte Listen importieren",
        "list_import_done": "{count} Liste(n) importiert.",
        "list_on": "📋 {names}",
        "night_intro": "Gemeinsam swipen: Alle swipen auf dem eigenen Handy, und ein Film, zu dem alle Ja sagen, ist ein Match. Wer den Filmabend startet, wählt vorher, welche Listen und Streamingdienste zählen.",
        "night_empty": "Keine Filme in diesem Filmabend.",
        "night_on_lists": "📋 Auf den Listen von {names}",
        "night_lobby_host": "Wähle, was in den Stapel kommt, und starte dann. Nach dem Start kann niemand mehr beitreten oder etwas ändern.",
        "night_lobby_wait": "Warten, bis {name} startet. Das hat {name} gewählt:",
        "night_opt_lists": "Listen",
        "night_opt_services": "Streamingdienste",
        "night_opt_no_services": "Keine Abos eingetragen.",
        "night_opt_any_service": "Kein Streamingdienst gewählt, daher zählt jeder Streamingdienst.",
        "night_opt_free": "Kostenlose Filme (gratis oder mit Werbung)",
        "night_opt_rent_buy": "Auch Filme zum Leihen oder Kaufen",
        "night_deck_count": "{count} Film(e) im Stapel",
        "night_begin": "Swipen starten",
        "yt_title": "Kostenlose Filme auf YouTube",
        "yt_status": "{films} kostenlose Filme von {sources} Kanal/Kanälen, zuletzt gelesen {date}.",
        "yt_not_scanned": "Die Kanäle wurden noch nicht gelesen.",
        "yt_searches": "Suchen heute übrig: {left} von {budget} · bisher {searched} Filme gesucht",
        "yt_untrust": "Nicht mehr vertrauen",
        "yt_untrust_confirm": "Filme von {name} nicht mehr anzeigen?",
        "yt_searching": "Suche läuft…",
        "yt_last_search": "Letzte Suche {date}: {searched} gesucht, {found} gefunden, {waiting} warten noch.",
        "yt_no_search_yet": "Noch keine Suche. Sie startet von selbst, sobald keine Aktualisierung läuft.",
        "yt_search_now": "Jetzt suchen",
        "yt_sources": "Wöchentlich gelesene Kanäle",
        "yt_disclaimer": "YouTube-Links werden automatisch gefunden und können inoffizielle (raubkopierte oder gefälschte) Uploads sein.",
        "yt_found_title": "Durch die Suche gefunden",
        "yt_found_note": "Sperre einen Kanal, wenn seine Videos gefälscht oder nicht der Film sind.",
        "yt_open_channel": "Kanal öffnen",
        "yt_block": "Kanal sperren",
        "yt_block_confirm": "Filme von {name} nie mehr anzeigen?",
        "yt_nothing_found": "Durch die Suche noch nichts gefunden.",
        "yt_blocked_title": "Gesperrte Kanäle",
        "yt_unblock": "Entsperren",
        "night_opt_youtube": "Kostenlose Filme auf YouTube (können inoffizielle Uploads sein)",
        "yt_fake": "Fake",
        "yt_fake_title": "Als Fake melden und Uploader sperren",
        "yt_fake_confirm": "Ist dieses YouTube-Video ein Fake oder nicht der Film? Es wird für alle ausgeblendet, ebenso die Filme des Uploaders.",
        "yt_fake_blocked": "Danke! {name} ist für alle gesperrt.",
        "yt_fake_hidden": "Danke! Das Video ist für alle ausgeblendet.",
        "yt_hidden_title": "Als Fake gemeldete Videos",
        "yt_show_again": "Wieder zeigen",
        "yt_by": "von {name}",
        "yt_waiting_title": "Warten auf die Suche ({count})",
        "yt_waiting_note": "Pro Tag werden bis zu {budget} Filme gesucht, in dieser Reihenfolge: noch etwa {days} Tag(e).",
        "yt_never_searched": "noch nicht gesucht",
        "yt_searched_on": "am {date} nicht gefunden",
        "yt_waiting_more": "… und {count} weitere",
        "yt_search_film": "Jetzt suchen",
        "yt_film_found": "Auf YouTube gefunden: {title}",
        "yt_film_not_found": "Nicht auf YouTube: {title}",
        "yt_beyond_confirm": "Die {budget} Suchen von heute sind aufgebraucht. Trotzdem suchen? Das nutzt die Reserve von YouTube (heute noch etwa {left} Suchen möglich).",
        "yt_extra_status": "Zusätzliche Suchen durch Admins heute: {count} · noch etwa {left} möglich",
        "yt_quota_exhausted": "Das YouTube-Kontingent für heute ist aufgebraucht. Die Suche geht nach 9:00 Uhr (MEZ) weiter.",
        "date_format": "%d.%m.%Y %H:%M",
    },
}


def _load_locales() -> None:
    english = STRINGS["en"]
    for code in LANGUAGES:
        path = LOCALES_DIR / f"{code}.json"
        if code in STRINGS or not path.exists():
            continue
        table = json.loads(path.read_text(encoding="utf-8"))
        STRINGS[code] = {key: text for key, text in table.items() if key in english}


_load_locales()


def is_rtl(language: str) -> bool:
    return language in RTL_LANGUAGES


def translator(language: str) -> Callable[..., str]:
    """Return t(key, **values) for a language, falling back to English."""
    table = STRINGS.get(language, STRINGS[DEFAULT_LANGUAGE])
    fallback = STRINGS[DEFAULT_LANGUAGE]

    def t(key: str, **values: object) -> str:
        text = table.get(key) or fallback.get(key) or key
        return text.format(**values) if values else text

    return t
