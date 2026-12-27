"""Watch later - starred titles get their own row under Continue watching and leave every
browse row and the hero. Runs on a copy of the ledger."""
import sqlite3
import home, picks


def _setup(tmp_path, monkeypatch):
    monkeypatch.setattr(picks, "LEDGER", tmp_path / "ledger.sqlite")
    with picks.ledger() as c:
        c.execute("delete from later")


def _movies(n=6):
    db = sqlite3.connect(picks.DB)
    ids = [r[0] for r in db.execute("select id from t where kind='movie' order by votes desc limit 200")]
    lg = picks.ledger()
    seen = {r[0] for r in lg.execute("select id from seen")} | {r[0] for r in lg.execute("select id from progress")}
    ids = [i for i in ids if i not in seen][:n]
    return [picks._item(*db.execute("select id, kind, title, year, end_year, genres, rating, votes from t where id=?", (i,)).fetchone()) for i in ids]


def test_star_moves_title_to_watch_later_row(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    m = _movies()
    star = m[1]["id"]
    assert picks.later_set(star) and picks.later_ids() == {star}
    later = picks.later_items()
    assert [i["id"] for i in later] == [star] and later[0]["later"] is True
    cont = [dict(m[5], s=0, e=0, pos=100, dur=1000)]
    h = home.assemble(cont, m[:4], [], [], m[:4], "Top 10", [], later=later, later_ids=picks.later_ids())
    keys = [r["key"] for r in h["rows"]]
    assert keys[:2] == ["continue", "watch_later"]
    assert h["rows"][1]["items"][0]["id"] == star and h["rows"][1]["items"][0]["later"] is True
    for r in h["rows"]:
        if r["key"] != "watch_later":
            assert star not in [i["id"] for i in r["items"]], r["key"]
    assert star not in [x["id"] for x in h["hero"]]


def test_unstar_and_watched_or_started_leave_the_row(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    a, b, c = (x["id"] for x in _movies(3))
    for t in (a, b, c):
        picks.later_set(t)
    picks.later_set(a, False)
    with picks.ledger() as lg:
        lg.execute("insert or replace into progress values (?,?,?,?,?,?)", (b, 0, 0, 300, 6000, "2026-11-28 10:00:00"))
    assert [i["id"] for i in picks.later_items()] == [c]   # a unstarred, b started (Continue watching has it)
    picks.mark(c, "watched")
    assert picks.later_items() == []


def test_no_later_no_row():
    h = home.assemble([], [], [], [], [], "Top 10", [])
    assert "watch_later" not in [r["key"] for r in h["rows"]]
