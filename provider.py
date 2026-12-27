"""Where the video comes from. THIS IS THE FILE TO REPLACE to connect Movie Night to your own system.

The app knows titles by IMDb id. Everything it needs from a video source is in the functions below. This version reads
library.json, which maps IMDb ids to files or stream addresses you have the right to play:

  {"tt1254207": {"kind": "movie", "title": "Big Buck Bunny", "year": 2008, "mins": 10, "genres": "animation,comedy",
                 "file": "https://.../master.m3u8",
                 "subs": [{"label": "English", "file": "bunny/en.srt"}]},
   "tt0000001": {"kind": "series", "title": "My Show", "year": 2024, "genres": "drama",
                 "episodes": [{"s": 1, "e": 1, "name": "Pilot", "date": "2024-01-05", "file": "my-show/s01e01.mp4"}]}}

"file" is an http(s) address or a path inside media_dir (config.json). HLS (.m3u8) and MP4 play on the TVs.
The newest titles go at the end of the file: they show first in "New in your library".
"""
import json, threading, urllib.parse

import config

LIBRARY = config.LIBRARY
_mem = {"m": None, "v": {}}
_lock = threading.Lock()


def _lib():
    """library.json, re-read when it changes. A file that is broken mid-edit keeps the last good copy."""
    try:
        m = LIBRARY.stat().st_mtime
    except OSError:
        return {}
    with _lock:
        if m != _mem["m"]:
            try:
                _mem["v"] = json.loads(LIBRARY.read_text(encoding="utf-8"))
                _mem["m"] = m
            except ValueError as ex:
                print(f"{LIBRARY.name} is not valid JSON: {ex}")
                _mem["m"] = m
        return _mem["v"]


def _addr(f):
    """Library "file" -> what the player gets: http(s) as is, a local path as /media/<path>."""
    return f if f.startswith(("http://", "https://")) else "/media/" + urllib.parse.quote(f.replace("\\", "/"))


# ---- what the app calls ----------------------------------------------------------------------------------------------
def status(tid):
    """True when the title can be played."""
    return tid in _lib()


def newest():
    """IMDb ids, newest addition first, for the "New in your library" row."""
    return list(_lib())[::-1]


def series_ids():
    return [t for t, x in _lib().items() if x.get("kind") == "series"]


def episodes(tid):
    """[[season, episode, name, "YYYY-MM-DD" or ""], ...] in order."""
    eps = (_lib().get(tid) or {}).get("episodes") or []
    return sorted([x["s"], x["e"], x.get("name", ""), x.get("date", "")] for x in eps)


def info(tid, title, year, kind, s=None, e=None, fresh=False):
    """The stream for a movie or an episode, or None when the library doesn't have it:
    {"file": address, "s": season, "e": episode, "episodes": [...], "subs": [{"label", "file"}]}.
    No episode asked for, or one that doesn't exist = the first one. fresh = the player says the last address died."""
    x = _lib().get(tid)
    if not x:
        return None
    if x.get("kind") != "series":
        return {"file": _addr(x["file"]), "s": None, "e": None, "episodes": [], "subs": _subs(x)}
    eps = sorted(x.get("episodes") or [], key=lambda p: (p["s"], p["e"]))
    if not eps:
        return None
    ep = next((p for p in eps if (p["s"], p["e"]) == (s, e)), eps[0])
    return {"file": _addr(ep["file"]), "s": ep["s"], "e": ep["e"], "episodes": episodes(tid), "subs": _subs(ep)}


# ---- helpers for the server ------------------------------------------------------------------------------------------
def _subs(x):
    return [{"label": t["label"], "file": _addr(t["file"])} for t in x.get("subs") or []]


def _all_parts():
    for x in _lib().values():
        yield x
        yield from x.get("episodes") or []


def has_sub(u):
    """Only subtitle files that are in the library are ever fetched."""
    return any(t["file"] == u for x in _all_parts() for t in _subs(x))


def hosts():
    """Hosts the HLS proxy may fetch from."""
    return {urllib.parse.urlparse(x["file"]).netloc for x in _all_parts() if x.get("file", "").startswith("http")}


def media_path(rel):
    """A file inside media_dir, or None (never outside it)."""
    if not config.MEDIA_DIR:
        return None
    root = config.MEDIA_DIR.resolve()
    f = (root / rel).resolve()
    return f if f.is_relative_to(root) else None


def title_rows():
    """(id, kind, title, year, mins, genres, rating, votes) for titles IMDb's table may lack (picks.add_library)."""
    return [(t, x.get("kind", "movie"), x.get("title", t), x.get("year"), x.get("mins"), x.get("genres", "").lower(),
             x.get("rating") or 0, x.get("votes") or 0) for t, x in _lib().items()]
