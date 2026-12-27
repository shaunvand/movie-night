"""Movie Night home screen data: IMDb movies + series, rows, and the 'seen' ledger.

python picks.py refresh      re-download the free IMDb datasets into state/picks.sqlite (daily task MovieNightRefresh)
python picks.py rows         print the current rows (debug)
Ledger: state/ledger.sqlite, table seen (imdb id, kind, genres, action, at, liked). A seen title never shows again in any
row; liked = 1 / -1 from the thumbs up / down prompt after "Watched" (rate()). Ratings and watched genres drive
"Recommended for you" and weight the score rows. Rows also cover anime, Halloween / Christmas / Valentine's (in season only),
limited series, mind-benders, crime, comedy, short films and documentaries.
"""
import csv, gzip, io, json, re, sqlite3, sys, threading, time, urllib.request
from collections import Counter
from pathlib import Path

import config

HERE = Path(__file__).parent
STATE = HERE / "state"
DB = STATE / "picks.sqlite"
LEDGER = STATE / "ledger.sqlite"   # the default viewer
# More viewers, each with an own ledger = own history, thumbs and taste. Set per thread. From config "profiles".
USERS = config.PROFILES
_user = threading.local()


def set_user(name=None):
    """Use this viewer's ledger in the current thread (None or an unknown name = the default viewer)."""
    _user.name = name if name in USERS else None


def user():
    return getattr(_user, "name", None)


def ledger_path():
    u = user()
    return STATE / "profiles" / u / "ledger.sqlite" if u else LEDGER
IMDB = "https://datasets.imdbws.com/"
KINDS = {"movie": "movie", "tvSeries": "series", "tvMiniSeries": "series"}
ROW_SIZE = 30
# Library filter: with AVAIL set (provider.status), a row only shows titles your library has. AVAIL None = no filter:
# every IMDb title is browsable (config browse_all).
AVAIL = None
# Hooks the server sets: EXTRA(tid) -> {"c:<name>": w} top-billed cast from
# the metadata cache (a separate small bonus, kept OUT of the similarity so the 0.72 dislike-drop is not skewed by which
# titles happen to have metadata); SIMILAR(liked ids) -> {imdb id: weight} from IMDb "more like this" of liked titles.
EXTRA = None
SIMILAR = None


def in_library(it):
    return True if AVAIL is None else AVAIL(it["id"]) is True


def _fill(items, n=ROW_SIZE):
    """First n items the library has."""
    out = []
    for it in items:
        if len(out) >= n:
            break
        if in_library(it):
            out.append(it)
    return out


def _rows(name):
    with urllib.request.urlopen(IMDB + name, timeout=600) as r:
        f = io.TextIOWrapper(gzip.GzipFile(fileobj=r), encoding="utf-8")
        rd = csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE)
        next(rd)
        yield from rd


_ROMAJI = re.compile(r"^(?:(?:ch|sh|ts|[kgsztdnhbpmyrwfj])?y?[aiueoâîûêôāīūēō]|n)+$")


def _romaji(text):
    """Share of words that read as Japanese romaji ('Shingeki no kyojin' = 1.0, 'Toy Story' = 0)."""
    words = [re.sub(r"kk|tt|pp|ss|tch", lambda m: "ch" if m.group() == "tch" else m.group()[0], w)
             for w in re.findall(r"[^\W\d_]+", text.lower())]
    return sum(bool(_ROMAJI.match(w)) for w in words) / len(words) if words else 0


def is_anime(primary, original, jp_titles):
    """Animated + made in Japan, from IMDb data only (it has no country field): the original title reads as romaji
    ('Shingeki no kyojin'). Same-name titles (Naruto) count when the original is pure romaji and the Japanese release
    title has it next to Japanese script ('NARUTO -ナルト-'). Toy Story / Frozen / Zootopia / Ne Zha don't."""
    if not jp_titles:
        return False
    if original.lower() != primary.lower():
        return _romaji(original) >= 0.75
    return _romaji(original) == 1 and any(original.lower() in t.lower() and re.search("[ぁ-ヿ一-鿿]", t)
                                          for t in jp_titles)


ORIGIN_FILE = STATE / "anim_origin.json"   # {imdb id: [country codes]} of animated titles


def anim_origin(fetch=False, limit=4000):
    """Countries of origin of animated titles (IMDb GraphQL, free). fetch=True asks IMDb for the ones not cached yet
    (25 per call); the home build only reads the cache."""
    try:
        cache = json.loads(ORIGIN_FILE.read_text())
    except Exception:
        cache = {}
    if not fetch or not DB.exists():
        return cache
    import meta
    ids = [r[0] for r in sqlite3.connect(DB).execute(
        "select id from t where genres like '%animation%' and votes >= 3000 order by votes desc limit ?", (limit,))
        if r[0] not in cache]
    for i in range(0, len(ids), 25):
        part = ids[i:i + 25]
        try:
            got = meta._gql(part, "countriesOfOrigin{countries{id}}")
        except Exception:
            time.sleep(5)
            continue
        for t in part:
            v = got.get(t)
            if v is not None:
                cache[t] = [c["id"] for c in ((v.get("countriesOfOrigin") or {}).get("countries") or [])]
        tmp = ORIGIN_FILE.with_suffix(".tmp"); tmp.write_text(json.dumps(cache)); tmp.replace(ORIGIN_FILE)
        time.sleep(0.5)
    return cache


def jp_anim_sql(cache=None):
    """SQL list of animated titles made in Japan (for the {jp} placeholder in ROWS)."""
    cache = anim_origin() if cache is None else cache
    ids = sorted(t for t, cs in cache.items() if "JP" in cs and re.fullmatch(r"tt\d+", t))
    return ",".join(f"'{t}'" for t in ids) or "''"


