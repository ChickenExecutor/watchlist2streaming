# watchlist2streaming 

Sync your **Letterboxd watchlist** (or upload its CSV export) and see, for every film, which services in
**Germany** (or another country: the Pi version lets each profile choose) let you stream it with a subscription, watch it free, rent it or buy it.

- **Watchlist sync from letterboxd.com**: enter your username and click *Sync*. The app re-syncs
  by itself when the last sync is older than 12 hours. The CSV upload stays available as a fallback.
- **Two data sources, switchable in the sidebar**
  - **TMDB** (default): the official API, needs a free key. Its watch-provider data also comes
    from JustWatch, but without prices or per-service links.
  - **JustWatch**: no key needed, shows **rent/buy prices** and **direct links** to each service.
    It uses JustWatch's unofficial API, so it can break without notice.
- **11 interface languages** (sidebar, top): English, German, French, Spanish, Italian, Dutch,
  Portuguese, Ukrainian, Russian, Arabic and Persian (Arabic and Persian are laid out right to
  left). Cards show the film title in the chosen language (from TMDB or JustWatch, whichever
  you use), with the Letterboxd title underneath. Films with no translated title keep their
  original one. Switching language only fetches the new titles; availability is reused
  from the last check. The translations
  other than German were machine-written: corrections from native speakers are welcome
  (`watchlist2streaming/locales/<code>.json`).
- **Search** by title or year.
- **Filters**: offer type (subscription / free / free with ads / rent / buy), specific services,
  and **only my subscriptions**.
- **Simplify services** (optional): groups services by where you pay. All Amazon Channels become
  *Amazon Channels*, all Apple TV Channels become *Apple TV Channels*, and ad or basic tiers count as
  the main service.
- **My subscriptions** are saved locally, and films included in them are marked green.
  The Pi version asks once per profile (also for profiles from before the question existed) which of
  Netflix, Disney+, Amazon Prime and HBO Max it has; more services can be ticked in Settings. "Max"
  and "HBO Max" (and other spellings of the same service) count as one.
- **Letterboxd ratings** (optional): each film's average rating (★ 3.9) on the cards, in the table
  and as a sort order. Read from each film's Letterboxd page and cached for a week; only after you
  confirm the Letterboxd Terms of Use notice.
- **Swipe**: go through the films the current filters show one at a time, say yes or no, and get a
  list of the films you'd watch. In the lightweight version the result (and every movie night's
  matches) is saved automatically and can be deleted with one click.
- **Free films on YouTube** (lightweight version, optional): with a YouTube Data API key, full films
  that official channels such as Netzkino or STUDIOCANAL publish for free show up as a *YouTube*
  offer (free with ads). Films you can't watch otherwise are also searched for. Search finds can be
  unofficial uploads: YouTube links are marked, anyone can flag one as fake (its uploader is blocked), and admins can undo that. See
  [docs/raspberry-pi.md](docs/raspberry-pi.md).
- **Other lists** (lightweight version): add any public Letterboxd list by its link (synced nightly
  with the watchlist), or import lists from your Letterboxd export (.zip). Chips above the films
  choose which lists are shown; saved swipe results can be shown the same way.
- **Movie night** (lightweight version): one person starts it and shares a 4-letter code, the
  others join from their own profile. Before starting, the host picks which lists of each person
  and which of their streaming services count (default: watchlists, everyone's subscriptions and
  free films; optionally films to rent or buy, or *only films on everyone's lists*, the
  cross-section of the watchlists). After the start the deck is fixed and nobody can
  join. Everyone swipes on their own phone; a film everyone says yes to is a match. Ends after
  24 hours.
- **Views**: poster cards (12 / 24 / 48 / 96 / all per page), a sortable table, and a *Services* view that counts how many of
  your watchlist films each service carries (useful for picking a subscription).
- Results are cached for 24 h in `data/cache.json`. Use **Refresh availability** to fetch them again.

## Two versions

| | Streamlit app (`app.py`) | Lightweight web version (`python -m watchlist2streaming.web`) |
| --- | --- | --- |
| Best for | your own computer | a Raspberry Pi (even a Zero), several people, phones |
| Needs | Streamlit (+ pandas, pyarrow) | only Python 3.10+ and `requests` |
| Profiles | one | one per person, each with its own password; an admin manages them |
| Away from home | – | Tailscale, or a public HTTPS link via Tailscale Funnel |
| Updates | when you open it | nightly in the background, or on demand |

