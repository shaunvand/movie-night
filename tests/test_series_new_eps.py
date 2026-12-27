"""Finished series + new episodes: runs on a copy of the ledger, never the real one.
Run: python -m pytest -q test_series_new_eps.py"""
import json, sqlite3
import home
import picks

BB = "tt0903747"   # Breaking Bad (ended): the last episode is also auto-marked watched


def _setup(tmp_path, monkeypatch, eps):
    monkeypatch.setattr(picks, "LEDGER", tmp_path / "ledger.sqlite")
    monkeypatch.setattr(picks, "EPS_FILE", tmp_path / "episodes.json")
    _eps(eps)
    with picks.ledger() as c:
        c.execute("delete from progress where id=?", (BB,)); c.execute("delete from seen where id=?", (BB,))
        c.execute("delete from series_done where id=?", (BB,))


def _eps(eps):
    picks.EPS_FILE.write_text(json.dumps({BB: [[s, e, ""] for s, e in eps]}))
    return json.loads(picks.EPS_FILE.read_text())


def _other_newer():
    """Another title watched after Breaking Bad, so 'top of the row' is a real test."""
    m = sqlite3.connect(picks.DB).execute("select id from t where kind='movie' order by votes desc limit 1").fetchone()[0]
    with picks.ledger() as c:
        c.execute("delete from seen where id=?", (m,))
        c.execute("insert or replace into progress values (?,?,?,?,?,?)", (m, 0, 0, 600, 6000, "2999-01-01 00:00:00"))
    return m


def test_finished_then_new_season_goes_to_top_then_finished_again(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, [(1, 1), (1, 2)])
    picks.save_progress(BB, 1, 1, 95, 100)
    eps = _eps([(1, 1), (1, 2)])
    assert [(c["s"], c["e"]) for c in picks.continuing(eps) if c["id"] == BB] == [(1, 2)]
    picks.save_progress(BB, 1, 2, 95, 100)   # last episode: finished
    assert BB not in [c["id"] for c in picks.continuing(eps)]
    fin = picks.finished_series(eps)
    assert fin and fin[0]["id"] == BB and fin[0]["badge"] == "✓ Watched all"
    other = _other_newer()
    assert picks.continuing(eps)[0]["id"] == other

    eps = _eps([(1, 1), (1, 2), (2, 1), (2, 2)])   # season 2 arrives
    top = picks.continuing(eps)[0]
    assert (top["id"], top["s"], top["e"], top["badge"], top["new_eps"]) == (BB, 2, 1, "New season S2", True)
    assert BB not in [f["id"] for f in picks.finished_series(eps)]
    h = home.assemble(picks.continuing(eps), [], [], [], [], "Top 10", [])
    assert h["rows"][0]["key"] == "new_episodes" and h["rows"][0]["items"][0]["badge"] == "New season S2"
    assert h["rows"][1]["key"] == "continue" and BB not in [i["id"] for i in h["rows"][1]["items"]]

    picks.save_progress(BB, 2, 1, 95, 100)
    picks.save_progress(BB, 2, 2, 95, 100)   # new season watched: finished again
    assert BB not in [c["id"] for c in picks.continuing(eps)]
    assert picks.ledger().execute("select s, e from series_done where id=?", (BB,)).fetchone() == (2, 2)
    assert picks.finished_series(eps)[0]["id"] == BB


def test_one_new_episode_badge_no_finished_row(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, [(1, 1)])
    picks.save_progress(BB, 1, 1, 95, 100)
    eps = _eps([(1, 1)])
    h = home.assemble([], [], [], [], [], "Top 10", [])
    assert "finished_series" not in [r["key"] for r in h["rows"]]   # no Finished row
    eps = _eps([(1, 1), (1, 2)])
    top = picks.continuing(eps)[0]
    assert (top["id"], top["badge"], top["s"], top["e"]) == (BB, "New episode", 1, 2)


def test_finished_series_is_watched_and_thumbed_up(tmp_path, monkeypatch):
    """the last episode watched -> marked watched (gone from rows) + thumbs up; a thumbs down stays."""
    _setup(tmp_path, monkeypatch, [(1, 1), (1, 2)])
    picks.save_progress(BB, 1, 1, 95, 100)
    assert not picks.ledger().execute("select 1 from seen where id=?", (BB,)).fetchone()
    picks.save_progress(BB, 1, 2, 95, 100)
    assert picks.ledger().execute("select action, liked from seen where id=?", (BB,)).fetchone() == ("watched", 1)
    eps = _eps([(1, 1), (1, 2), (1, 3)])          # a dripped episode arrives
    top = picks.continuing(eps)[0]
    assert (top["id"], top["badge"]) == (BB, "New episode")
    with picks.ledger() as c:
        c.execute("update seen set liked=-1 where id=?", (BB,))
    assert BB not in [c["id"] for c in picks.continuing(eps)]   # thumbs down: no headline


def test_backfill_marks_old_finished_series(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, [(1, 1)])
    with picks.ledger() as c:
        c.execute("insert or replace into series_done values (?,?,?,?)", (BB, 1, 1, "2026-11-01 00:00:00"))
    assert picks.finish_backfill(_eps([(1, 1)])) >= 1
    assert picks.ledger().execute("select action, liked from seen where id=?", (BB,)).fetchone() == ("watched", 1)
    assert picks.finish_backfill(_eps([(1, 1)])) == 0