def refresh():
    STATE.mkdir(exist_ok=True)
    ratings = {r[0]: (float(r[1]), int(r[2])) for r in _rows("title.ratings.tsv.gz") if int(r[2]) >= 3000}
    tmp = DB.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    c = sqlite3.connect(tmp)
    c.execute("create table t(id text primary key, kind text, title text, year int, end_year int, mins int,"
              " genres text, rating real, votes int, regions int default 0, sub text, anime int default 0)")
    batch, orig = [], {}
    for r in _rows("title.basics.tsv.gz"):
        kind = KINDS.get(r[1])
        if not kind or r[4] == "1" or r[0] not in ratings or not r[5].isdigit():
            continue
        rt, v = ratings[r[0]]
        batch.append((r[0], kind, r[2], int(r[5]), int(r[6]) if r[6].isdigit() else None,
                      int(r[7]) if r[7].isdigit() else None, r[8].lower().replace("\\n", ""), rt, v, r[1]))
        if "Animation" in r[8]:
            orig[r[0]] = (r[2], r[3])
    c.executemany("insert into t(id,kind,title,year,end_year,mins,genres,rating,votes,sub)"
                  " values (?,?,?,?,?,?,?,?,?,?)", batch)
    ids = {b[0] for b in batch}
    regions, jp = {}, {}   # regions: released in many countries = known worldwide, not a local vote push
    for r in _rows("title.akas.tsv.gz"):
        if r[0] in ids and r[3] != r"\N":
            regions.setdefault(r[0], set()).add(r[3])
            if r[3] == "JP" and r[0] in orig:
                jp.setdefault(r[0], []).append(r[2])
    anime = {i for i, (primary, original) in orig.items() if is_anime(primary, original, jp.get(i, []))}
    c.executemany("update t set regions=? where id=?", [(len(v), i) for i, v in regions.items()])
    c.executemany("update t set anime=1 where id=?", [(i,) for i in anime])
    c.execute("create index ix on t(kind, rating)")
    schema = c.execute("select sql from sqlite_master where name='t'").fetchone()[0]
    c.commit(); c.close()
    try:
        tmp.replace(DB)
    except PermissionError:   # Windows: the TV server holds picks.sqlite open, so swap the table in place instead
        d = sqlite3.connect(DB)
        d.execute("attach ? as n", (str(tmp),))
        with d:
            d.execute("drop table if exists t")
            d.execute(schema)
            d.execute("insert into t select * from n.t")
            d.execute("create index if not exists ix on t(kind, rating)")
        d.execute("detach n"); d.close()
        tmp.unlink(missing_ok=True)
    try:   # countries of origin for new animated titles (Anime / Animation rows)
        anim_origin(fetch=True)
    except Exception:
        pass
    add_library(sqlite3.connect(DB))
    return (f"IMDb refreshed: {sum(b[1] == 'movie' for b in batch)} movies, {sum(b[1] == 'series' for b in batch)} series,"
            f" {len(anime)} anime")


def add_library(db):
    """Library titles that are missing from the IMDb table (under the vote floor, shorts...) get a row of their own."""
    import provider
    with db:
        db.executemany("insert or ignore into t(id, kind, title, year, mins, genres, rating, votes) values (?,?,?,?,?,?,?,?)",
                       provider.title_rows())


def ledger():
    p = ledger_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(p)
    c.execute("create table if not exists seen(id text primary key, kind text, title text, genres text,"
              " action text, at text)")
    c.execute("create table if not exists plays(id text, title text, at text)")
    c.execute("create table if not exists progress(id text, s int, e int, pos real, dur real, at text,"
              " primary key(id, s, e))")
    # series_done: the last episode that existed when the viewer finished a series. Anything the library adds after it
    # is a new episode / season, which brings the series back to the top of Continue watching.
    c.execute("create table if not exists series_done(id text primary key, s int, e int, at text)")
    # dismissed: series whose "New episodes" tile the viewer dismissed - never shown there again
    c.execute("create table if not exists dismissed(id text primary key, at text)")
    # later: the viewer's Watch later list - shown in its own row, kept out of every browse row
    c.execute("create table if not exists later(id text primary key, at text)")
    if "liked" not in [r[1] for r in c.execute("pragma table_info(seen)")]:
        c.execute("alter table seen add column liked int")   # 1 = thumbs up, -1 = thumbs down, null = not rated
    return c


def save_progress(tid, s, e, pos, dur):
    with ledger() as c:
        c.execute("insert or replace into progress values (?,?,?,?,?,?)",
                  (tid, s or 0, e or 0, pos, dur, time.strftime("%Y-%m-%d %H:%M:%S")))
    series_check(tid, s or 0, e or 0, pos, dur)
    auto_watched(tid, s or 0, e or 0, pos, dur)


def _all_eps():
    try:
        return json.loads(EPS_FILE.read_text())
    except Exception:
        return {}


def series_check(tid, s, e, pos, dur, eps=None):
    """Record a series as finished when its last available episode is watched (past DONE). Returns True if recorded."""
    if not dur or pos / dur < DONE:
        return False
    eps = eps if eps is not None else [tuple(x[:2]) for x in _all_eps().get(tid, [])]
    if not eps or (s, e) != eps[-1]:
        return False
    with ledger() as c:
        if c.execute("select 1 from series_done where id=? and s=? and e=?", (tid, s, e)).fetchone():
            return False
        c.execute("insert or replace into series_done values (?,?,?,?)", (tid, s, e, time.strftime("%Y-%m-%d %H:%M:%S")))
    finish_series(tid)
    return True


