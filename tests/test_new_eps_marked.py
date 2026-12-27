"""a series marked watched (no progress needed) comes back in New episodes when later episodes
have aired; Dismiss and thumbs down hide it. Runs on a copy of the ledger."""
import picks

BB = "tt0903747"


def _setup(tmp_path, monkeypatch, at="2026-11-10 12:00:00"):
    monkeypatch.setattr(picks, "LEDGER", tmp_path / "ledger.sqlite")
    monkeypatch.setattr(picks, "EPS_FILE", tmp_path / "episodes.json")
    with picks.ledger() as c:
        for t in ("progress", "series_done", "dismissed"):
            c.execute(f"delete from {t} where id=?", (BB,))
        c.execute("delete from seen where id=?", (BB,))
        c.execute("insert into seen(id,kind,title,genres,action,at,liked) values (?,?,?,?,?,?,?)",
                  (BB, "series", "Breaking Bad", "Drama", "watched", at, 1))


EPS = {BB: [[1, 1, "a", "2026-11-01"], [1, 2, "b", "2026-11-08"], [1, 3, "c", "2026-11-15"], [1, 4, "d", "2026-11-22"],
            [1, 5, "future", "2999-01-01"]]}


def test_watched_without_progress_returns_with_later_episodes(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    assert picks.base_backfill(EPS) == 1
    assert picks.ledger().execute("select s, e from series_done where id=?", (BB,)).fetchone() == (1, 2)   # aired by 2026-11-10
    top = [c for c in picks.continuing(EPS) if c["id"] == BB]
    assert len(top) == 1 and (top[0]["s"], top[0]["e"], top[0]["badge"], top[0]["new_eps"]) == (1, 3, "2 new episodes", True)   # future ep ignored


def test_no_dates_waits(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    assert picks.base_backfill({BB: [[1, 1, "a"], [1, 2, "b"]]}) == 0
    assert not [c for c in picks.continuing({BB: [[1, 1, "a"], [1, 2, "b"]]}) if c["id"] == BB]


def test_dismiss_and_thumbs_down_hide_it(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    picks.base_backfill(EPS)
    assert BB in [c["id"] for c in picks.continuing(EPS)]
    picks.dismiss(BB)
    assert BB not in [c["id"] for c in picks.continuing(EPS)]
    with picks.ledger() as c:
        c.execute("delete from dismissed")
    assert BB in [c["id"] for c in picks.continuing(EPS)]
    with picks.ledger() as c:
        c.execute("update seen set liked=-1 where id=?", (BB,))
    assert BB not in [c["id"] for c in picks.continuing(EPS)]


def test_watching_the_new_episodes_moves_the_baseline(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    picks.base_backfill(EPS)
    with picks.ledger() as c:
        c.execute("insert or replace into progress values (?,?,?,?,?,?)", (BB, 1, 3, 98, 100, "2026-11-23 10:00:00"))
    top = [c for c in picks.continuing(EPS) if c["id"] == BB][0]
    assert (top["s"], top["e"], top["badge"]) == (1, 4, "New episode")
    with picks.ledger() as c:
        c.execute("insert or replace into progress values (?,?,?,?,?,?)", (BB, 1, 4, 98, 100, "2026-11-23 11:00:00"))
    assert BB not in [c["id"] for c in picks.continuing(EPS)]


def test_half_watched_new_episode_resumes(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    picks.base_backfill(EPS)
    with picks.ledger() as c:
        c.execute("insert or replace into progress values (?,?,?,?,?,?)", (BB, 1, 3, 40, 100, "2026-11-23 10:00:00"))
    top = [c for c in picks.continuing(EPS) if c["id"] == BB][0]
    assert (top["s"], top["e"], top["pos"], top["dur"]) == (1, 3, 40, 100)


def test_ended_series_not_rechecked():
    assert picks._ongoing("tt0903747") is False   # Breaking Bad: IMDb end year 2013
