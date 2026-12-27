"""/api/home builder and recommender. No network: the library is faked."""
import random, sqlite3
import pytest
import home, picks, provider

CONTRACT = set(home.ITEM_KEYS)


def _old_sim(a, b):
    keys = a.keys() | b.keys()
    den = sum(max(a.get(k, 0), b.get(k, 0)) for k in keys)
    return sum(min(a.get(k, 0), b.get(k, 0)) for k in keys) / den if den else 0.0


def test_fast_sim_equals_old_formula():
    rnd = random.Random(1)
    keys = [f"k{i}" for i in range(12)]
    for _ in range(300):
        a = {k: rnd.choice([0.3, 0.4, 1.0, 2.5]) for k in rnd.sample(keys, rnd.randint(0, 8))}
        b = {k: rnd.choice([0.3, 0.4, 1.0, 2.5]) for k in rnd.sample(keys, rnd.randint(0, 8))}
        assert abs(picks._sim(a, b) - _old_sim(a, b)) < 1e-9
        assert abs(picks._sim(a, b, sum(a.values()), sum(b.values())) - _old_sim(a, b)) < 1e-9


def _it(tid, **k):
    return {"id": tid, "kind": "movie", "title": tid, "year": 2020, "end_year": None, "genres": ["drama"],
            "rating": 7.5, "votes": 10000, "score": 7.5, **k}


def test_assemble_row_order_kinds_and_contract_keys():
    rows = [{"key": "recommended", "label": "Recommended for you", "items": [_it("tt1"), _it("tt2")]},
            {"key": "top_movies", "label": "Top rated movies", "items": [_it("tt3")]},
            {"key": "empty", "label": "Empty", "items": []}]
    cont = [dict(_it("tt9", kind="series"), s=2, e=5, pos=600, dur=2400)]
    because = [{"key": "because_tt7", "label": "Because you liked X", "items": [_it("tt8")]}]
    top = [_it(f"tt10{i}") for i in range(12)]
    h = home.assemble(cont, [_it("tt4")], [_it("tt5", kind="series")], rows, top, "Top 10 for you",
                      because, now=123, new=[_it("tt6")])
    assert [r["key"] for r in h["rows"]] == ["continue", "new_in_library", "latest_movies", "latest_series",
                                            "recommended", "top10", "because_tt7", "top_movies"]
    kinds = {r["key"]: r["kind"] for r in h["rows"]}
    assert kinds["continue"] == "continue" and kinds["top10"] == "top10" and kinds["recommended"] == "normal"
    t10 = next(r for r in h["rows"] if r["key"] == "top10")["items"]
    assert [x["rank"] for x in t10] == list(range(1, 11))
    c = h["rows"][0]["items"][0]
    assert c["progress"] == 0.25 and (c["s"], c["e"]) == (2, 5)
    for it in [x for r in h["rows"] for x in r["items"]] + h["hero"]:
        assert CONTRACT <= set(it), set(CONTRACT) - set(it)
        assert it["poster"] == f"/img?id={it['id']}&t=poster" and it["backdrop"] is None and it["logo"] is None
    assert h["generated"] == 123 and 1 <= len(h["hero"]) <= home.HERO_MAX
    assert h["hero"][0]["id"] == "tt9"   # where you left off comes first


def test_hero_prefers_titles_with_a_backdrop():
    class D(home.Deco):
        def backdrop(self, tid):
            return tid == "tt2"
    rows = [{"key": "recommended", "label": "R", "items": [_it("tt1"), _it("tt2")]}]
    h = home.assemble([], [], [], rows, [], "Top 10", [], deco=D())
    assert h["hero"][0]["id"] == "tt2" and h["hero"][0]["backdrop"] == "/img?id=tt2&t=backdrop"


@pytest.fixture
def fake_library(monkeypatch):
    """Every other title is in the library; the newest additions are well-known IMDb ids."""
    monkeypatch.setattr(picks, "AVAIL", lambda tid: int(tid[2:]) % 2 == 0)
    db = sqlite3.connect(picks.DB)
    pop = [r[0] for r in db.execute("select id from t where rating >= 7 order by votes desc limit 400") if int(r[0][2:]) % 2 == 0]
    monkeypatch.setattr(provider, "newest", lambda: pop[:20])
    monkeypatch.setattr(home, "_eps", lambda: {})
    return pop


def test_build_shows_only_library_titles(fake_library):
    h = home.build()
    keys = [r["key"] for r in h["rows"]]
    assert {"new_in_library", "latest_movies", "genres", "recommended", "top10"} <= set(keys)
    for r in h["rows"]:
        assert len(r["items"]) <= picks.ROW_SIZE
        if r["kind"] == "genres":
            assert all(it["id"].startswith("genre:") for it in r["items"])
            continue
        assert all(int(it["id"][2:]) % 2 == 0 for it in r["items"]), r["key"]
    new = [x["id"] for x in next(r for r in h["rows"] if r["key"] == "new_in_library")["items"]]
    assert new and new == [t for t in fake_library[:20] if t in new]   # the provider's own order