def finish_series(tid):
    """a series watched to its last available episode is marked watched (gone from
    every row until new episodes come) and gets a thumbs up for the algorithm, unless the viewer already rated it."""
    if not mark(tid, "watched"):
        return False
    with ledger() as c:
        c.execute("update seen set liked=1 where id=? and liked is null", (tid,))
    return True


def finish_backfill(episodes=None):
    """Apply finish_series to series finished before 2026-11-05 that are still finished (no newer episode)."""
    episodes = episodes if episodes is not None else _all_eps()
    lg = ledger()
    seen = {r[0] for r in lg.execute("select id from seen where action='watched'")}
    n = 0
    for tid, s, e in lg.execute("select id, s, e from series_done").fetchall():
        eps = [tuple(x[:2]) for x in episodes.get(tid, [])]
        if tid not in seen and (not eps or eps[-1] == (s, e)) and finish_series(tid):
            n += 1
    return n


def series_to_check(days=120, limit=100):
    """Series to re-check for new episodes: every finished one, series played in the last `days`, and
    every series the viewer marked watched without a thumbs down whose IMDb run has not ended."""
    lg = ledger()
    ids = [r[0] for r in lg.execute("select id from series_done order by at desc")]
    ids += [r[0] for r in lg.execute("select id from progress where (s > 0 or e > 0) and at > datetime('now', ?)"
                                     " group by id order by max(at) desc", (f"-{days} days",))]
    ids += [r[0] for r in lg.execute("select id from seen where kind='series' and action='watched'"
                                     " and coalesce(liked, 0) != -1 order by at desc")
            if _ongoing(r[0])]
    return list(dict.fromkeys(ids))[:limit]


def _ongoing(tid):
    """False for a series IMDb lists as ended (end year set, before this year): it cannot get new episodes."""
    try:
        r = sqlite3.connect(DB).execute("select end_year from t where id=?", (tid,)).fetchone()
    except Exception:
        return True
    return not r or not r[0] or int(r[0]) >= time.localtime().tm_year


def aired(eps_full, today=None):
    """[(s, e), ...] of the episodes that have aired (air date today or earlier; no date counts as aired).
    eps_full = [[s, e, name, 'YYYY-MM-DD'], ...] as saved from the provider."""
    today = today or time.strftime("%Y-%m-%d")
    return sorted({(x[0], x[1]) for x in eps_full if len(x) < 4 or not x[3] or x[3] <= today})


def base_backfill(episodes=None):
    """every series marked watched (no thumbs down) gets a baseline = the last episode that had
    aired on the day it was marked (series_done row), so episodes aired AFTER that come back as 'New episodes'. Needs air
    dates in the episode list; a series whose list has none yet waits for the next check. Returns rows written."""
    episodes = episodes if episodes is not None else _all_eps()
    lg = ledger()
    have = {r[0] for r in lg.execute("select id from series_done")}
    n = 0
    for tid, at in lg.execute("select id, at from seen where kind='series' and action='watched'"
                              " and coalesce(liked, 0) != -1").fetchall():
        full = episodes.get(tid) or []
        if tid in have or not any(len(x) > 3 and x[3] for x in full):
            continue
        ref = (at or "")[:10]
        before = sorted((x[0], x[1]) for x in full if len(x) < 4 or not x[3] or x[3] <= ref)
        s, e = before[-1] if before else (0, 0)
        with ledger() as c:
            c.execute("insert or ignore into series_done values (?,?,?,?)", (tid, s, e, time.strftime("%Y-%m-%d %H:%M:%S")))
        n += 1
    return n


def later_set(tid, on=True):
    """Add a title to Watch later (on) or take it off. Returns True if the title exists."""
    if on and not sqlite3.connect(DB).execute("select 1 from t where id=?", (tid,)).fetchone():
        return False
    with ledger() as c:
        if on:
            c.execute("insert or replace into later values (?,?)", (tid, time.strftime("%Y-%m-%d %H:%M:%S")))
        else:
            c.execute("delete from later where id=?", (tid,))
    return True


def later_ids():
    """Every id on the Watch later list (also the ones already started or watched)."""
    return {r[0] for r in ledger().execute("select id from later")}


def later_items():
    """Watch later row, newest first. A title leaves it once it is watched or started (Continue watching has it then)."""
    if not DB.exists():
        return []
    lg = ledger()
    seen = {r[0] for r in lg.execute("select id from seen")}
    started = {r[0] for r in lg.execute("select id from progress where pos >= 30")}
    db = sqlite3.connect(DB)
    out = []
    for (tid,) in lg.execute("select id from later order by at desc"):
        if tid in seen or tid in started:
            continue
        r = db.execute("select id, kind, title, year, end_year, genres, rating, votes from t where id=?", (tid,)).fetchone()
        if r:
            it = _item(*r, score=r[6] or 0)
            it["later"] = True
            out.append(it)
    return out


def dismiss(tid):
    """Hide a series' 'New episodes' tile for good."""
    with ledger() as c:
        c.execute("insert or replace into dismissed values (?,?)", (tid, time.strftime("%Y-%m-%d %H:%M:%S")))
    return True


