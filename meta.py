"""Title metadata + image cache for the Movie Night home screen. Free sources only, no keys.

- IMDb public GraphQL (caching.graphql.imdb.com, batched ~20 titles per call): plot, cast, director/creator, runtime,
  certificate, seasons, "more like this", landscape stills, trailer (signed MP4, ~24 h valid -> re-resolved after 20 h).
- Wikidata P154 (title wordmark logo, famous titles only) -> Commons PNG.
Store: state/meta.sqlite meta(id, j json, at). Images: state/img/<id>_<t>_<w>.jpg|png (Pillow resize, 16:9 crop for
backdrops). python meta.py fetch tt.. [tt..] | show tt.. | img tt.. poster|backdrop|logo [w]
"""
import io, json, re, sqlite3, sys, threading, time, urllib.parse, urllib.request
from pathlib import Path

HERE = Path(__file__).parent
STATE = HERE / "state"
DB = STATE / "meta.sqlite"
IMG = STATE / "img"
sys.path.insert(0, str(HERE))
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
GQL = "https://caching.graphql.imdb.com/"
TTL = 14 * 86400          # metadata refresh
TRAILER_TTL = 20 * 3600   # signed IMDb video URLs live ~24 h
WIDTHS = (160, 240, 342, 480, 640, 800, 960, 1280, 1920)
BATCH = 20
F = """titleText{text} releaseYear{year endYear} titleType{id} plot{plotText{plainText}} primaryImage{url width height}
images(first:12){edges{node{url width height}}}
primaryVideos(first:4){edges{node{id contentType{displayName{value}} runtime{value}
  playbackURLs{videoDefinition mimeType url}}}}
principalCredits{category{id} credits{name{nameText{text}}}}
credits(first:10, filter:{categories:["cast"]}){edges{node{name{nameText{text}}}}}
runtime{seconds} certificate{rating} moreLikeThisTitles(first:12){edges{node{id}}} episodes{seasons{number}}"""
_ID = re.compile(r"^tt\d{5,10}$")


def valid(tid):
    return bool(tid) and bool(_ID.match(tid))


def db():
    STATE.mkdir(exist_ok=True)
    c = sqlite3.connect(DB, timeout=30)
    c.execute("pragma journal_mode=wal")
    c.execute("create table if not exists meta(id text primary key, j text, at real)")
    return c


_dbl = threading.Lock()


def _http(url, data=None, headers=None, timeout=30):
    rq = urllib.request.Request(url, data=data, headers={"User-Agent": UA, **(headers or {})},
                                method="POST" if data else "GET")
    with urllib.request.urlopen(rq, timeout=timeout) as r:
        return r.read()


def _gql(ids, fields=F):
    q = "{" + " ".join(f'a{i}: title(id:"{t}"){{{fields}}}' for i, t in enumerate(ids)) + "}"
    body = _http(GQL, json.dumps({"query": q}).encode(), {
        "Content-Type": "application/json", "x-imdb-client-name": "imdb-web-next-localized",
        "x-imdb-user-country": "US", "x-imdb-user-language": "en-US"})
    j = json.loads(body)
    return {ids[int(k[1:])]: v for k, v in (j.get("data") or {}).items() if v}


def _trailer(d):
    """Best MP4 of the first Trailer (else a Clip): 720p > 480p > SD. (vid, url) or (None, None)."""
    edges = [e["node"] for e in ((d.get("primaryVideos") or {}).get("edges") or [])]
    edges.sort(key=lambda n: ((n.get("contentType") or {}).get("displayName") or {}).get("value") != "Trailer")
    for n in edges:
        mp4 = {u.get("videoDefinition"): u["url"] for u in n.get("playbackURLs") or [] if u.get("mimeType") == "video/mp4"}
        for k in ("DEF_720p", "DEF_480p", "DEF_SD", "DEF_1080p"):
            if mp4.get(k):
                return n["id"], mp4[k]
        if mp4:
            return n["id"], next(iter(mp4.values()))
    return None, None