def test_because_rows_follow_thumbs_up(fake_library):
    db = sqlite3.connect(picks.DB)
    tid = db.execute("select id from t where title='The Dark Knight' and kind='movie'").fetchone()[0]
    picks.rate(tid, 1)
    bec = [r for r in home.build()["rows"] if r["key"].startswith("because_")]
    assert bec and bec[0]["label"] == "Because you liked The Dark Knight"
    assert len(bec[0]["items"]) >= 6 and tid not in [x["id"] for x in bec[0]["items"]]


def test_similar_hook_lifts_more_like_this(monkeypatch):
    seed = sqlite3.connect(picks.DB).execute("select id from t where title='The Dark Knight' and kind='movie'").fetchone()[0]
    picks.rate(seed, 1)
    rec = lambda: [i["id"] for i in picks.rows()[0]["items"]]
    before = rec()
    db = sqlite3.connect(picks.DB)
    liked = {r[0] for r in picks.ledger().execute("select id from seen where liked=1")}
    target = next(r[0] for r in db.execute("select id from t where rating >= 7.6 and votes between 20000 and 60000"
                                           " and regions >= 10 and year < 2020 and genres like '%drama%' order by votes desc")
                  if r[0] not in before)
    monkeypatch.setattr(picks, "SIMILAR", lambda ids: {target: 30.0} if set(ids) & liked else {})
    assert target in rec()


def test_drop_removes_title_everywhere_and_closes_top10_ranks():
    rows = [{"key": "recommended", "label": "R", "items": [_it("tt1"), _it("tt2")]},
            {"key": "solo", "label": "S", "items": [_it("tt1")]}]
    top = [_it(f"tt{i}") for i in (1, 5, 6)]
    h = home.assemble([], [_it("tt1")], [], rows, top, "Top 10", [], now=1)
    home.drop(h, "tt1")
    ids = [i["id"] for r in h["rows"] for i in r["items"]] + [x["id"] for x in h["hero"]]
    assert "tt1" not in ids and "solo" not in [r["key"] for r in h["rows"]]
    assert [i["rank"] for i in next(r for r in h["rows"] if r["key"] == "top10")["items"]] == [1, 2]


def test_genre_page_only_library_highest_rated_first(fake_library):
    tiles = home.genre_tiles()
    assert tiles and all(t["badge"] for t in tiles)
    g = tiles[0]["genre"]
    p = home.genre_page(g)
    for kind in ("movies", "series"):
        its = p[kind]
        assert all(int(i["id"][2:]) % 2 == 0 and g in i["genres"] for i in its)
        key = [(-(i["rating"] or 0), -(i["votes"] or 0)) for i in its]   # standing rule: rating desc, votes tie-break
        assert key == sorted(key)
    assert home.genre_page("not-a-genre")["movies"] == []


def test_under_six_on_imdb_listed_nowhere_but_continue():
    """no title under 6.0 in any row or the hero; Continue keeps started titles."""
    low, ok, unk = _it("tt1"), _it("tt2"), _it("tt3")
    low["rating"], ok["rating"], unk["rating"] = 5.9, 6.0, None
    cont = [dict(_it("tt9"), rating=4.0, pos=10, dur=100)]
    h = home.assemble(cont, [low, ok, unk], [], [], [low, ok], "Top 10", [], now=1, new=[low])
    ids = {r["key"]: [i["id"] for i in r["items"]] for r in h["rows"]}
    assert ids["latest_movies"] == ["tt2", "tt3"] and ids["top10"] == ["tt2"] and "new_in_library" not in ids
    assert ids["continue"] == ["tt9"]
    assert "tt1" not in [i["id"] for i in h["hero"]]
    assert "rating >= 6.0" in picks.NOT_SHOWS


def test_stream_page_only_that_service(monkeypatch, tmp_path):
    """a streaming-service page lists only titles whose studio key is that service."""
    import studio
    monkeypatch.setattr(studio, "load", lambda: {"tt1": "netflix", "tt2": "hbo", "tt3": "netflix"})
    rows = [("tt1", "movie", "A", 2024, None, "drama", 7.0, 100), ("tt2", "series", "B", 2024, None, "drama", 8.0, 100),
            ("tt3", "series", "C", 2023, None, "drama", 6.5, 50), ("tt4", "movie", "D", 2024, None, "drama", 9.0, 100)]
    hits = home._stream_hits("netflix", rows)
    assert [r[0] for r in hits] == ["tt1", "tt3"]
    assert home._stream_hits("hbo", rows)[0][0] == "tt2"
