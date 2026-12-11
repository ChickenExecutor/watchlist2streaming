# watchlist2streaming 🎬🇩🇪

Upload your **Letterboxd watchlist** and see, for every film, which services in
**Germany** let you stream it with a subscription, watch it free, rent it or buy it.

- **Two data sources, switchable in the sidebar**
  - **JustWatch**: no key needed, shows **rent/buy prices** and **direct links** to each service.
    It uses JustWatch's unofficial API, so it can break without notice.
  - **TMDB**: the official API, needs a free key. Its watch-provider data also comes from JustWatch,
    but without prices or per-service links.
- **Search** by title or year.
- **Filters**: offer type (subscription / free / free with ads / rent / buy), specific services,
  and **only my subscriptions**.
- **My subscriptions** are saved locally, and films included in them are marked green.
- **Three views**: poster cards, a sortable table, and a *Services* view that counts how many of
  your watchlist films each service carries (useful for picking a subscription).
- Results are cached for 24 h in `data/cache.json`. Use **Refresh availability** to fetch them again.

## Setup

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

Go to Letterboxd **Settings → Data → Export your data**, unzip the download and upload
`watchlist.csv` in the app's sidebar. The app keeps a copy in `data/watchlist.csv`, so you
only need to upload it again after your watchlist changes. Git ignores the `data/` folder.

### TMDB key (only for the TMDB source)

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
  models.py                     Offer / Availability data classes
  backends/justwatch.py         JustWatch GraphQL backend
  backends/tmdb.py              TMDB backend
  backends/base.py              title/year matching, HTTP retries
  service.py                    parallel, cached lookups
  cache.py, settings.py         local JSON storage
  filters.py                    search / filter logic used by the GUI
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