def new_episodes(episodes=None, skip=(), today=None):
    """series the viewer marked watched (or finished) that have aired episodes after the last one they have seen.
    Last seen = the baseline in series_done (last episode aired when he marked it) or the furthest episode he finished
    in the app, whichever is later. One tile per series, resuming at the first new episode. Thumbs down and Dismiss hide it."""
    if not DB.exists():
        return []
    episodes = episodes or {}
    lg = ledger()
    off = {r[0] for r in lg.execute("select id from seen where liked=-1")} | {r[0] for r in lg.execute("select id from dismissed")}
    base = {r[0]: (r[1], r[2]) for r in lg.execute("select id, s, e from series_done")}
    watched = {r[0] for r in lg.execute("select id from seen where kind='series' and action='watched'")}
    done_ep = {}
    for tid, s, e, pos, dur in lg.execute("select id, s, e, pos, dur from progress where s > 0 or e > 0"):
        if dur and pos / dur >= DONE:
            done_ep[tid] = max(done_ep.get(tid, (0, 0)), (s, e))
    db = sqlite3.connect(DB)
    out = []
    for tid in watched:
        if tid in off or tid in skip or tid not in base:
            continue
        eps = aired(episodes.get(tid, []), today)
        last = max(base[tid], done_ep.get(tid, (0, 0)))
        new = [x for x in eps if x > last]
        if not new:
            continue
        r = db.execute("select id, kind, title, year, end_year, genres, rating, votes from t where id=?", (tid,)).fetchone()
        if not r:
            continue
        s, e = new[0]
        p = position(tid, s, e)
        pos, dur = (p[0], p[1]) if p and p[1] and p[0] / p[1] < DONE else (0, 0)
        n = len(new)
        badge = f"New season S{s}" if s > last[0] else ("New episode" if n == 1 else f"{n} new episodes")
        tid, k, ti, y, ey, g, rt, v = r
        dates = {(x[0], x[1]): (x[3] if len(x) > 3 else "") for x in episodes.get(tid, [])}
        out.append(({"id": tid, "kind": k, "title": ti, "year": y, "end_year": ey, "genres": [x for x in (g or "").split(",") if x],
                     "rating": rt, "votes": v, "s": s, "e": e, "pos": pos, "dur": dur, "badge": badge, "new_eps": True},
                    max([dates.get(x, "") for x in new] or [""])))
    out.sort(key=lambda x: x[1], reverse=True)   # the show that aired most recently first
    return [i for i, _ in out]


def finished_series(episodes=None):
    """Series watched to the last available episode, newest first, each with badge 'Watched all'."""
    if not DB.exists():
        return []
    episodes = episodes if episodes is not None else _all_eps()
    db = sqlite3.connect(DB)
    out = []
    for tid, s, e in ledger().execute("select id, s, e from series_done order by at desc").fetchall():
        eps = [tuple(x[:2]) for x in episodes.get(tid, [])]
        if eps and eps[-1] != (s, e):
            continue   # new episodes since: it is back in Continue watching
        r = db.execute("select id, kind, title, year, end_year, genres, rating, votes from t where id=?", (tid,)).fetchone()
        if r:
            tid, k, ti, y, ey, g, rt, v = r
            out.append({"id": tid, "kind": k, "title": ti, "year": y, "end_year": ey,
                        "genres": [x for x in (g or "").split(",") if x], "rating": rt, "votes": v,
                        "badge": "✓ Watched all", "finished": True})
    return out


WATCHED = 0.90   # auto 'watched': a movie played past 90% (credits) leaves every row for good
EPS_FILE = STATE / "episodes.json"   # episode lists the server saves from the provider: {imdb id: [[s, e, name, air date], ...]}


def auto_watched(tid, s, e, pos, dur):
    """Mark a title watched from playback progress. Movie: past 90%. Series: only when the last episode of an
    ENDED series (IMDb end year set) is past 90%; until then it stays in Continue Watching. Returns True if marked."""
    if not dur or pos / dur < WATCHED:
        return False
    t = sqlite3.connect(DB).execute("select kind, end_year from t where id=?", (tid,)).fetchone()
    if not t or ledger().execute("select 1 from seen where id=?", (tid,)).fetchone():
        return False
    kind, end_year = t
    if kind == "series":
        try:
            eps = [tuple(x[:2]) for x in json.loads(EPS_FILE.read_text()).get(tid, [])]
        except Exception:
            eps = []
        if not end_year or not eps or (s, e) != eps[-1]:
            return False
    return mark(tid, "watched")


def position(tid, s, e):
    """Saved (pos, dur) for one movie or episode, or None."""
    return ledger().execute("select pos, dur from progress where id=? and s=? and e=?", (tid, s or 0, e or 0)).fetchone()


def resume(tid):
    """Last (season, episode, position, duration) watched for a title, or None."""
    return ledger().execute("select s, e, pos, dur from progress where id=? order by at desc, s desc, e desc limit 1",
                            (tid,)).fetchone()


def mark(tid, action="seen"):
    t = sqlite3.connect(DB).execute("select id, kind, title, genres from t where id=?", (tid,)).fetchone()
    if not t:
        return False
    with ledger() as c:
        old = c.execute("select liked from seen where id=?", (tid,)).fetchone()
        c.execute("insert or replace into seen(id,kind,title,genres,action,at,liked) values (?,?,?,?,?,?,?)",
                  (*t, action, time.strftime("%Y-%m-%d %H:%M:%S"), old[0] if old else None))
    return True


def rate(tid, liked):
    """Thumbs up (1) or down (-1) after 'Watched': marks it watched (gone from every row) and keeps the rating."""
    if not mark(tid, "watched"):
        return False
    with ledger() as c:
        c.execute("update seen set liked=? where id=?", (1 if liked > 0 else -1, tid))
    return True


def log_play(tid, title):
    with ledger() as c:
        c.execute("insert into plays values (?,?,?)", (tid, title, time.strftime("%Y-%m-%d %H:%M:%S")))


def title(tid):
    r = sqlite3.connect(DB).execute("select id, kind, title, year from t where id=?", (tid,)).fetchone()
    return dict(zip(("id", "kind", "title", "year"), r)) if r else None


