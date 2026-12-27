"""Directors per title for Movie Night taste matching.

python crew.py refresh  -> state/crew.sqlite (table crew: id, directors 'nm1,nm2'; table names: id, name)
Free IMDb datasets title.crew + name.basics, only for titles in picks.sqlite. Kept apart from picks.sqlite so a
picks refresh never drops it; the daily MovieNightRefresh runs it after picks.
"""
import csv, gzip, io, sqlite3, sys, urllib.request
from pathlib import Path

HERE = Path(__file__).parent
DB = HERE / "state" / "crew.sqlite"
PICKS = HERE / "state" / "picks.sqlite"
IMDB = "https://datasets.imdbws.com/"


def _rows(name):
    with urllib.request.urlopen(IMDB + name, timeout=600) as r:
        f = io.TextIOWrapper(gzip.GzipFile(fileobj=r), encoding="utf-8")
        rd = csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE)
        next(rd)
        yield from rd


def refresh():
    ids = {r[0] for r in sqlite3.connect(PICKS).execute("select id from t")}
    crew = [(r[0], r[1]) for r in _rows("title.crew.tsv.gz") if r[0] in ids and r[1] != r"\N"]
    people = {d for _, ds in crew for d in ds.split(",")}
    names = [(r[0], r[1]) for r in _rows("name.basics.tsv.gz") if r[0] in people]
    tmp = DB.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    c = sqlite3.connect(tmp)
    c.execute("create table crew(id text primary key, directors text)")
    c.execute("create table names(id text primary key, name text)")
    c.executemany("insert into crew values (?,?)", crew)
    c.executemany("insert into names values (?,?)", names)
    c.commit(); c.close()
    tmp.replace(DB)
    return f"crew: {len(crew)} titles, {len(names)} directors"


def directors(tids):
    """{title id: [director id, ...]} for the given ids (empty when crew.sqlite is missing)."""
    if not DB.exists() or not tids:
        return {}
    c = sqlite3.connect(DB)
    out = {}
    tids = list(tids)
    for i in range(0, len(tids), 900):
        chunk = tids[i:i + 900]
        for tid, ds in c.execute(f"select id, directors from crew where id in ({','.join('?' * len(chunk))})", chunk):
            out[tid] = ds.split(",")
    return out


def name(nid):
    if not DB.exists():
        return ""
    r = sqlite3.connect(DB).execute("select name from names where id=?", (nid,)).fetchone()
    return r[0] if r else ""


if __name__ == "__main__":
    print(refresh() if sys.argv[1:] == ["refresh"] else __doc__)
