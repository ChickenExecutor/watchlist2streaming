from watchlist2streaming.backends import JustWatchBackend, TMDBBackend
from watchlist2streaming.backends.base import Candidate, pick_best

from .conftest import FakeResponse, FakeSession

# ----------------------------------------------------------------- matching


def test_pick_best_prefers_year_over_rank():
    hits = [
        Candidate(["Dune"], 1984, "old", rank=0),
        Candidate(["Dune"], 2021, "new", rank=1),
    ]
    assert pick_best(hits, "Dune", 2021).payload == "new"


def test_pick_best_tolerates_off_by_one_year():
    hits = [Candidate(["Caché"], 2006, "hit")]
    assert pick_best(hits, "Caché", 2005).payload == "hit"


def test_pick_best_rejects_wrong_film():
    hits = [Candidate(["Something Else"], 1960, "x")]
    assert pick_best(hits, "Psycho", 1998) is None


# ----------------------------------------------------------------- TMDB

TMDB_SEARCH = {
    "results": [
        {
            "id": 274,
            "title": "The Silence of the Lambs",
            "original_title": "The Silence of the Lambs",
            "release_date": "1991-02-14",
            "poster_path": "/poster.jpg",
        }
    ]
}
TMDB_PROVIDERS = {
    "id": 274,
    "results": {
        "DE": {
            "link": "https://www.themoviedb.org/movie/274/watch?locale=DE",
            "flatrate": [{"provider_name": "Netflix", "logo_path": "/nf.jpg", "provider_id": 8}],
            "rent": [
                {"provider_name": "Apple TV", "logo_path": "/apple.jpg", "provider_id": 2},
                {"provider_name": "Amazon Video", "logo_path": "/amz.jpg", "provider_id": 10},
            ],
            "buy": [{"provider_name": "Apple TV", "logo_path": "/apple.jpg", "provider_id": 2}],
        },
        "US": {"flatrate": [{"provider_name": "Max", "provider_id": 1899}]},
    },
}


def tmdb_handler(method, url, kwargs):
    if url.endswith("/search/movie"):
        return FakeResponse(TMDB_SEARCH)
    if url.endswith("/movie/274"):
        lang = kwargs["params"]["language"]
        title = "Das Schweigen der Lämmer" if lang == "de-DE" else "The Silence of the Lambs"
        return FakeResponse(
            {"id": 274, "title": title, "poster_path": f"/{lang}.jpg", "runtime": 118, "watch/providers": TMDB_PROVIDERS}
        )
    return FakeResponse({}, 404)


def test_tmdb_lookup_returns_german_offers():
    session = FakeSession(tmdb_handler)
    result = TMDBBackend("abc123", session=session).lookup("The Silence of the Lambs", 1991)

    assert result.found and result.title == "The Silence of the Lambs"
    assert result.runtime == 118
    assert result.poster == "https://image.tmdb.org/t/p/w342/en-US.jpg"
    assert [(o.provider, o.type) for o in result.offers] == [
        ("Netflix", "flatrate"),
        ("Amazon Video", "rent"),
        ("Apple TV", "rent"),
        ("Apple TV", "buy"),
    ]
    assert all(o.provider != "Max" for o in result.offers)  # US offers ignored
    # v3 keys go in the query string
    assert session.calls[0][2]["params"]["api_key"] == "abc123"
    assert session.calls[0][2]["params"]["primary_release_year"] == 1991


def test_tmdb_german_titles_but_english_search():
    session = FakeSession(tmdb_handler)
    result = TMDBBackend("k", language="de-DE", session=session).lookup("The Silence of the Lambs", 1991)
    assert result.title == "Das Schweigen der Lämmer"
    assert session.calls[0][2]["params"]["language"] == "en-US"  # search
    assert session.calls[1][2]["params"]["append_to_response"] == "watch/providers,keywords"


def test_tmdb_title_only_lookup():
    session = FakeSession(tmdb_handler)
    assert TMDBBackend("k", session=session).lookup("The Silence of the Lambs", 1991).ref == "274"
    local = TMDBBackend("k", language="de-DE", session=session).localize("274")
    assert local == {"title": "Das Schweigen der Lämmer", "poster": "https://image.tmdb.org/t/p/w342/de-DE.jpg"}
    assert "append_to_response" not in session.calls[-1][2]["params"]  # no watch providers


def test_tmdb_v4_token_uses_bearer_header():
    session = FakeSession(tmdb_handler)
    TMDBBackend("eyJhbGciOi.token", session=session).lookup("The Silence of the Lambs", 1991)
    assert session.headers["Authorization"] == "Bearer eyJhbGciOi.token"
    assert "api_key" not in session.calls[0][2]["params"]


def test_tmdb_not_found():
    session = FakeSession(lambda m, u, k: FakeResponse({"results": []}))
    assert TMDBBackend("k", session=session).lookup("Nope", 2026).found is False


# ----------------------------------------------------------------- JustWatch

