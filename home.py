"""Home screen builder for GET /api/home.

build() -> home = {"generated", "hero": [item x 5-8], "rows": [{"key", "label", "kind", "items"}]}
Row order: New episodes, Continue watching, Watch later, Streaming services, New in your library, Latest movies, Latest
series, Rom-coms, Genres, Animation, Anime, Recommended for you, Top 10, Because you liked X (1-2), then the IMDb rows.
The server runs build() in a background thread and always serves the last copy.
"""
import json, sqlite3, time
from pathlib import Path

import picks

HERE = Path(__file__).parent
EPS = HERE / "state" / "episodes.json"
ITEM_KEYS = ("id", "title", "year", "end_year", "kind", "rating", "votes", "genres", "overview", "poster", "backdrop",
             "logo", "director", "studio", "progress", "s", "e", "rank")
EXTRA_KEYS = ("why", "badge", "pos", "dur", "score", "new_eps", "finished", "later")
HERO_MAX = 8


class Deco:
    """Metadata lookups for items. The default knows nothing (tests); the server passes MetaDeco."""
    def overview(self, tid):
        return None

    def backdrop(self, tid):
        return False

    def logo(self, tid):
        return False

    def director(self, tid):
        return None

    def studio(self, tid):
        return None


class MetaDeco(Deco):
    def __init__(self):
        import meta
        self.m = meta

    def overview(self, tid):
        return self.m.overview(tid)

    def backdrop(self, tid):
        return bool(self.m.backdrop_src(tid))

    def logo(self, tid):
        return self.m.has_logo(tid)

    def studio(self, tid):
        """studio / platform badge {"k": logo key or "", "label": name} beside the genres."""
        try:
            import studio
            return studio.get(tid)
        except Exception:
            return None

    def director(self, tid):
        """director (movies) or creator (series) for the hover line: IMDb metadata, else crew.sqlite."""
        d = (self.m._all().get(tid) or {}).get("director")
        if d:
            return d
        try:
            import crew
            ids = crew.directors([tid]).get(tid) or []
            return ", ".join(n for n in (crew.name(i) for i in ids[:2]) if n) or None
        except Exception:
            return None


# no movie or series rated under 6.0 on IMDb is listed anywhere (rows, hero, genre
# pages, search). Continue watching / new episodes keep titles already started. No rating known = kept.
MIN_IMDB = 6.0
RATING_SQL = f" and (rating is null or rating = 0 or rating >= {MIN_IMDB})"


def rating_ok(it):
    r = it.get("rating")
    return not r or r >= MIN_IMDB


def to_item(it, deco, rank=None):
    tid = it["id"]
    prog = None
    if "pos" in it:   # continue row
        prog = round(min(1.0, max(0.0, it["pos"] / it["dur"])), 3) if it.get("dur") else 0.0
    series = it.get("kind") == "series"
    out = {"id": tid, "title": it.get("title"), "year": it.get("year"), "end_year": it.get("end_year"),
           "kind": it.get("kind"), "rating": it.get("rating"), "votes": it.get("votes"), "genres": it.get("genres") or [],
           "overview": deco.overview(tid),
           "poster": f"/img?id={tid}&t=poster",
           "backdrop": f"/img?id={tid}&t=backdrop" if deco.backdrop(tid) else None,
           "logo": f"/img?id={tid}&t=logo" if deco.logo(tid) else None,
           "director": deco.director(tid) if it.get("kind") != "genre" else None,
           "studio": deco.studio(tid) if it.get("kind") != "genre" else None,
           "progress": prog,
           "s": (it.get("s") or None) if series else None, "e": (it.get("e") or None) if series else None,
           "rank": rank}
    for k in EXTRA_KEYS:
        if k in it:
            out[k] = it[k]
    return out


def library_items(ids, seen, prof, limit=picks.ROW_SIZE):
    """Provider ids in the provider's order -> items: known to picks.sqlite, unseen, not a look-alike of a dislike."""
    ids = [t for t in dict.fromkeys(ids) if t and t not in seen]
    if not ids or not picks.DB.exists():
        return []
    db = sqlite3.connect(picks.DB)
    rows = {}
    for i in range(0, len(ids), 900):
        ch = ids[i:i + 900]
        for r in db.execute(f"select {picks.COLS}, mins from t where id in ({','.join('?' * len(ch))})", ch):
            rows[r[0]] = r
    cand = [rows[t] for t in ids if t in rows]
    keep = {r[0]: why for _, r, why in picks.taste_rank(cand, prof)} if cand else {}
    return [dict(picks._item(*r[:8]), why=keep[r[0]]) for r in cand if r[0] in keep][:limit]


