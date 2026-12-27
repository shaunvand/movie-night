"""Movie Night server: the TV home screen, the JSON API, images, subtitles, media files and the HLS proxy.

python server.py    then open http://<this PC>:8743/tv
There is no login: anyone on the network can use it. Run it on a home network only, never on the internet.
"""
import gzip, json, mimetypes, re, threading, time, urllib.error, urllib.parse, urllib.request
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path

HERE = Path(__file__).parent
STATE = HERE / "state"
WEB = HERE / "web"
import config, credits, home, meta, picks, provider  # noqa: E402
picks.AVAIL = None if config.BROWSE_ALL else provider.status   # False = rows show only titles in your library
picks.EXTRA = meta.feats    # taste features: cast from the metadata cache
picks.SIMILAR = meta.similar   # IMDb "more like this" of liked titles lifts them in Recommended / Because you liked
EPS = STATE / "episodes.json"   # episode lists per IMDb id (for "next episode")
POSTERS = STATE / "posters.json"
_pl = threading.Lock()
try:
    _posters = json.loads(POSTERS.read_text())
except Exception:
    _posters = {}


def poster(tid):
    if tid not in _posters:
        try:
            with urllib.request.urlopen(f"https://v3.sg.media-imdb.com/suggestion/x/{tid}.json", timeout=8) as r:
                d = next((x for x in json.load(r).get("d", []) if x.get("id") == tid), {})
            url = (d.get("i") or {}).get("imageUrl", "")
            with _pl:   # mutate + dump under the lock, atomic file swap
                _posters[tid] = {"img": url.replace("._V1_.", "._V1_QL75_UX342_.") if url else "", "cast": d.get("s", "")}
                tmp = POSTERS.with_suffix(".tmp"); tmp.write_text(json.dumps(_posters)); tmp.replace(POSTERS)
        except Exception:
            return {"img": "", "cast": ""}
    return _posters[tid]


def _eps():
    try:
        return json.loads(EPS.read_text())
    except Exception:
        return {}


_el = threading.Lock()


def save_eps(tid, eps):
    """Read-update-write episodes.json under a lock with an atomic swap (readers never see half a file)."""
    with _el:
        all_eps = _eps(); all_eps[tid] = eps
        tmp = EPS.with_suffix(".tmp"); tmp.write_text(json.dumps(all_eps))
        for n in range(6):   # Windows refuses the swap while the home build (or AV) has the file open -> retry, never fail a Play over it
            try:
                tmp.replace(EPS); return
            except PermissionError:
                time.sleep(0.5 * (n + 1))
        try:
            EPS.write_text(json.dumps(all_eps))   # last resort: in-place write under the lock
        except Exception as e:
            _applog("save_eps gave up (" + str(e) + "), list not saved: " + str(tid))   # the stream still plays


_warming = threading.Lock()


def warm(tid):
    """Ask the provider for a title's stream early (More info is open), so Play is near-instant when lookups are slow."""
    t = picks.title(tid)
    if not t or not _warming.acquire(blocking=False):
        return False
    s = e = None
    if t["kind"] == "series":
        r = picks.resume(tid)
        if r:
            s, e = r[0], r[1]
            eps = [tuple(x[:2]) for x in _eps().get(tid, [])]
            if r[3] and r[2] / r[3] >= 0.92 and (s, e) in eps and eps.index((s, e)) + 1 < len(eps):
                s, e = eps[eps.index((s, e)) + 1]   # same rule as stream(): a finished episode -> the next one

    def go():
        try:
            r = provider.info(tid, t["title"], t["year"], t["kind"], s, e)
            if r and r.get("episodes") and not _eps().get(tid):
                save_eps(tid, r["episodes"])
        except Exception:
            pass
        finally:
            _warming.release()
    threading.Thread(target=go, daemon=True).start()
    return True