def _parse(tid, d):
    stills = [e["node"] for e in ((d.get("images") or {}).get("edges") or [])
              if e["node"].get("width") and e["node"]["width"] >= 1280 and e["node"]["width"] > 1.3 * e["node"]["height"]]
    pc = {}
    for g in d.get("principalCredits") or []:
        pc.setdefault(g["category"]["id"], [c["name"]["nameText"]["text"] for c in g.get("credits") or []])
    cast = [e["node"]["name"]["nameText"]["text"] for e in ((d.get("credits") or {}).get("edges") or [])]
    vid, turl = _trailer(d)
    seasons = [s.get("number") for s in ((d.get("episodes") or {}).get("seasons") or []) if s.get("number")]
    return {"overview": ((d.get("plot") or {}).get("plotText") or {}).get("plainText"),
            "poster_src": (d.get("primaryImage") or {}).get("url"),
            "still_src": stills[0]["url"] if stills else None,
            "cast": cast[:10] or pc.get("cast", [])[:10],
            "director": ", ".join((pc.get("director") or pc.get("creator") or [])[:2]) or None,
            "runtime": round(d["runtime"]["seconds"] / 60) if d.get("runtime") and d["runtime"].get("seconds") else None,
            "certificate": (d.get("certificate") or {}).get("rating"),
            "similar": [e["node"]["id"] for e in ((d.get("moreLikeThisTitles") or {}).get("edges") or [])],
            "seasons": max(seasons) if seasons else None,
            "trailer_id": vid, "trailer": turl, "trailer_at": time.time() if turl else None}


def _logos(ids):
    """Wikidata P154 wordmark per IMDb id -> {id: Commons file name}."""
    vals = " ".join(f'"{t}"' for t in ids)
    q = f"SELECT ?imdb ?logo WHERE {{ VALUES ?imdb {{{vals}}} ?item wdt:P345 ?imdb. ?item wdt:P154 ?logo. }}"
    body = _http("https://query.wikidata.org/sparql?" + urllib.parse.urlencode({"query": q}),
                 headers={"Accept": "application/sparql-results+json",
                          "User-Agent": "MovieNightHome/1.0 (personal TV app; home LAN)"})
    out = {}
    for b in json.loads(body)["results"]["bindings"]:
        out.setdefault(b["imdb"]["value"], urllib.parse.unquote(b["logo"]["value"].rsplit("/", 1)[-1]))
    return out


def _store(rows):
    with _dbl:
        c = db()
        with c:
            c.executemany("insert or replace into meta values (?,?,?)",
                          [(t, json.dumps(v), time.time()) for t, v in rows.items()])
        c.close()
    _mem["m"] = None


def fetch(ids, logos=True):
    """Fetch + store metadata for ids (batched). Returns {id: meta}."""
    ids = [t for t in dict.fromkeys(ids) if valid(t)]
    out = {}
    for i in range(0, len(ids), BATCH):
        chunk = ids[i:i + BATCH]
        try:
            got = _gql(chunk)
        except Exception:
            got = {}
        rows = {t: _parse(t, d) for t, d in got.items()}
        for t in chunk:   # unknown to IMDb: remember the miss so we don't ask every minute
            rows.setdefault(t, {"missing": True})
        if logos:
            try:
                lg = _logos(chunk)
            except Exception:
                lg = {}
            for t, f in lg.items():
                rows[t]["logo_file"] = f
        _store(rows)
        out.update(rows)
        time.sleep(0.3)
    return out


def get_many(ids):
    ids = [t for t in ids if valid(t)]
    if not ids or not DB.exists():
        return {}
    c = db()
    out = {}
    for i in range(0, len(ids), 900):
        ch = ids[i:i + 900]
        for t, j in c.execute(f"select id, j from meta where id in ({','.join('?' * len(ch))})", ch):
            out[t] = json.loads(j)
    c.close()
    return out