# Genres row + genre pages: (IMDb genre, label) in row order; a genre shows only
# when there are GENRE_MIN+ titles in it.
GENRES = [("action", "Action"), ("comedy", "Comedy"), ("drama", "Drama"), ("romance", "Romance"), ("thriller", "Thriller"),
          ("horror", "Horror"), ("sci-fi", "Sci-Fi"), ("crime", "Crime"), ("adventure", "Adventure"),
          ("animation", "Animation"), ("family", "Family"), ("fantasy", "Fantasy"), ("mystery", "Mystery"),
          ("documentary", "Documentary"), ("war", "War"), ("history", "History"), ("biography", "Biography"),
          ("music", "Music"), ("sport", "Sport"), ("western", "Western")]
GENRE_MIN = 6


def _available(db, extra_where="", params=()):
    """picks rows the library has (all of them with browse_all), newest first, unseen, no reality/talk/game shows."""
    seen = {r[0] for r in picks.ledger().execute("select id from seen")}
    out = []
    for r in db.execute(f"select {picks.COLS} from t where 1=1 {extra_where}" + picks.NOT_SHOWS
                        + " order by year desc, votes desc", params):
        if r[0] in seen:
            continue
        if (picks.AVAIL(r[0]) if picks.AVAIL else True) is True:
            out.append(r)
    return out


def genre_tiles(deco=None):
    """The Genres row: one tile per genre, backdrop of its best-known recent title, counts in the badge."""
    deco = deco or Deco()
    if not picks.DB.exists():
        return []
    db = sqlite3.connect(picks.DB)
    rows = _available(db)
    out = []
    for g, label in GENRES:
        hits = [r for r in rows if g in (r[5] or "").split(",")]
        if len(hits) < GENRE_MIN:
            continue
        m = sum(1 for r in hits if r[1] == "movie")
        recent = sorted(hits[:60], key=lambda r: -(r[7] or 0))
        face = next((r for r in recent if deco.backdrop(r[0])), recent[0])
        out.append({"id": "genre:" + g, "kind": "genre", "title": label, "genre": g,
                    "badge": f"{m} movies · {len(hits) - m} series",
                    "overview": f"{label}: the best movies and series. OK to open.",
                    "rating": None, "votes": None, "year": None, "genres": [],
                    "poster": f"/img?id={face[0]}&t=poster",
                    "backdrop": f"/img?id={face[0]}&t=backdrop" if deco.backdrop(face[0]) else None})
    return out


# Streaming services row: one tile per platform under Genres; OK opens that platform's
# movies + series (studio.py key: a platform that produced it, or a series' network), highest rated first.
STREAMS_MIN = 6


def _stream_hits(key, rows=None):
    import studio
    c = studio.load()
    if rows is None:
        rows = _available(sqlite3.connect(picks.DB))
    return [r for r in rows if c.get(r[0]) == key and (not r[6] or r[6] >= MIN_IMDB)]


def stream_tiles(deco=None):
    """The Streaming services row: Netflix, Prime Video, HBO, Disney+, Apple TV+... with STREAMS_MIN+ titles."""
    import studio
    deco = deco or Deco()
    if not picks.DB.exists():
        return []
    rows = _available(sqlite3.connect(picks.DB))
    out = []
    for key, label, _, logo in studio.PLATFORMS:
        hits = _stream_hits(key, rows)
        if len(hits) < STREAMS_MIN:
            continue
        m = sum(1 for r in hits if r[1] == "movie")
        recent = sorted(hits[:60], key=lambda r: -(r[7] or 0))
        face = next((r for r in recent if deco.backdrop(r[0])), recent[0])
        out.append({"id": "genre:stream:" + key, "kind": "genre", "title": label, "genre": "stream:" + key,
                    "badge": f"{m} movies · {len(hits) - m} series",
                    "overview": f"{label}: its movies and series. OK to open.",
                    "rating": None, "votes": None, "year": None, "genres": [],
                    "slogo": f"/studio/{key}.png" if logo and studio.logo_path(key) else None,
                    "poster": f"/img?id={face[0]}&t=poster",
                    "backdrop": f"/img?id={face[0]}&t=backdrop" if deco.backdrop(face[0]) else None})
    return out