JW_RESPONSE = {
    "data": {
        "popularTitles": {
            "edges": [
                {
                    "node": {
                        "id": "tm1",
                        "objectType": "MOVIE",
                        "content": {
                            "title": "Heat",
                            "originalReleaseYear": 1995,
                            "runtime": 170,
                            "fullPath": "/de/film/heat",
                            "posterUrl": "/poster/123/s332/heat.jpg",
                        },
                        "offers": [
                            {
                                "monetizationType": "FLATRATE",
                                "presentationType": "HD",
                                "retailPriceValue": None,
                                "currency": "EUR",
                                "standardWebURL": "https://www.disneyplus.com/heat",
                                "package": {"clearName": "Disney Plus", "technicalName": "disneyplus", "icon": "/icon/1/s100/disneyplus.png"},
                            },
                            {
                                "monetizationType": "RENT",
                                "presentationType": "SD",
                                "retailPriceValue": 3.99,
                                "currency": "EUR",
                                "standardWebURL": "https://amazon.de/heat",
                                "package": {"clearName": "Amazon Video", "technicalName": "amazon", "icon": "/icon/2/s100/amazon.png"},
                            },
                            {
                                "monetizationType": "RENT",
                                "presentationType": "HD",
                                "retailPriceValue": 2.99,
                                "currency": "EUR",
                                "standardWebURL": "https://amazon.de/heat-hd",
                                "package": {"clearName": "Amazon Video", "technicalName": "amazon", "icon": "/icon/2/s100/amazon.png"},
                            },
                            {
                                "monetizationType": "CINEMA",
                                "package": {"clearName": "Kino"},
                            },
                        ],
                    }
                },
                {
                    "node": {
                        "id": "ts1",
                        "objectType": "SHOW",
                        "content": {"title": "Heat", "originalReleaseYear": 2020},
                        "offers": [],
                    }
                },
            ]
        }
    }
}


def test_justwatch_lookup_parses_offers_and_prices():
    session = FakeSession(lambda m, u, k: FakeResponse(JW_RESPONSE))
    result = JustWatchBackend(session=session).lookup("Heat", 1995)

    assert result.found and result.year == 1995
    assert result.link == "https://www.justwatch.com/de/film/heat"
    assert result.poster == "https://images.justwatch.com/poster/123/s332/heat.jpg"
    flat, rent = result.offers
    assert (flat.provider, flat.type, flat.price) == ("Disney Plus", "flatrate", None)
    # cheapest of the two Amazon rentals is kept
    assert (rent.provider, rent.type, rent.price, rent.quality) == ("Amazon Video", "rent", 2.99, "HD")
    assert rent.price_label() == "2,99 €"
    assert flat.logo == "https://images.justwatch.com/icon/1/s100/disneyplus.png"

    sent = session.calls[0][2]["json"]["variables"]
    assert sent["country"] == "DE"
    assert sent["searchTitlesFilter"]["searchQuery"] == "Heat"


def test_justwatch_asks_in_the_chosen_language_and_falls_back_to_english():
    def answer(method, url, kwargs):
        if kwargs["json"]["variables"]["language"] == "fa":
            return FakeResponse({"errors": [{"message": "unknown language"}]})
        return FakeResponse(JW_RESPONSE)

    session = FakeSession(answer)
    assert JustWatchBackend(language="fr", session=session).lookup("Heat", 1995).found
    assert session.calls[-1][2]["json"]["variables"]["language"] == "fr"

    assert JustWatchBackend(language="fa", session=session).lookup("Heat", 1995).found
    assert [c[2]["json"]["variables"]["language"] for c in session.calls[-2:]] == ["fa", "en"]


def test_justwatch_title_only_lookup():
    answers = {
        "GetSearchTitles": JW_RESPONSE,
        "GetTitleNode": {"data": {"node": {"content": {"title": "Heat (fr)", "posterUrl": "/poster/9/s332/heat.jpg"}}}},
    }
    session = FakeSession(lambda m, u, k: FakeResponse(answers[k["json"]["operationName"]]))
    backend = JustWatchBackend(language="fr", session=session)
    assert backend.lookup("Heat", 1995).ref == "tm1"
    assert backend.lookup("Heat", 1995).runtime == 170
    assert backend.localize("tm1") == {"title": "Heat (fr)", "poster": "https://images.justwatch.com/poster/9/s332/heat.jpg"}
    sent = session.calls[-1][2]["json"]
    assert "offers" not in sent["query"] and sent["variables"] == {"id": "tm1", "country": "DE", "language": "fr"}

    # if JustWatch refuses the query, the backend stops asking (lookups take over)
    answers["GetTitleNode"] = {"errors": [{"message": "Unknown type MovieOrShow"}]}
    for _ in range(2):
        try:
            backend.localize("tm1")
        except RuntimeError:
            pass
        else:
            raise AssertionError("expected RuntimeError")
    assert sum(c[2]["json"]["operationName"] == "GetTitleNode" for c in session.calls) == 2


def test_backend_language():
    from watchlist2streaming.backends import backend_language, make_backend

    assert backend_language("tmdb", "pt") == "pt-BR"
    assert backend_language("justwatch", "uk") == "uk"
    assert backend_language("justwatch", "xx") == "en"
    assert make_backend("justwatch", language="fr").language == "fr"


def test_justwatch_graphql_error_raises():
    session = FakeSession(lambda m, u, k: FakeResponse({"errors": [{"message": "boom"}]}))
    try:
        JustWatchBackend(session=session).lookup("Heat", 1995)
    except RuntimeError as exc:
        assert "boom" in str(exc)
    else:
        raise AssertionError("expected RuntimeError")