def get(tid, fetch_missing=False):
    m = _all().get(tid)
    if m is None and fetch_missing and valid(tid):
        m = fetch([tid]).get(tid)
    return m or {}


# ---- in-memory view (taste features, item decoration) ----------------------------------------------------------------
_mem = {"m": None, "v": {}, "checked": 0}


def _all():
    if time.time() - _mem["checked"] < 5 and _mem["m"] is not None:
        return _mem["v"]
    _mem["checked"] = time.time()
    try:
        wal = DB.parent / (DB.name + "-wal")
        m = (DB.stat().st_mtime, wal.stat().st_mtime if wal.exists() else 0)
    except OSError:
        return _mem["v"]
    if m != _mem["m"]:
        try:
            c = db()
            _mem["v"] = {t: json.loads(j) for t, j in c.execute("select id, j from meta")}
            c.close()
            _mem["m"] = m
        except Exception:
            pass
    return _mem["v"]


def feats(tid):
    """Extra taste features for picks (EXTRA hook): top-billed cast."""
    m = _all().get(tid)
    return {"c:" + n: 1.2 for n in (m.get("cast") or [])[:4]} if m else {}


def similar(ids):
    """IMDb 'more like this' of the given titles -> {id: weight} (SIMILAR hook): first 4 weigh 1.0, the rest 0.6."""
    out = {}
    v = _all()
    for t in ids:
        for i, s in enumerate((v.get(t) or {}).get("similar") or []):
            out[s] = max(out.get(s, 0), 1.0 if i < 4 else 0.6)
    return out


def backdrop_src(tid):
    return (_all().get(tid) or {}).get("still_src")


def overview(tid):
    return (_all().get(tid) or {}).get("overview")


def has_logo(tid):
    return bool((_all().get(tid) or {}).get("logo_file"))


def trailer(tid):
    """Playable trailer MP4 (signed, re-resolved after 20 h) or None."""
    m = get(tid, fetch_missing=True)
    if m.get("missing"):
        return None
    if m.get("trailer") and time.time() - (m.get("trailer_at") or 0) < TRAILER_TTL:
        return m["trailer"]
    try:
        d = _gql([tid], "primaryVideos(first:4){edges{node{id contentType{displayName{value}} runtime{value}"
                        " playbackURLs{videoDefinition mimeType url}}}}").get(tid) or {}
    except Exception:
        return m.get("trailer") if time.time() - (m.get("trailer_at") or 0) < 23 * 3600 else None
    vid, url = _trailer(d)
    m.update(trailer_id=vid, trailer=url, trailer_at=time.time() if url else None)
    _store({tid: m})
    return url


# ---- images -----------------------------------------------------------------------------------------------------------
_il = {}
_ilock = threading.Lock()
_sem = threading.BoundedSemaphore(4)


def snap_w(w):
    try:
        w = int(w)
    except Exception:
        return 480
    return next((x for x in WIDTHS if x >= w), WIDTHS[-1])


def _src(tid, t, w):
    if t == "poster":
        m = _all().get(tid) or {}
        u = m.get("poster_src")
        if not u:
            try:
                d = json.loads(_http(f"https://v3.sg.media-imdb.com/suggestion/x/{tid}.json", timeout=8))
                u = next(((x.get("i") or {}).get("imageUrl") for x in d.get("d", []) if x.get("id") == tid), None)
            except Exception:
                u = None
        return re.sub(r"\._V1_.*\.jpg$", f"._V1_QL85_UX{max(w, 342)}_.jpg", u) if u else None
    if t == "backdrop":
        u = backdrop_src(tid)
        if not u:
            return None
        return re.sub(r"\._V1_.*\.jpg$", f"._V1_QL85_UX{max(w, 960)}_.jpg", u)
    if t == "logo":
        f = (_all().get(tid) or {}).get("logo_file")
        return ("https://commons.wikimedia.org/wiki/Special:FilePath/" + urllib.parse.quote(f) + f"?width={max(w, 480)}") \
            if f else None
    return None