def stream(tid, s=None, e=None, fresh=False):
    """HLS URL for the app's own full-screen player, resuming where we left off (ledger.sqlite progress)."""
    t = picks.title(tid)
    if not t:
        return None
    pos = 0
    if not s:
        r = picks.resume(tid)
        if r:
            rs, re_, rpos, rdur = r
            done = rdur and rpos / rdur >= 0.92
            if t["kind"] == "series":
                s, e, pos = rs, re_, (0 if done else rpos)
                eps = [tuple(x[:2]) for x in _eps().get(tid, [])]
                if done and (s, e) in eps and eps.index((s, e)) + 1 < len(eps):
                    s, e = eps[eps.index((s, e)) + 1]
            elif not done:
                pos = rpos
    else:   # a chosen episode (or a reload after the link expired): resume inside it
        r = picks.position(tid, s, e)
        if r and r[1] and r[0] / r[1] < 0.92:
            pos = r[0]
    if not s and not fresh:   # a fresh Play from home (not next-episode / CH+ / picker / retries)
        picks.log_play(tid, t["title"])
    r = provider.info(tid, t["title"], t["year"], t["kind"], s, e, fresh=fresh)
    if not r:
        return None
    if r["episodes"]:
        save_eps(tid, r["episodes"])
        if (r["s"], r["e"]) != (s, e):
            pos = 0
    name = next((x[2] for x in r["episodes"] if x[:2] == [r["s"], r["e"]]), "")
    out = {"ok": True, "file": r["file"], "kind": t["kind"], "title": t["title"],
           "s": r["s"], "e": r["e"], "ep_name": name, "pos": pos, "episodes": r["episodes"], "subs": r.get("subs") or []}
    if t["kind"] == "series" and r["s"]:   # where the end credits start (credits.py reads the stream)
        out["credits"] = credits_of(tid, r["s"], r["e"], r["file"])
    return out


# ---- HLS proxy: a TV browser (Samsung) or tablet enforces CORS, so hls.js can't load a playlist from a host that sends no
# CORS headers. Browsers load the playlist and segments through here instead; URIs in it are rewritten to come back
# through the proxy. Only hosts in your library (and hosts their playlists point to) are fetched. The LG app loads directly.
_hls_hosts = set()


def _hls_rewrite(text, base):
    def prox(u):
        full = urllib.parse.urljoin(base, u)
        _hls_hosts.add(urllib.parse.urlparse(full).netloc)
        return "/hlsp?u=" + urllib.parse.quote(full, safe="")
    out, segs = [], []
    for line in text.splitlines():
        t = line.strip()
        if t and not t.startswith("#"):
            full = urllib.parse.urljoin(base, t)
            segs.append(full)
            out.append(prox(t))
        elif t.startswith("#") and 'URI="' in t:
            out.append(re.sub(r'URI="([^"]+)"', lambda m: 'URI="' + prox(m.group(1)) + '"', line))
        else:
            out.append(line)
    return "\n".join(out) + "\n", segs


# (Samsung stalls, bufferStalledError): one pooled keep-alive session to the CDN (no new TLS per segment),
# and after each segment the next few are fetched ahead into a small memory cache, so the TV over the Wi-Fi extender
# never waits on the CDN round trip.
_hls_sess = None
_hls_next = {}            # segment url -> next segment urls (from the media playlist)
_hls_cache = {}           # segment url -> (content type, bytes)
_hls_order = []
_hls_busy = set()
_hls_lk = threading.Lock()
HLS_CACHE_MAX = 30        # ~30 x 1-2 MB
HLS_AHEAD = 3


def _hls_session():
    global _hls_sess
    if _hls_sess is None:
        import requests
        from requests.adapters import HTTPAdapter
        _hls_sess = requests.Session()
        _hls_sess.mount("https://", HTTPAdapter(pool_connections=8, pool_maxsize=8))
    return _hls_sess


def _hls_put(u, ctype, body):
    with _hls_lk:
        if u not in _hls_cache:
            _hls_order.append(u)
        _hls_cache[u] = (ctype, body)
        while len(_hls_order) > HLS_CACHE_MAX:
            _hls_cache.pop(_hls_order.pop(0), None)