def taste():
    """Genre weights: thumbs up +3, thumbs down -3, watched without a rating +1, pressed Play +1."""
    c = ledger()
    cnt = Counter()
    for g, liked in c.execute("select genres, liked from seen where action != 'seen' or liked is not null"):
        for x in (g or "").split(","):
            if x:
                cnt[x] += {1: 3, -1: -3}.get(liked, 1)
    db = sqlite3.connect(DB)
    for (tid,) in c.execute("select distinct id from plays"):
        t = db.execute("select genres from t where id=?", (tid,)).fetchone()
        if t:
            cnt.update(x for x in (t[0] or "").split(",") if x)
    return cnt


def rated():
    """{id: (genre set, liked)} for every title with a thumbs up / down."""
    return {i: (set((g or "").split(",")) - {""}, l)
            for i, g, l in ledger().execute("select id, genres, liked from seen where liked is not null")}


# --- taste profile: likes lift look-alikes, dislikes sink and drop them ---------------
# Each title -> weighted features. Profile = sum over rated titles (like +1, dislike -1.5, watched without a rating
# +0.4, pressed Play +0.3). A title's taste score = profile . features. Similarity = weighted overlap (Jaccard).
FEAT_W = {"g": 1.0, "d": 2.5, "dec": 0.4, "len": 0.3, "k": 0.3}
SIGNAL = {1: 1.0, -1: -1.5, None: 0.4}
DROP_SIM = 0.72   # this close to a disliked title (and not to a liked one) = never recommended