def image(tid, t="poster", w=480):
    """Path of the cached, resized image (downloads + resizes on first ask), or None."""
    if not valid(tid) or t not in ("poster", "backdrop", "logo"):
        return None
    w = snap_w(w)
    ext = "png" if t == "logo" else "jpg"
    tag = t
    p = IMG / f"{tid}_{tag}_{w}.{ext}"
    if p.exists():
        return p
    miss = IMG / f"{tid}_{tag}.miss"
    if miss.exists() and time.time() - miss.stat().st_mtime < 86400:
        return None
    with _ilock:
        lk = _il.setdefault(p.name, threading.Lock())
    with lk:
        if p.exists():
            return p
        src = _src(tid, t, w)
        if not src:
            return None   # no source yet (metadata may arrive later): no miss marker
        try:
            with _sem:
                raw = _http(src, timeout=12)
            from PIL import Image
            im = Image.open(io.BytesIO(raw))
            IMG.mkdir(parents=True, exist_ok=True)
            if t == "logo":
                im = im.convert("RGBA")
                if im.width > w:
                    im = im.resize((w, round(im.height * w / im.width)), Image.LANCZOS)
                tmp = p.with_suffix(".tmp"); im.save(tmp, "PNG", optimize=True)
            else:
                im = im.convert("RGB")
                if t == "backdrop":   # centre-crop to 16:9
                    tw, th = im.width, round(im.width * 9 / 16)
                    if th > im.height:
                        th, tw = im.height, round(im.height * 16 / 9)
                    l, tp = (im.width - tw) // 2, (im.height - th) // 2
                    im = im.crop((l, tp, l + tw, tp + th))
                if im.width > w:
                    im = im.resize((w, round(im.height * w / im.width)), Image.LANCZOS)
                tmp = p.with_suffix(".tmp"); im.save(tmp, "JPEG", quality=82, optimize=True, progressive=True)
            tmp.replace(p)
            return p
        except Exception as ex:
            # only a real 404/403 (or an unreadable image) is remembered for a day; timeouts retry on the next ask
            if getattr(ex, "code", None) in (403, 404) or type(ex).__name__ == "UnidentifiedImageError":
                IMG.mkdir(parents=True, exist_ok=True)
                miss.write_text(src[:200])
            return None


# ---- background prewarm (server) -------------------------------------------------------------------------------------
_want = []          # ids in priority order (hero + first tiles first)
_wl = threading.Lock()
_wake = threading.Event()


def want(ids):
    """Queue ids for metadata + image warm-up (the server calls it after every home build)."""
    with _wl:
        _want[:] = list(dict.fromkeys(list(ids)))
    _wake.set()


def prewarm_loop(hero_ids=lambda: [], tile_widths=(480,), poster_w=342):
    """One worker: metadata in batches, then images (4 parallel downloads max)."""
    from concurrent.futures import ThreadPoolExecutor
    pool = ThreadPoolExecutor(3)
    while True:
        _wake.wait(300)
        _wake.clear()
        with _wl:
            ids = list(_want)
        try:
            have = _all()
            need = [t for t in ids if t not in have]
            for i in range(0, len(need), BATCH):
                fetch(need[i:i + BATCH])
            hero = set(hero_ids())
            jobs = []
            for t in ids:
                jobs.append((t, "poster", poster_w))
                for w in tile_widths:
                    jobs.append((t, "backdrop", w))
                if t in hero:
                    jobs += [(t, "backdrop", 1920), (t, "logo", 800)]
            list(pool.map(lambda j: image(*j), jobs))
        except Exception:
            time.sleep(30)


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] == ["fetch"]:
        print(json.dumps(fetch(a[1:]), indent=1)[:3000])
    elif a[:1] == ["show"]:
        print(json.dumps(get(a[1]), indent=1)[:3000])
    elif a[:1] == ["img"]:
        print(image(a[1], a[2], int(a[3]) if len(a) > 3 else 480))
    else:
        print(__doc__)