def _hls_prefetch(u):
    for nu in _hls_next.get(u, [])[:HLS_AHEAD]:
        with _hls_lk:
            if nu in _hls_cache or nu in _hls_busy:
                continue
            _hls_busy.add(nu)
        try:
            r = _hls_session().get(nu, timeout=30)
            if r.status_code == 200:
                _hls_put(nu, r.headers.get("Content-Type") or "video/mp2t", r.content)
        except Exception:
            pass
        finally:
            with _hls_lk:
                _hls_busy.discard(nu)


def hls_proxy(u):
    """(status, content type, body) for one playlist or segment URL of a known host."""
    p = urllib.parse.urlparse(u or "")
    if p.scheme not in ("http", "https") or p.netloc not in provider.hosts() | _hls_hosts:
        return 400, "text/plain", b"host is not in the library"
    with _hls_lk:
        hit = _hls_cache.get(u)
    if hit is None:
        for _ in range(20):   # a prefetch of this very segment is running: wait for it instead of a second download
            with _hls_lk:
                busy = u in _hls_busy
            if not busy:
                break
            time.sleep(0.1)
        with _hls_lk:
            hit = _hls_cache.get(u)
    if hit is not None:
        threading.Thread(target=_hls_prefetch, args=(u,), daemon=True).start()
        return 200, hit[0], hit[1]
    r = _hls_session().get(u, timeout=30)
    if r.status_code != 200:
        return r.status_code, "text/plain", b"upstream error"
    body = r.content
    ctype = r.headers.get("Content-Type") or "application/octet-stream"
    if "mpegurl" in ctype.lower() or body[:7] == b"#EXTM3U":
        text, segs = _hls_rewrite(body.decode("utf-8", "replace"), r.url)
        media = [x for x in segs if ".m3u8" not in x.split("?")[0]]
        if len(_hls_next) > 20000:
            _hls_next.clear()
        for k, x in enumerate(media):   # media playlist: remember the order for read-ahead
            _hls_next[x] = media[k + 1:k + 1 + HLS_AHEAD]
        return 200, "application/vnd.apple.mpegurl", text.encode()
    threading.Thread(target=_hls_prefetch, args=(u,), daemon=True).start()
    return 200, ctype, body