The lightweight version runs on a Raspberry Pi ([docs/raspberry-pi.md](docs/raspberry-pi.md)) or
on your desktop ([docs/desktop.md](docs/desktop.md)). Quick try on any computer:

```bash
pip install -r requirements-lite.txt
python -m watchlist2streaming.web --port 8080
```

Then open http://localhost:8080.

## Setup (Streamlit app)

Requires Python 3.10+.

```bash
git clone https://github.com/ChickenExecutor/watchlist2streaming.git
cd watchlist2streaming
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
streamlit run app.py
```

The app opens at http://localhost:8501.

### Get your watchlist from Letterboxd

**Option A: sync by username (public watchlists).**

> ⚠️ Syncing reads the letterboxd.com website automatically. Letterboxd's Terms of Use may not
> allow this kind of automated access, so use it at your own risk. The CSV export (option B) is
> the officially supported way. The app shows this warning and keeps syncing disabled, automatic
> sync included, until you confirm it once.

Type your Letterboxd username in the sidebar and click **Sync from Letterboxd**. The app reads `letterboxd.com/<username>/watchlist/`
page by page and saves the result as `data/watchlist.csv`.

- Films that were already in your saved watchlist keep their *date added*. Newly synced films
  get the sync date, because the watchlist pages don't show when a film was added.
- Films you removed on Letterboxd disappear at the next sync.
- If a poster doesn't show the release year, the app fetches it once from the film's page and
  caches it in `data/letterboxd_films.json`.
- Letterboxd has no keyless API, so this reads the website itself. It stops working if your
  watchlist is private, if Letterboxd changes its pages, or if it blocks automated requests.
  In those cases the app shows an error and keeps using the last saved watchlist.

**Option B: CSV export (fallback, works for private watchlists).** Go to Letterboxd
**Settings → Data → Export your data**, unzip the download and upload `watchlist.csv` under
*…or upload watchlist.csv* in the sidebar.

Either way the watchlist is stored in `data/watchlist.csv`, and git ignores the `data/` folder.

### TMDB key (for the default TMDB source)

Create a free account and get a key at <https://www.themoviedb.org/settings/api>. Either the
v3 *API Key* or the v4 *API Read Access Token* works. Provide it in one of three ways:

- paste it into the sidebar field;
- set the environment variable `TMDB_API_KEY`;
- create `.streamlit/secrets.toml` with `TMDB_API_KEY = "..."` (git ignores this file).

## Project layout

```
app.py                          Streamlit GUI
watchlist2streaming/
  watchlist.py                  Letterboxd CSV parser
  letterboxd.py                 sync a public watchlist from letterboxd.com
  models.py                     Offer / Availability data classes
  backends/justwatch.py         JustWatch GraphQL backend
  backends/tmdb.py              TMDB backend
  backends/base.py              title/year matching, HTTP retries
  service.py                    parallel, cached lookups
  cache.py, settings.py         local JSON storage
  filters.py                    search / filter logic used by the GUI
  grouping.py                   "Simplify services" grouping (Amazon Channels etc.)
  ratings.py                    Letterboxd average ratings (cached for a week)
  swipe.py                      the swipe deck
  i18n.py                       interface texts (English, German) and language list
  locales/*.json                the other languages
  web/                          lightweight version: server.py (HTTP + JSON API), jobs.py
                                (background refreshes), store.py (profiles), nights.py (movie
                                night), static/ (web page)
deploy/pi/                      Raspberry Pi install script and systemd service
deploy/desktop/                 start scripts for Windows / macOS / Linux
deploy/funnel.sh                publish the page via Tailscale Funnel
tests/                          pytest suite (no network needed)
```

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

## Notes and limits

- Films are matched by title and year. A wrong match is possible for very obscure or
  identically named films. Each card links to the matched JustWatch/TMDB page so you can check.
- The country is set to `DE` (`COUNTRY` in `app.py`). Both backends support other countries.
- Streaming data © JustWatch. When using TMDB, follow their
  [terms](https://www.themoviedb.org/api-terms-of-use).
