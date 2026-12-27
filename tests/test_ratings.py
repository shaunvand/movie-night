"""Watched + thumbs up / down and the new rows: runs on a copy of the ledger.
Run: python -m pytest -q test_ratings.py"""
import time
import picks


def _ids(rows):
    return [i["id"] for r in rows for i in r["items"]]


def test_rate_saves_rating_and_removes_title_from_every_row():
    rows = picks.rows()
    tid = next(i for i in _ids(rows) if _ids(rows).count(i) > 1)   # a title shown in two rows
    assert picks.rate(tid, 1)
    assert tid not in _ids(picks.rows())
    assert picks.ledger().execute("select action, liked from seen where id=?", (tid,)).fetchone() == ("watched", 1)


def test_thumbs_down_sinks_look_alikes_in_recommended():
    rec = lambda: next(r for r in picks.rows() if r["key"] == "recommended")["items"]
    before = rec()
    assert len(before) == picks.ROW_SIZE
    victim = before[0]
    picks.rate(victim["id"], -1)
    after = rec()
    assert victim["id"] not in [i["id"] for i in after]
    # nothing >= DROP_SIM close to the dislike is left, unless it is as close to a liked title
    import sqlite3, crew
    db = sqlite3.connect(picks.DB)
    prof = picks.profile(db)
    ids = [victim["id"]] + [i["id"] for i in after]
    rows = {r[0]: r for r in db.execute(f"select {picks.COLS}, mins from t where id in ({','.join('?' * len(ids))})", ids)}
    dirs = crew.directors(ids)
    bad = picks._feats(rows[victim["id"]], dirs)
    for i in after:
        f = picks._feats(rows[i["id"]], dirs)
        near_good = max([picks._sim(f, x[2]) for x in prof["liked"]] or [0])
        assert picks._sim(f, bad) < picks.DROP_SIM or near_good >= picks.DROP_SIM, i["title"]


def test_thumbs_up_lifts_its_genres():
    w0 = picks.taste()
    tid = picks.rows()[1]["items"][0]["id"]
    picks.rate(tid, 1)
    g = picks.title(tid) and picks.rated()[tid][0]
    assert all(picks.taste()[x] >= w0[x] + 3 for x in g)


def test_new_rows_present():
    keys = {r["key"]: r for r in picks.rows()}
    for k in ("recommended", "anime_series", "anime_movies", "anime_new", "mini", "docs"):
        assert keys[k]["items"], k
    assert "Attack on Titan" in [i["title"] for i in keys["anime_series"]["items"]] or \
        "Spirited Away" in [i["title"] for i in keys["anime_movies"]["items"]]
    assert not [i for i in keys["top_movies"]["items"] if "animation" in i["genres"]]


def test_halloween_rows_only_in_season():
    oct31 = time.strptime("2026-10-31", "%Y-%m-%d")
    jun1 = time.strptime("2026-06-01", "%Y-%m-%d")
    assert {r[0] for r in picks._seasonal(oct31)} >= {"hw_movies", "hw_top"}
    assert picks._seasonal(jun1) == []