def _applog(m):
    with (STATE / "app.log").open("a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + m + "\n")


_cred_files = {}   # (id, s, e) -> last HLS link, for /api/credits polls


def credits_of(tid, s, e, file=None):
    """{"start": seconds or None, "pending": bool}. Starts the detection (once per episode, in the background) when a
    stream URL is known. The player asks again through /api/credits until pending is False."""
    try:
        c = credits.get(tid, s, e)
        if c and (c.get("start") is not None or time.time() - c.get("at", 0) < 86400):
            st, du = c.get("start"), c.get("dur") or 0
            if st is not None and du and du - st > max(480.0, 0.15 * du):   # too early to be the credits
                _applog(f"credits {tid} s{s}e{e}: {st} of {du} ignored (lead {du - st:.0f} s); card in the last 30-60 s")
                st = None
            return {"start": st, "pending": False}
        if file and ".m3u8" not in file.split("?")[0]:   # the detector reads HLS segments only
            return {"start": None, "pending": False}
        if file:
            if file.startswith("/"):
                file = f"http://127.0.0.1:{config.PORT}{file}"
            _cred_files[(tid, s, e)] = file
        else:   # /api/credits poll: the link stream() saw last
            file = _cred_files.get((tid, s, e))
        if file:
            credits.ensure(tid, s, e, file, _applog)
            return {"start": None, "pending": True}
    except Exception as ex:
        _applog(f"credits {tid} s{s}e{e}: {type(ex).__name__}: {ex}"[:200])
    return {"start": None, "pending": False}


_sub_cache = {}   # subtitle URL -> vtt bytes (/api/sub)

# ---- /api/home cache: built in the background, the last good copy is always served at once ----------
def _new_home():
    return {"body": b"", "gz": b"", "at": 0, "key": None, "hero": [], "obj": None}


_homes = {None: _new_home()}   # one served home per viewer; picks.USERS adds the rest
for _u in picks.USERS:
    _homes[_u] = _new_home()


def _hc():
    """The current viewer's home cache (picks.set_user decides who)."""
    return _homes[picks.user()]


def _home_file():
    return STATE / ("profiles/" + picks.user() if picks.user() else "") / "home.json"


_hl = threading.Lock()
_dirty = threading.Event()
WATCH = [STATE / n for n in ("picks.sqlite", "episodes.json", "meta.sqlite-wal", "crew.sqlite")] + [provider.LIBRARY]


def _set_home(body):
    _hc().update(body=body, gz=gzip.compress(body, 5), at=time.time())


def _load_home():
    try:
        _set_home(_home_file().read_bytes())
        _hc()["obj"] = json.loads(_hc()["body"])
        _hc()["hero"] = [h["id"] for h in _hc()["obj"].get("hero", [])]
    except Exception:
        pass


def drop_title(tid):
    """Watched / rated / auto-watched: take the title out of the served copies at once (the full rebuild follows), so a
    refill right after never brings it back."""
    with _hl:
        if not _hc()["obj"]:
            return
        home.drop(_hc()["obj"], tid)
        _set_home(json.dumps(_hc()["obj"], separators=(",", ":")).encode())
    _mark_dirty()


def _mark_dirty(u="cur"):
    """This viewer's home needs a rebuild (u=None: every viewer)."""
    _dirty_users.update(_homes if u is None else [picks.user() if u == "cur" else u])
    _dirty.set()


_dirty_users = set()


def _key():
    out = [time.strftime("%Y-%m-%d")]
    for f in WATCH:
        try:
            out.append(f.stat().st_mtime)
        except OSError:
            out.append(0)
    return tuple(out)


_progress_dirty = {}   # viewer -> last Continue-watching refresh while playing


def build_home():
    t = time.time()
    h = home.build(home.MetaDeco())
    body = json.dumps(h, separators=(",", ":")).encode()
    f = _home_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp"); tmp.write_bytes(body); tmp.replace(f)
    with _hl:
        _set_home(body)
        _hc().update(obj=h, hero=[x["id"] for x in h["hero"]])
    rated = [r[0] for r in picks.ledger().execute("select id from seen where liked is not null order by at desc limit 200")]
    meta.want(rated + home.want_ids(h))   # liked / disliked first: their cast feeds the taste bonus
    threading.Thread(target=_studio_fill, args=(home.want_ids(h),), daemon=True).start()
    return time.time() - t


_studio_busy = threading.Lock()


def _studio_fill(ids):
    """fetch the studio badge for titles that have none yet (the next build shows them)."""
    if not _studio_busy.acquire(blocking=False):
        return
    try:
        import studio
        have = studio.load()
        new = studio.fill([t for t in ids if t not in have])
        if new:
            _mark_dirty(None)
    except Exception:
        pass
    finally:
        _studio_busy.release()


def home_loop():
    """Rebuild when a source file changes, after a rating / watched / progress, and at least every 10 min. At most one
    build per 15 s."""
    last = {}
    while True:
        _dirty.wait(30)
        _dirty.clear()
        if not picks.DB.exists():
            continue   # first run: "python picks.py refresh" is still loading the IMDb data
        k = _key()
        for u in list(_homes):   # each viewer's home from its own ledger
            picks.set_user(u)
            dirty = u in _dirty_users
            if dirty or k != _hc()["key"] or time.time() - last.get(u, 0) > 600 or not _hc()["body"]:
                _dirty_users.discard(u)
                try:
                    dt = build_home()
                    _hc()["key"] = k
                    with (STATE / "app.log").open("a", encoding="utf-8") as f:
                        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + f"home built {dt:.1f}s" + (f" [{u}]" if u else "") + "\n")
                except Exception as ex:
                    with (STATE / "app.log").open("a", encoding="utf-8") as f:
                        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + f"home build failed {type(ex).__name__}: {ex}" + (f" [{u}]" if u else "") + "\n")
                last[u] = time.time()
        picks.set_user(None)
        time.sleep(15)