def _feats(row, dirs):
    """row = (id, kind, title, year, end_year, genres, rating, votes[, mins]) -> {feature: weight}."""
    tid, kind, _, year, _, genres = row[:6]
    mins = row[8] if len(row) > 8 else None
    f = {"g:" + g: FEAT_W["g"] for g in (genres or "").split(",") if g}
    for d in dirs.get(tid, [])[:2]:
        f["d:" + d] = FEAT_W["d"]
    if year:
        f["dec:%d" % (year // 10 * 10)] = FEAT_W["dec"]
    if mins and kind == "movie":
        f["len:" + ("short" if mins < 100 else "mid" if mins < 140 else "long")] = FEAT_W["len"]
    f["k:" + kind] = FEAT_W["k"]
    return f


def _cast(tid):
    if not EXTRA:
        return set()
    try:
        return set(EXTRA(tid))
    except Exception:
        return set()


CAST_W = 0.15   # per shared top-billed actor with a liked title (max 3); minus 0.2 each with a disliked one


def _sim(a, b, sa=None, sb=None):
    """Weighted Jaccard. Weights are >= 0, so sum(max) = sum(a) + sum(b) - sum(min): only shared keys are walked
    (the old version was 7.8 of 8.6 s of a rows build). sa / sb = precomputed totals."""
    if len(a) > len(b):
        a, b, sa, sb = b, a, sb, sa
    num = 0.0
    for k, x in a.items():
        y = b.get(k)
        if y is not None:
            num += x if x < y else y
    den = (sum(a.values()) if sa is None else sa) + (sum(b.values()) if sb is None else sb) - num
    return num / den if den > 0 else 0.0


def profile(db=None):
    """{'w': feature weights, 'liked': [(id, title, feats)], 'disliked': [...]} from the ledger."""
    import crew
    db = db or sqlite3.connect(DB)
    lg = ledger()
    sig = {}
    for tid, liked, action in lg.execute("select id, liked, action from seen"):
        sig[tid] = SIGNAL.get(liked, 0.4)   # every Watched counts; a thumb counts more
    for (tid,) in lg.execute("select distinct id from plays"):
        sig.setdefault(tid, 0.3)
    ids = list(sig)
    rows = {r[0]: r for r in db.execute(f"select {COLS}, mins from t where id in ({','.join('?' * len(ids))})", ids)}         if ids else {}
    dirs = crew.directors(ids)
    w, liked, disliked = Counter(), [], []
    for tid, v in sig.items():
        if tid not in rows:
            continue
        f = _feats(rows[tid], dirs)
        for k, x in f.items():
            w[k] += v * x
        if v >= 1:
            liked.append((tid, rows[tid][2], f, sum(f.values())))
        elif v < 0:
            disliked.append((tid, rows[tid][2], f, sum(f.values())))
    cast_good, cast_bad = Counter(), Counter()
    for x in liked:
        cast_good.update(_cast(x[0]))
    for x in disliked:
        cast_bad.update(_cast(x[0]))
    boost = {}
    if SIMILAR and liked:
        try:
            boost = SIMILAR([x[0] for x in liked])
        except Exception:
            boost = {}
    return {"w": w, "liked": liked, "disliked": disliked, "boost": boost, "cast_good": cast_good, "cast_bad": cast_bad}


def taste_rank(cands, prof, base_weight=1.0):
    """Re-rank (row tuples incl. mins) by rating + taste. Drops titles too close to a dislike.
    Returns [(score, row, reason)]."""
    import crew
    w = prof["w"]
    norm = sum(abs(x) for x in w.values()) or 1
    dirs = crew.directors([r[0] for r in cands])
    bad, good, boost = prof["disliked"], prof["liked"], prof.get("boost") or {}
    cg, cb = prof.get("cast_good") or {}, prof.get("cast_bad") or {}
    out = []
    for r in cands:
        f = _feats(r, dirs)
        sf = sum(f.values())
        near_bad = max(((_sim(f, x[2], sf, x[3]), x[1]) for x in bad), default=(0, "")) if bad else (0, "")
        near_good = max(((_sim(f, x[2], sf, x[3]), x[1]) for x in good), default=(0, "")) if good else (0, "")
        if near_bad[0] >= DROP_SIM and near_good[0] < DROP_SIM:
            continue
        taste = 4 * sum(w.get(k, 0) * x for k, x in f.items()) / norm
        score = base_weight * (r[6] or 0) + taste + 0.8 * near_good[0] - 1.0 * near_bad[0] + 0.6 * boost.get(r[0], 0)
        if cg or cb:
            c = _cast(r[0])
            score += CAST_W * min(3, sum(1 for k in c if k in cg)) - 0.2 * min(3, sum(1 for k in c if k in cb))
        reason = f"Because you liked {near_good[1]}" if near_good[0] >= 0.35 else ""
        out.append((round(score, 3), r, reason))
    out.sort(key=lambda x: -x[0])
    return out


NOT_SHOWS = " and genres not like '%reality-tv%' and genres not like '%talk-show%' and genres not like '%game-show%'"
# nothing rated under 6.0 on IMDb in any row (no rating known = kept)
NOT_SHOWS += " and (rating is null or rating = 0 or rating >= 6.0)"
NO_ANIM = " and genres not like '%animation%' and genres not like '%documentary%'"
HORROR = "genres like '%horror%'"

# (key, label, kind, where, order, filter). order "score" = rating + taste bonus. filter None = NO_ANIM.
# Labels and wheres may use {y} (this year) and {y1} (last year).
ROWS = [
    # rom-coms + chick flicks, movies and series together; home.py moves it near the top
    ("romcom", "Rom-coms and chick flicks", None,
     "genres like '%romance%' and (genres like '%comedy%' or genres like '%drama%') and votes >= 15000 and rating >= 6.3"
     " and year >= 1990 and regions >= 10" + "".join(f" and genres not like '%{g}%'" for g in (
         "crime", "war", "history", "action", "thriller", "horror", "sci-fi", "western", "biography", "mystery")),
     "votes desc", None),
    ("top_movies", "Top rated movies", "movie", "votes >= 150000 and mins >= 60 and regions >= 25", "rating desc, votes desc", None),
    ("top_series", "Top rated series", "series", "votes >= 50000 and regions >= 15", "rating desc, votes desc", ""),
    # cartoons and anime, home.py puts them right near the top
    ("animation", "Animation", None,
     "genres like '%animation%' and anime = 0 and id not in ({jp}) and votes >= 25000 and regions >= 15",
     "rating desc, votes desc", " and genres not like '%documentary%'"),
    ("anime", "Anime", None, "genres like '%animation%' and (anime = 1 or id in ({jp})) and votes >= 10000",
     "rating desc, votes desc", " and genres not like '%documentary%'"),
    ("new", "Best of {y} and {y1}", None, "year >= {y1} and votes >= 30000 and regions >= 15", "rating desc, votes desc", None),
    ("gems_movies", "Hidden gem movies", "movie",
     "rating >= 7.2 and votes between 15000 and 150000 and year >= 1990 and mins >= 70 and regions >= 35", "score", None),
    ("gems_series", "Hidden gem series", "series",
     "rating >= 7.8 and votes between 5000 and 60000 and year >= 2000 and regions >= 30", "score", None),
    # anime: animated Japanese titles (refresh() sets the flag from IMDb's Japanese release titles)
    ("anime_series", "Top rated anime series", "series", "anime = 1 and votes >= 15000", "rating desc, votes desc", ""),
    ("anime_movies", "Top rated anime movies", "movie", "anime = 1 and votes >= 15000", "rating desc, votes desc", ""),
    ("anime_new", "New anime, {y1} and {y}", None, "anime = 1 and year >= {y1} and votes >= 3000", "rating desc, votes desc", ""),
    ("mini", "Best limited series", "series", "sub = 'tvMiniSeries' and votes >= 20000 and regions >= 10",
     "rating desc, votes desc", None),
    ("mind", "Mind-benders", "movie",
     "genres like '%sci-fi%' and (genres like '%mystery%' or genres like '%thriller%') and votes >= 50000 and rating >= 7",
     "rating desc, votes desc", None),
    ("crime", "Crime and thrillers", "movie",
     "genres like '%crime%' and genres like '%thriller%' and votes >= 80000 and rating >= 7.2 and year >= 1990", "score", None),
    ("comedy", "Comedies that land", "movie", "genres like '%comedy%' and votes >= 80000 and rating >= 7.2 and year >= 1990",
     "score", None),
    ("quick", "Short on time: under 100 minutes", "movie", "mins between 60 and 99 and votes >= 50000 and rating >= 7.3",
     "score", None),
    ("docs", "Top documentaries", None, "genres like '%documentary%' and votes >= 20000", "rating desc, votes desc", ""),
]

# Seasonal rows: (first month-day, last month-day, rows). They sit near the top while in season.
SEASONS = [
    ("10-01", "11-07", [
        ("hw_movies", "Halloween movies", "movie", HORROR + " and votes >= 150000 and rating >= 6.5", "votes desc", None),
        ("hw_top", "Top rated Halloween movies", "movie", HORROR + " and votes >= 50000 and regions >= 20",
         "rating desc, votes desc", ""),
        ("hw_fun", "Halloween, but fun: horror comedies", "movie",
         HORROR + " and genres like '%comedy%' and votes >= 30000 and rating >= 6.5", "rating desc, votes desc", ""),
        ("hw_new", "New horror, {y1} and {y}", "movie", HORROR + " and year >= {y1} and votes >= 10000",
         "rating desc, votes desc", None),
        ("hw_series", "Horror series", "series", HORROR + " and votes >= 20000", "rating desc, votes desc", ""),
    ]),
    ("12-01", "12-26", [
        ("xmas", "Christmas movies", None,
         "(lower(title) like '%christmas%' or lower(title) like '%xmas%' or lower(title) like '%santa%'"
         " or lower(title) like '%grinch%' or id in ('tt0099785','tt0319343','tt0314331','tt0095016','tt0107688'))"
         " and votes >= 20000", "votes desc", ""),
    ]),
    ("02-01", "02-14", [
        ("valentine", "Valentine's: top romance", "movie", "genres like '%romance%' and votes >= 80000",
         "rating desc, votes desc", None),
    ]),
]


def _seasonal(today=None):
    md = time.strftime("%m-%d", today or time.localtime())
    return [r for start, end, rs in SEASONS if start <= md <= end for r in rs]


COLS = "id, kind, title, year, end_year, genres, rating, votes"


def _item(tid, k, ti, y, ey, g, rt, v, score=None):
    return {"id": tid, "kind": k, "title": ti, "year": y, "end_year": ey, "genres": [x for x in (g or "").split(",") if x],
            "rating": rt, "votes": v, "score": round((rt or 0) if score is None else score, 3)}


def rec_candidates(db, seen, w, limit=8000):
    """The wide pool for Recommended and 'Because you liked': rated 7+, known worldwide, unseen."""
    return [r for r in db.execute(f"select {COLS}, mins from t where rating >= 7.0 and votes >= 8000 and regions >= 10"
                                  + NOT_SHOWS + f" order by votes desc limit {int(limit)}")
            if r[0] not in seen
            and not ("animation" in (r[5] or "") and w["animation"] <= 0)
            and not ("documentary" in (r[5] or "") and w["documentary"] <= 0)]


def because_rows(db, seen, prof, cand=None, n_rows=2, min_items=6):
    """'Because you liked X': one row per recent thumbs-up title, ranked by closeness to it (genres,
    directors, cast from the metadata cache, decade, length) plus IMDb's "more like this" list, then rating."""
    import crew
    liked = ledger().execute("select id, title from seen where liked = 1 order by at desc limit ?",
                             (n_rows * 3,)).fetchall()
    if not liked:
        return []
    cand = cand if cand is not None else rec_candidates(db, seen, Counter())
    dirs = crew.directors([r[0] for r in cand] + [x[0] for x in liked])
    feats = []
    for r in cand:
        f = _feats(r, dirs)
        feats.append((r, f, sum(f.values())))
    bad = prof.get("disliked") or []
    out = []
    for tid, name in liked:
        src = db.execute(f"select {COLS}, mins from t where id=?", (tid,)).fetchone()
        if not src:
            continue
        fs = _feats(src, dirs)
        ss = sum(fs.values())
        cs = _cast(tid)
        sim_ids = {}
        if SIMILAR:
            try:
                sim_ids = SIMILAR([tid])
            except Exception:
                sim_ids = {}
        scored = []
        for r, f, sf in feats:
            if r[0] == tid:
                continue
            if bad and max(_sim(f, x[2], sf, x[3]) for x in bad) >= DROP_SIM:
                continue
            shared = len(cs & _cast(r[0])) if cs else 0
            scored.append((_sim(fs, f, ss, sf) + 0.5 * sim_ids.get(r[0], 0) + 0.04 * r[6] + 0.1 * min(3, shared), r))
        scored.sort(key=lambda x: -x[0])
        items = []
        for sc, r in scored[:400]:
            if sc < 0.6:   # 0.04 * rating alone is ~0.3; below this it is not really "like" the liked title
                break
            it = dict(_item(*r[:8], score=sc), why=f"Because you liked {name}")
            if in_library(it):
                items.append(it)
            if len(items) >= ROW_SIZE:
                break
        if len(items) >= min_items:
            out.append({"key": "because_" + tid, "label": f"Because you liked {name}", "items": items})
        if len(out) >= n_rows:
            break
    return out


def recommended(db, seen, w, yr, prof=None, cand=None):
    """'Recommended for you': taste-ranked mix of new releases, hidden gems and the wider catalogue.
    Likes lift look-alikes (same genres, director, decade, length); dislikes sink them, and titles very close to a
    dislike are dropped. Each item carries a 'why' ("Because you liked X") when one liked title is close."""
    prof = prof or profile(db)
    cand = cand if cand is not None else rec_candidates(db, seen, w)
    scored = [(sc - 7, r, why) for sc, r, why in taste_rank(cand, prof, base_weight=0.5)]
    gem = lambda r: r[7] < 120000 and r[6] >= 7.5
    pools = [[x for x in scored if x[1][3] >= yr - 1],                         # latest
             [x for x in scored if x[1][3] < yr - 1 and gem(x[1])],            # hidden gems
             [x for x in scored if x[1][3] < yr - 1 and not gem(x[1])]]        # the wider catalogue
    items, used, per = [], set(), Counter()
    while len(items) < ROW_SIZE and any(pools):
        for p in pools:
            while p:
                score, r, why = p.pop(0)
                if r[0] in used or per[r[5]] >= 3:   # at most 3 with the same genre mix
                    continue
                it = dict(_item(*r[:8], score=score), why=why)
                if not in_library(it):
                    continue
                used.add(r[0]); per[r[5]] += 1
                items.append(it)
                break
    return items[:ROW_SIZE]


def rows(prof=None, extra=None):
    """All IMDb rows, Recommended first. prof = a profile() to reuse; extra = a dict that receives the 'because' rows
    (the home builder uses them, so the 8k-title candidate scan runs once)."""
    if not DB.exists():
        return []
    db = sqlite3.connect(DB)
    seen = {r[0] for r in ledger().execute("select id from seen")}
    w = taste()
    yr = time.localtime().tm_year
    prof = prof or profile(db)
    cand = rec_candidates(db, seen, w)
    out = [{"key": "recommended", "label": "Recommended for you", "items": recommended(db, seen, w, yr, prof, cand)}]
    if extra is not None:
        extra["because"] = because_rows(db, seen, prof, cand)
    jp = jp_anim_sql()
    for key, label, kind, where, order, flt in _seasonal() + ROWS:
        q = f"select {COLS}, mins from t where {where.format(y=yr, y1=yr - 1, jp=jp)}"
        if kind:
            q += f" and kind='{kind}'"
        q += (NO_ANIM if flt is None else flt) + NOT_SHOWS
        sql_order = "rating desc, votes desc" if order == "score" else order
        cand = [r for r in db.execute(q + f" order by {sql_order} limit 400")
                if r[0] not in seen]
        ranked = taste_rank(cand, prof)   # drops look-alikes of a dislike from every row
        if order == "score":   # taste rows: rating + taste; the others keep IMDb order
            items = [dict(_item(*r[:8], score=sc), why=why) for sc, r, why in ranked]
        else:
            keep = {r[0]: why for _, r, why in ranked}
            items = [dict(_item(*r[:8]), why=keep[r[0]]) for r in cand if r[0] in keep]
        out.append({"key": key, "label": label.format(y=yr, y1=yr - 1), "items": _fill(items)})
    return out


def latest(kind, prof=None):
    """'Latest movies' / 'Latest series': this year and last year, known worldwide, unseen, look-alikes of a dislike out."""
    if not DB.exists():
        return []
    db = sqlite3.connect(DB)
    seen = {r[0] for r in ledger().execute("select id from seen")}
    q = (f"select {COLS}, mins from t where kind=? and year >= ? and votes >= 5000 and regions >= 15" + NOT_SHOWS
         + " order by year desc, rating desc, votes desc limit 300")
    cand = [r for r in db.execute(q, (kind, time.localtime().tm_year - 1)) if r[0] not in seen]
    keep = {r[0]: why for _, r, why in taste_rank(cand, prof or profile(db))}
    return _fill([dict(_item(*r[:8]), why=keep[r[0]], badge=f"{r[3]} · {'Series' if kind == 'series' else 'Movie'}")
                  for r in cand if r[0] in keep])


DONE = 0.92   # watched this share of a title / episode = finished


def continuing(episodes=None):
    """Continue Watching: titles started but not finished, newest first. A series stays while a later episode
    exists (episodes = {imdb id: [[s, e, name], ...]}). Each item carries s, e, pos, dur of where to pick up.
    A finished series (last available episode watched) leaves the row; when new episodes appear after the one it was
    finished on, it comes back FIRST with badge 'New season Sn' / 'New episode' / 'N new episodes',
    even if it was auto-marked watched."""
    if not DB.exists():
        return []
    episodes = episodes or {}
    lg = ledger()
    seen = {r[0] for r in lg.execute("select id from seen")}
    disliked = {r[0] for r in lg.execute("select id from seen where liked=-1")}
    dismissed = {r[0] for r in lg.execute("select id from dismissed")}
    fin = {r[0]: (r[1], r[2]) for r in lg.execute("select id, s, e from series_done")}
    db = sqlite3.connect(DB)
    out, fresh = [], []
    latest = {}   # newest row per title; same-second saves -> the later episode wins
    for row in lg.execute("select id, s, e, pos, dur, at from progress order by at desc, s desc, e desc"):
        latest.setdefault(row[0], row[:5])
    for tid, s, e, pos, dur in latest.values():
        if pos < 30:
            continue
        done = bool(dur) and pos / dur >= DONE
        badge = None
        if done:
            eps = [tuple(x[:2]) for x in episodes.get(tid, [])]
            if (s, e) not in eps or eps.index((s, e)) + 1 >= len(eps):
                if eps and (s, e) == eps[-1]:
                    series_check(tid, s, e, pos, dur, eps)   # finished (also records series finished before 2026-11-02)
                continue
            s, e = eps[eps.index((s, e)) + 1]
            pos, dur = 0, 0
            f = fin.get(tid)
            if f in eps and eps.index((s, e)) > eps.index(f):
                n = len(eps) - eps.index(f) - 1
                badge = f"New season S{s}" if s > f[0] else ("New episode" if n == 1 else f"{n} new episodes")
        if tid in seen and not badge:
            continue
        if badge and (tid in disliked or tid in dismissed):
            continue   # thumbs down or Dismiss: no headline for its new episodes
        r = db.execute("select id, kind, title, year, end_year, genres, rating, votes from t where id=?", (tid,)).fetchone()
        if not r:
            continue
        tid, k, ti, y, ey, g, rt, v = r
        it = {"id": tid, "kind": k, "title": ti, "year": y, "end_year": ey, "genres": [x for x in (g or "").split(",") if x],
              "rating": rt, "votes": v, "s": s, "e": e, "pos": pos, "dur": dur}
        if badge:
            it.update(badge=badge, new_eps=True)
        (fresh if badge else out).append(it)
    # new_episodes() replaces the badges built above: it covers every watched series with later AIRED episodes
    # (no progress needed, baseline = last episode aired when it was marked), and counts from the furthest episode finished.
    return new_episodes(episodes) + out


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "refresh":
        print(refresh())
        import crew   # directors for taste matching (kept in its own file)
        print(crew.refresh())
    elif cmd == "rows":
        for r in rows():
            print(r["label"], len(r["items"]), [f"{i['title']} ({i['year']}) {i['rating']}" for i in r["items"][:5]])
    else:
        print(__doc__)