def by_rating(rows):
    """STANDING RULE: every genre page lists highest rated first, down to the lowest;
    ties by more votes; no rating (None / 0) last. rows = picks.COLS tuples (rating r[6], votes r[7])."""
    return sorted(rows, key=lambda r: (0 if r[6] else 1, -(r[6] or 0), -(r[7] or 0)))


def genre_page(g, deco=None, limit=40):
    """Genre page: the movies and the series in genre g, highest rated first (by_rating, every genre)."""
    deco = deco or Deco()
    if (g or "").startswith("stream:") and picks.DB.exists():   # one streaming service's titles
        import studio
        key = g[7:]
        label = next((l for k, l, _, _ in studio.PLATFORMS if k == key), None)
        hits = _stream_hits(key) if label else []
        def sitems(kind):
            return [to_item(picks._item(*r), deco) for r in by_rating(r for r in hits if r[1] == kind)][:limit]
        # newest first (year, then best-known) for the "Latest on <service>" row
        latest = [to_item(picks._item(*r), deco) for r in sorted(hits, key=lambda r: (-(r[3] or 0), -(r[7] or 0)))[:limit]]
        return {"genre": g, "label": label or key, "latest": latest, "movies": sitems("movie"), "series": sitems("series")}
    label = dict(GENRES).get(g)
    if not label or not picks.DB.exists():
        return {"genre": g, "label": label or g, "movies": [], "series": []}
    db = sqlite3.connect(picks.DB)
    hits = _available(db, "and genres like ?", ("%" + g + "%",))
    hits = [r for r in hits if g in (r[5] or "").split(",")]
    def items(kind):
        return [to_item(picks._item(*r), deco) for r in by_rating(r for r in hits if r[1] == kind)][:limit]
    return {"genre": g, "label": label, "movies": items("movie"), "series": items("series")}


def search(q, deco=None, limit=36):
    """Search box + voice search: picks.sqlite titles containing every word of q,
    exact and starts-with matches first, then most votes; titles the library doesn't have are left out."""
    words = [w for w in "".join(ch if ch.isalnum() else "" if ch in "'’" else " " for ch in (q or "").lower()).split() if w][:6]
    if not words or not picks.DB.exists():
        return []
    db = sqlite3.connect(picks.DB)
    where = " and ".join("replace(lower(title), char(39), '') like ?" for _ in words)
    cand = db.execute(f"select {picks.COLS} from t where {where}{RATING_SQL} order by votes desc limit 400",
                      ["%" + w + "%" for w in words]).fetchall()
    full = " ".join(words)
    def rank(r):
        t = r[2].lower().replace("'", "")
        return (0 if t == full else 1 if t.startswith(full) else 2, -(r[7] or 0))
    out = []
    for r in sorted(cand, key=rank):
        st = picks.AVAIL(r[0]) if picks.AVAIL else True
        if st is False:
            continue
        out.append(((rank(r)[0], 0 if st else 1, rank(r)[1]), r))
    out.sort(key=lambda x: x[0])   # exact title first
    return [to_item(picks._item(*r), deco or Deco()) for _, r in out[:limit]]