def _item_of(tid, deco):
    t = picks.title(tid)
    if not t:
        return None
    import sqlite3
    r = sqlite3.connect(picks.DB).execute(f"select {picks.COLS} from t where id=?", (tid,)).fetchone()
    return home.to_item(picks._item(*r[:8]), deco) if r else None


def details(tid):
    m = meta.get(tid, fetch_missing=True)
    deco = home.MetaDeco()
    seen = {r[0] for r in picks.ledger().execute("select id from seen")}
    sim = []
    for s_id in m.get("similar") or []:
        if s_id in seen or not picks.in_library({"id": s_id}):
            continue
        st = picks.title(s_id)
        if not st:
            continue
        it = _item_of(s_id, deco)
        if it:
            sim.append(it)
        if len(sim) >= 12:
            break
    t = picks.title(tid) or {}
    import sqlite3
    g = sqlite3.connect(picks.DB).execute("select genres from t where id=?", (tid,)).fetchone()
    eps = _eps().get(tid) or []
    seasons = m.get("seasons") or (max(x[0] for x in eps) if eps else None)
    return {"id": tid, "title": t.get("title"), "year": t.get("year"), "kind": t.get("kind"),
            "overview": meta.overview(tid), "cast": m.get("cast") or [], "director": m.get("director"),
            "runtime": m.get("runtime"), "certificate": m.get("certificate"),
            "genres": [x for x in ((g or [""])[0] or "").split(",") if x], "similar": sim,
            "trailer": meta.trailer(tid), "seasons": seasons if t.get("kind") == "series" else None,
            "backdrop": f"/img?id={tid}&t=backdrop" if meta.backdrop_src(tid) else None,
            "logo": f"/img?id={tid}&t=logo" if meta.has_logo(tid) else None}


