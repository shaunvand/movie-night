"""Auto-watched check: runs on a copy of the ledger, never the real one.
Run: python -m pytest -q test_watched.py"""
import json
import picks


def _ids():
    return [i["id"] for r in picks.rows() for i in r["items"]]


def test_movie_past_90_percent_leaves_home_for_good():
    m = next(i for r in picks.rows() for i in r["items"] if i["kind"] == "movie" and i["id"] not in
             [c["id"] for c in picks.continuing()])
    picks.save_progress(m["id"], 0, 0, 50, 100)
    assert m["id"] in _ids()
    picks.save_progress(m["id"], 0, 0, 91, 100)
    assert m["id"] not in _ids()
    assert picks.ledger().execute("select action from seen where id=?", (m["id"],)).fetchone() == ("watched",)


def test_series_only_marked_after_last_episode_of_ended_show():
    picks.EPS_FILE.write_text(json.dumps({"tt0903747": [[1, 1, "a"], [5, 16, "z"]]}))   # Breaking Bad, ended 2013
    picks.save_progress("tt0903747", 1, 1, 95, 100)
    assert not picks.auto_watched("tt0903747", 1, 1, 95, 100)
    picks.save_progress("tt0903747", 5, 16, 95, 100)
    assert picks.ledger().execute("select 1 from seen where id='tt0903747'").fetchone()