def assemble(cont, latest_m, latest_s, rows, top10, top10_label, because, deco=None, now=None,
             new=None, genres=None, streams=None, later=None, later_ids=None):
    """Pure assembly (tested without network). rows = picks.rows() output (Recommended first)."""
    deco = deco or Deco()
    rec = next((r for r in rows if r["key"] == "recommended"), None)
    romcom = next((r for r in rows if r["key"] == "romcom"), None)
    anim = [r for k in ("animation", "anime") for r in rows if r["key"] == k]   # near the top
    rest = [r for r in rows if r["key"] not in ("recommended", "romcom", "animation", "anime")]
    spec = []
    # new episodes / a new season of series he finished get their own headline row
    # ABOVE Continue watching; finished series with nothing new are marked watched, so they leave every row.
    fresh = [i for i in cont if i.get("new_eps")]
    cont = [i for i in cont if not i.get("new_eps")]
    if fresh:
        spec.append(("new_episodes", "New episodes of series you love", "continue", fresh))
    if cont:
        spec.append(("continue", "Continue watching", "continue", cont))
    if later:   # Watch later, right under Continue watching
        spec.append(("watch_later", "Watch later", "normal", later))
    off = set(later_ids or ()) | {it["id"] for it in later or []}   # starred titles leave every browse row and the hero
    if streams:   # streaming services right under Continue watching
        spec.append(("streaming", "Streaming services", "genres", streams))
    spec += [("new_in_library", "New in your library", "normal", new or []),
             ("latest_movies", "Latest movies", "normal", latest_m),
             ("latest_series", "Latest series", "normal", latest_s)]
    if romcom:   # movies and series taking turns, best-known first
        mv = [i for i in romcom["items"] if i.get("kind") == "movie"]
        sr = [i for i in romcom["items"] if i.get("kind") != "movie"]
        spec.append(("romcom", romcom["label"], "normal",
                     [x for pair in zip(mv, sr) for x in pair] + mv[len(sr):] + sr[len(mv):]))
    spec.append(("genres", "Genres", "genres", genres or []))
    spec += [(r["key"], r["label"], "normal", r["items"]) for r in anim]
    if rec:
        spec.append(("recommended", rec["label"], "normal", rec["items"]))
    spec.append(("top10", top10_label, "top10", top10[:10]))
    spec += [(b["key"], b["label"], "normal", b["items"]) for b in because]
    spec += [(r["key"], r["label"], "normal", r["items"]) for r in rest]
    out_rows = []
    for key, label, kind, items in spec:
        if kind not in ("genres", "continue") and key != "watch_later":
            items = [it for it in items if rating_ok(it)]
        if off and key not in ("continue", "new_episodes", "watch_later") and kind != "genres":
            items = [it for it in items if it.get("id") not in off]
        items = items[:picks.ROW_SIZE]
        if not items:
            continue
        out_rows.append({"key": key, "label": label, "kind": kind,
                         "items": items if kind == "genres" else
                                  [to_item(it, deco, rank=(i + 1 if kind == "top10" else None)) for i, it in enumerate(items)]})
    # hero: where you left off, what is new in the library, then your picks; titles with a backdrop first
    pool, seen_ids = [], set()
    for it in (fresh[:1] + cont[:1] + [x for x in (new or [])[:3] + (rec["items"][:4] if rec else []) + latest_m[:2] + latest_s[:2]
               + top10[:3] + [x for b in because for x in b["items"][:1]] if rating_ok(x)]):
        if it["id"] not in seen_ids and it["id"] not in off:
            seen_ids.add(it["id"]); pool.append(it)
    with_bd = [it for it in pool if deco.backdrop(it["id"])]
    hero = (with_bd + [it for it in pool if it not in with_bd])[:HERO_MAX]
    return {"generated": int(now or time.time()), "hero": [to_item(it, deco) for it in hero], "rows": out_rows}


def _eps():
    try:
        return json.loads(EPS.read_text())
    except Exception:
        return {}


def build(deco=None):
    """-> home dict: the IMDb rows, latest, continue, the library's newest titles and 'because'."""
    import provider
    picks.finish_backfill(_eps())   # finished series -> watched + thumbs up, before any row is built
    picks.base_backfill(_eps())   # watched series get a 'last episode seen' baseline (air dates)
    db = sqlite3.connect(picks.DB)
    prof = picks.profile(db)
    extra = {}
    rows = picks.rows(prof=prof, extra=extra)
    seen = {r[0] for r in picks.ledger().execute("select id from seen")}
    top = next((r["items"][:10] for r in rows if r["key"] == "new"), [])
    return assemble(picks.continuing(_eps()), picks.latest("movie", prof), picks.latest("series", prof), rows, top,
                    "Top 10 for you", extra.get("because", []), deco, new=library_items(provider.newest(), seen, prof),
                    genres=genre_tiles(deco), streams=stream_tiles(deco), later=picks.later_items(),
                    later_ids=picks.later_ids())


def drop(d, tid):
    """Remove a title from every row and the hero in place (Watched / rated: gone at once, before the next build).
    Top 10 ranks close up; empty rows go."""
    for r in d.get("rows", []):
        r["items"] = [i for i in r["items"] if i.get("id") != tid]
        if r.get("kind") == "top10":
            for n, i in enumerate(r["items"]):
                i["rank"] = n + 1
    d["rows"] = [r for r in d.get("rows", []) if r["items"]]
    if "hero" in d:
        d["hero"] = [h for h in d["hero"] if h.get("id") != tid]
    return d


def want_ids(home):
    """Ids in warm-up priority: hero, the first 12 tiles of every row, then the rest."""
    ids = [h["id"] for h in home["hero"]]
    ids += [it["id"] for r in home["rows"] for it in r["items"][:12]]
    ids += [it["id"] for r in home["rows"] for it in r["items"][12:]]
    return list(dict.fromkeys(ids))