class H(SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.1"   # keep-alive: the TV loads hundreds of images over a few connections
    def __init__(self, *a, **k):
        super().__init__(*a, directory=str(WEB), **k)

    def _json(self, obj, code=200):
        self._bytes(json.dumps(obj).encode(), code=code)

    def _bytes(self, body, gz=None, code=200, ctype="application/json", cache="no-store", compress=True):
        if gz is None and compress and len(body) > 2048 and "gzip" in (self.headers.get("Accept-Encoding") or ""):
            gz = gzip.compress(body, 5)
        use_gz = gz is not None and "gzip" in (self.headers.get("Accept-Encoding") or "")
        out = gz if use_gz else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", cache)
        if use_gz:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def _q(self, k, default=""):
        return (urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get(k) or [default])[0]

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _id(self):
        tid = (urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("id") or [""])[0]
        return tid if tid.startswith("tt") and tid[2:].isdigit() else ""

    def _viewer(self):
        """?p=<name> or the mnp cookie (set by opening /<name>) picks the viewer; nothing = the default viewer."""
        u = self._q("p", "")
        if not u:
            m = re.search(r"(?:^|;\s*)mnp=([a-z]+)", self.headers.get("Cookie") or "")
            u = m.group(1) if m else ""
        if not u and self._samsung():   # a Samsung TV can have its own default profile
            u = config.SAMSUNG_PROFILE
        picks.set_user(u or None)

    def _samsung(self):
        return bool(re.search(r"Tizen|SMART-TV|SamsungBrowser", self.headers.get("User-Agent") or ""))

    def end_headers(self):
        if getattr(self, "_set_cookie", None):
            self.send_header("Set-Cookie", self._set_cookie)
            self._set_cookie = None
        super().end_headers()

    def do_POST(self):
        self._viewer()
        path = self.path.split("?")[0]
        tid = self._id()
        n = int(self.headers.get("Content-Length") or 0)
        if n:
            self.rfile.read(n)   # keep-alive: drain any body
        if path == "/api/seen" and tid:
            ok = picks.mark(tid)
            if ok:
                drop_title(tid)
            return self._json({"ok": ok})
        if path == "/api/rate" and tid:   # Watched + thumbs up (v=1) / down (v=-1); v=0 = watched, no rating
            v = (urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("v") or ["0"])[0]
            ok = picks.rate(tid, int(v)) if v in ("1", "-1") else picks.mark(tid, "watched")
            if ok:
                drop_title(tid)
            return self._json({"ok": ok})
        if path == "/api/later" and tid:   # v=1 star = Watch later (gone from the browse rows), v=0 = off the list
            v = (urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("v") or ["1"])[0]
            ok = picks.later_set(tid, v != "0")
            if ok:
                drop_title(tid)   # out of every served row at once; the rebuild puts it in (or out of) the Watch later row
            return self._json({"ok": ok})
        if path == "/api/dismiss" and tid:   # Dismiss on a "New episodes" tile = gone for good
            ok = picks.dismiss(tid)
            if ok:
                drop_title(tid)
            return self._json({"ok": ok})
        if path == "/api/log":   # client-side errors from the TV app
            m = (urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("m") or [""])[0][:300]
            with (STATE / "app.log").open("a", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + m + "\n")
            return self._json({"ok": True})
        if path == "/api/progress" and tid:
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            g = lambda k: float((q.get(k) or ["0"])[0] or 0)
            is_seen = lambda: bool(picks.ledger().execute("select 1 from seen where id=?", (tid,)).fetchone())
            was = is_seen()
            picks.save_progress(tid, int(g("s")), int(g("e")), g("t"), g("d"))
            if not was and is_seen():
                drop_title(tid)   # auto-watched just now
            elif time.time() - _progress_dirty.get(picks.user(), 0) > 120:   # Continue watching: refresh at most every 2 min while playing
                _progress_dirty[picks.user()] = time.time()
                _mark_dirty()
            return self._json({"ok": True})
        self.send_error(404)

    def do_GET(self):
        self._viewer()
        path = self.path.split("?")[0]
        if path == "/api/ping":   # the LG app looks for this when the PC's address changed
            return self._json({"app": "movie-night"})
        if path.startswith("/media/"):
            return self._media(urllib.parse.unquote(path[7:]))
        if path == "/api/warm":   # More info open -> fetch the stream link early, no play logged
            return self._json({"ok": warm(self._id()) if self._id() else False})
        if path == "/api/stream":
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            si, ei = (int((q.get(k) or ["0"])[0] or 0) or None for k in ("s", "e"))
            try:
                r = stream(self._id(), si, ei, fresh=bool(q.get("fresh"))) if self._id() else None
            except Exception as ex:
                r = {"ok": False, "error": f"{type(ex).__name__}: {ex}"[:200]}
            return self._json(r or {"ok": False, "error": "not in the library"})
        if path == "/hlsp":   # HLS through the PC for browsers that enforce the CDN's CORS (Samsung, tablets)
            try:
                code, ctype, body = hls_proxy(self._q("u", ""))
            except urllib.error.HTTPError as ex:
                code, ctype, body = ex.code, "text/plain", b"upstream error"
            except Exception as ex:
                code, ctype, body = 502, "text/plain", type(ex).__name__.encode()
            return self._bytes(body, code=code, ctype=ctype, compress=False)
        if path == "/api/credits":   # where this episode's end credits start (the player polls while pending)
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            si, ei = (int((q.get(k) or ["0"])[0] or 0) for k in ("s", "e"))
            r = credits_of(self._id(), si, ei) if self._id() and si else {"start": None, "pending": False}
            return self._json(dict(r, ok=True))
        if path == "/api/voice":   # phone / speaker shortcut: ?k=<voice_token>&q=play Breaking Bad
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if not config.VOICE_TOKEN or (q.get("k") or [""])[0] != config.VOICE_TOKEN:
                return self._json({"ok": False, "error": "bad key"}, 403)
            import voice
            return self._json(voice.handle((q.get("q") or [""])[0]))
        if path == "/api/genre":   # genre page: latest movies + series in one genre
            try:
                gp = home.genre_page(self._q("g", ""), home.MetaDeco())
                miss = [i["id"] for i in gp.get("movies", []) + gp.get("series", []) if not i.get("studio")]
                if miss:   # badges for these come on the next open
                    threading.Thread(target=_studio_fill, args=(miss,), daemon=True).start()
                return self._json(gp)
            except Exception as ex:
                return self._json({"movies": [], "series": [], "error": f"{type(ex).__name__}: {ex}"[:200]})
        if path == "/api/sub":   # subtitle file for the player, .srt converted to .vtt
            u = self._q("u", "")
            if not provider.has_sub(u):
                return self._json({"error": "not a subtitle in the library"}, 400)
            try:
                body = _sub_cache.get(u)
                if body is None:
                    if u.startswith("/media/"):
                        body = provider.media_path(urllib.parse.unquote(u[7:])).read_bytes()
                    else:
                        body = urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}),
                                                      timeout=20).read()
                    if not body.lstrip(b"\xef\xbb\xbf").startswith(b"WEBVTT"):   # .srt: commas -> dots, add the header
                        body = b"WEBVTT\n\n" + re.sub(rb"(\d\d:\d\d:\d\d),(\d\d\d)", rb"\1.\2", body)
                    if len(_sub_cache) > 40:
                        _sub_cache.clear()
                    _sub_cache[u] = body
                return self._bytes(body, ctype="text/vtt; charset=utf-8", cache="max-age=3600")
            except Exception as ex:
                return self._json({"error": f"{type(ex).__name__}"}, 502)
        if path == "/api/search":   # search box + voice search in the TV app
            try:
                found = home.search(self._q("q", ""), home.MetaDeco())
                miss = [i["id"] for i in found if not i.get("studio")]
                if miss:
                    threading.Thread(target=_studio_fill, args=(miss,), daemon=True).start()
                return self._json({"items": found})
            except Exception as ex:
                return self._json({"items": [], "error": f"{type(ex).__name__}: {ex}"[:200]})
        if path == "/api/home":
            if not _hc()["body"]:
                return self._json({"generated": 0, "hero": [], "rows": [], "building": True})
            return self._bytes(_hc()["body"], _hc()["gz"])
        if path == "/api/details" and self._id():
            try:
                return self._json(details(self._id()))
            except Exception as ex:
                return self._json({"error": f"{type(ex).__name__}: {ex}"[:200]}, 500)
        if path == "/api/trailer" and self._id():
            try:
                return self._json({"url": meta.trailer(self._id())})
            except Exception:
                return self._json({"url": None})
        if path.startswith("/studio/") and path.endswith(".png"):   # studio logo beside the genres
            import studio
            f = studio.logo_path(path[8:-4])
            if not f:
                return self._bytes(b'{"error":"no logo"}', code=404, cache="max-age=600")
            return self._bytes(f.read_bytes(), compress=False, ctype="image/png", cache="public, max-age=2592000")
        if path == "/img":
            tid, t = self._id(), self._q("t", "poster")
            f = meta.image(tid, t, self._q("w", "480")) if tid and t in ("poster", "backdrop", "logo") else None
            if not f:
                return self._bytes(b'{"error":"no image"}', code=404, cache="max-age=600")
            return self._bytes(f.read_bytes(), compress=False,
                               ctype="image/png" if f.suffix == ".png" else "image/jpeg",
                               cache="public, max-age=2592000, immutable")
        if path == "/api/episodes":   # season / episode picker
            tid = self._id()
            eps = _eps().get(tid) if tid else None
            if tid and not eps:
                try:
                    eps = provider.episodes(tid)
                except Exception:
                    eps = []
                if eps:
                    save_eps(tid, eps)
            r = picks.resume(tid) if tid else None
            return self._json({"ok": bool(eps), "episodes": eps or [], "s": r[0] if r else 0, "e": r[1] if r else 0})
        if path.startswith("/poster/"):
            tid = path.rsplit("/", 1)[-1]
            p = poster(tid) if tid.startswith("tt") else {}
            if p.get("img"):
                self.send_response(302)
                self.send_header("Location", p["img"])
                self.send_header("Cache-Control", "max-age=604800")
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self.send_error(404)
            return
        if path == "/api/info":
            p = poster(self._id()) if self._id() else {}
            return self._json(p)
        if path in ("/", "/movies", "/tv"):
            self.path = "/movies.html"
        elif path.strip("/") in picks.USERS:   # /<name> = that profile on this device from now on
            u = path.strip("/")
            self._set_cookie = f"mnp={u}; Path=/; Max-Age=315360000"
            picks.set_user(u)
            _applog(f"profile open {u} " + (self.headers.get("User-Agent") or "")[:80])
            self.path = "/movies.html"
        elif path == "/hls.min.js":
            pass
        else:
            self.send_error(404)
            return
        super().do_GET()

    def _media(self, rel):
        """A file from media_dir, with Range support (seeking in MP4s)."""
        f = provider.media_path(rel)
        if not f or not f.is_file():
            return self.send_error(404)
        size, a, b = f.stat().st_size, 0, f.stat().st_size - 1
        m = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range") or "")
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                a, b = int(m.group(1)), min(int(m.group(2) or b), b)
            else:
                a = max(0, size - int(m.group(2)))
            if a > b:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                return self.end_headers()
        self.send_response(206 if m else 200)
        if m:
            self.send_header("Content-Range", f"bytes {a}-{b}/{size}")
        ctype = {".m3u8": "application/vnd.apple.mpegurl", ".ts": "video/mp2t", ".vtt": "text/vtt"}.get(f.suffix.lower())
        self.send_header("Content-Type", ctype or mimetypes.guess_type(f.name)[0] or "application/octet-stream")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(b - a + 1))
        self.end_headers()
        left = b - a + 1
        try:
            with f.open("rb") as fh:
                fh.seek(a)
                while left > 0:
                    chunk = fh.read(min(left, 262144))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (ConnectionError, TimeoutError):
            self.close_connection = True   # the player seeked or closed

    def log_message(self, *a):
        pass


def episodes_loop():
    """Every 10 min: series in the library whose episode list grew. A longer list (never a shorter one) goes to
    episodes.json, which rebuilds the home: a finished series with new episodes jumps to the top."""
    has_dates = lambda l: sum(1 for x in l if len(x) > 3 and x[3])
    while True:
        for tid in provider.series_ids():
            try:
                eps = provider.episodes(tid)
            except Exception:
                eps = []
            old = _eps().get(tid) or []
            if eps and (len(eps) > len(old) or (len(eps) == len(old) and has_dates(eps) > has_dates(old))):
                save_eps(tid, eps)
                _applog(f"episodes {tid} {len(old)} -> {len(eps)}")
        time.sleep(600)


def library_loop():
    """Library titles that IMDb's table lacks get a row in it, at start and whenever the library file changes."""
    last = None
    while True:
        try:
            m = provider.LIBRARY.stat().st_mtime if provider.LIBRARY.exists() else 0
            if picks.DB.exists() and (m, picks.DB.stat().st_ino) != last:
                import sqlite3
                picks.add_library(sqlite3.connect(picks.DB))
                last = (m, picks.DB.stat().st_ino)
                _mark_dirty(None)
        except Exception as ex:
            _applog(f"library: {type(ex).__name__}: {ex}"[:200])
        time.sleep(15)


if __name__ == "__main__":
    STATE.mkdir(exist_ok=True)
    for _u in list(_homes):   # every viewer's last good home, served at once
        picks.set_user(_u); _load_home()
    picks.set_user(None)
    threading.Thread(target=home_loop, daemon=True).start()
    threading.Thread(target=lambda: meta.prewarm_loop(lambda: _homes[None]["hero"]), daemon=True).start()
    threading.Thread(target=library_loop, daemon=True).start()
    threading.Thread(target=episodes_loop, daemon=True).start()
    if not picks.DB.exists():
        print("No IMDb data yet. Run: python picks.py refresh")
    print(f"Movie Night: http://{config.pc_ip()}:{config.PORT}/tv")
    ThreadingHTTPServer(("0.0.0.0", config.PORT), H).serve_forever()
