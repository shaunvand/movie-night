"""End-credits detection for the Movie Night player.

Streams rarely carry credits or chapter markers, and a fixed rule (last 2% of the runtime) can fire minutes late. So the
PC looks at the stream itself: one frame from the head of every 6 s segment in the tail of the episode (HTTP Range,
about 150 KB each, every second one, lowest rendition, one request at a time), and finds where the picture first
turns into "text on black" for 20+ s. The segments around that point are then read at 1 frame/s to place the start within about a second.

    detect(master_url)        -> {"start": seconds | None, "dur": seconds, "why": str, ...}
    get(tid, s, e)            -> cached result or None
    ensure(tid, s, e, url)    -> start a background detection once per episode (state\\credits.json)
    python credits.py <master.m3u8 url> [sheet.jpg]     manual run; the sheet shows the frames around the start

Nothing found (credits over the picture, a sitcom tag, a broken stream) -> start None, and the player falls back to
its old 2% rule. A wrong early start would cut an ending short, so the rules are strict: the run must be text on
black for at least 20 s, and the last 2 minutes of the file must hold text on black too.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
STORE = HERE / "state" / "credits.json"
W, H = 320, 180
HEAD_BYTES = 160_000          # enough for the first key frame of a 360p segment
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}
PACE = 0.35                   # seconds between requests to the stream host
_pace, _last = threading.Lock(), [0.0]
_NOWIN = 0x08000000 | 0x00004000 if sys.platform == "win32" else 0   # no console window, below-normal priority


def _get(url, rng=None, timeout=25):
    """One polite GET. Stream hosts can answer 429 to bursts, and the player uses the same host, so requests
    are spaced (PACE) and a 429 waits and retries."""
    h = dict(UA)
    if rng:
        h["Range"] = f"bytes=0-{rng - 1}"
    for attempt in range(4):
        with _pace:
            wait = _last[0] + PACE - time.time()
            if wait > 0:
                time.sleep(wait)
            _last[0] = time.time()
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout) as r:
                return r.read(rng) if rng else r.read()
        except urllib.error.HTTPError as ex:
            if ex.code != 429 or attempt == 3:
                raise
            time.sleep(4 + 4 * attempt)


def _playlist(master):
    """Lowest rendition of a master playlist -> [(start_s, dur_s, url)], total seconds."""
    txt = _get(master).decode("utf-8", "replace")
    lines = txt.splitlines()
    url = master
    if "#EXT-X-STREAM-INF" in txt:
        best = None
        for i, l in enumerate(lines):
            if l.startswith("#EXT-X-STREAM-INF") and i + 1 < len(lines):
                m = re.search(r"BANDWIDTH=(\d+)", l)
                bw = int(m.group(1)) if m else 0
                if best is None or bw < best[0]:
                    best = (bw, urllib.parse.urljoin(master, lines[i + 1].strip()))
        url = best[1]
        lines = _get(url).decode("utf-8", "replace").splitlines()
    segs, t, d = [], 0.0, None
    for l in lines:
        if l.startswith("#EXTINF:"):
            d = float(re.match(r"#EXTINF:([\d.]+)", l).group(1))
        elif l.startswith("#EXT-X-KEY") and "METHOD=NONE" not in l:
            raise ValueError("encrypted stream")
        elif l and not l.startswith("#") and d is not None:
            segs.append((t, d, urllib.parse.urljoin(url, l.strip())))
            t += d
            d = None
    return segs, t


def _frames(data, fps=None):
    """Gray WxH frames decoded from a (partial) segment: the first one, or one per 1/fps seconds."""
    vf = f"scale={W}:{H},format=gray"
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-i", "pipe:0"]
    cmd += ["-vf", f"fps={fps}," + vf] if fps else ["-frames:v", "1", "-vf", vf]
    cmd += ["-f", "rawvideo", "-threads", "1", "pipe:1"]
    try:
        out = subprocess.run(cmd, input=data, capture_output=True, timeout=40, creationflags=_NOWIN).stdout
    except Exception:
        return []
    n = W * H
    return [out[i:i + n] for i in range(0, len(out) - n + 1, n)]


def _score(fr):
    """(black, text, edge) for the middle band (letterbox bars left out) of one gray frame.
    black = share of pixels at the black level; text = share clearly brighter; edge = dark-to-light steps per lit
    pixel along the rows (letters are thin strokes: about 0.2-0.6; a lit face or a lamp in a night scene: under 0.08)."""
    import numpy as np
    a = np.frombuffer(fr, dtype=np.uint8).reshape(H, W)[int(H * 0.13):int(H * 0.87)].astype(np.int16)
    base = min(int(np.percentile(a, 3)), 30)           # limited-range video sits at 16
    black = float((a <= base + 8).mean())
    lit = a >= base + 28
    n = int(lit.sum())
    steps = int((lit[:, 1:] & ~lit[:, :-1]).sum())
    return black, n / lit.size, (steps / n if n else 0.0)


def _kind(sc):
    """'T' text on black, 'B' plain black (a fade), '.' picture."""
    black, text, edge = sc
    if black >= 0.985 and text < 0.0015:
        return "B"
    if black >= 0.72 and 0.0015 <= text <= 0.20 and edge >= 0.16:
        return "T"
    return "."


def _is_credit(sc):
    return _kind(sc) != "."


STRONG_BLACK = 0.93   # median black of a credits block's text frames (real credits ~0.98; a night scene
                      # with faces, Carrie S1E4 at 42:36, scored T but only ~0.81 black and fired the card 9.6 min early)


def _runs(kinds, times):
    """(i, j) of every run of 3+ non-picture frames spanning 20+ s with 2+ text frames."""
    n, out, i = len(kinds), [], 0
    while i < n - 2:
        if kinds[i] == "T":
            j = i
            while j < n and kinds[j] != ".":
                j += 1
            run = kinds[i:j]
            if len(run) >= 3 and times[min(j, n - 1)] - times[i] >= 20 and run.count("T") >= 2:
                out.append((i, j))
            i = max(j, i + 1)
        else:
            i += 1
    return out


def _find(kinds, times, dur, blacks=None):
    """Index of the first frame of the credits. Credits may be followed by a preview of the season and more
    credits (Carrie S1E1), so the run need not reach the end; but the last 2 minutes of the file must hold text on
    black too, or it is a dark scene with captions, not the credits.
    a run counts as the start only if its text frames sit on near-pure black (median >= STRONG_BLACK);
    a dimmer run counts only when it carries on to the end of the file. Any doubt lands LATE, never early."""
    n = len(kinds)
    if n < 8:
        return None
    last = [k for k, t in zip(kinds, times) if dur - t <= 120]
    if last and sum(1 for k in last if k == "T") >= max(1, len(last) * 0.3):
        runs = _runs(kinds, times)
        for i, j in runs:
            if blacks is None:
                return i
            tb = sorted(b for b, k in zip(blacks[i:j], kinds[i:j]) if k == "T")
            if tb and tb[len(tb) // 2] >= STRONG_BLACK:
                return i
        for i, j in runs:   # dim credits: only a block that runs to the end (a studio logo of up to 20 s may follow)
            e = j
            while e < n and kinds[e] == "." and dur - times[e] <= 20:
                e += 1
            if e >= n or dur - times[min(j, n - 1)] <= 32:
                return i
    # short credits (a sitcom: 15-30 s): a text-on-black run of 1-2 frames that reaches the end of the file
    e = n - 1
    while e >= 0 and kinds[e] == "." and dur - times[e] <= 20:   # a studio logo after the crawl
        e -= 1
    if e >= 0 and kinds[e] != "." and dur - times[e] <= 32:
        i = e
        while i > 0 and kinds[i - 1] != ".":
            i -= 1
        if "T" in kinds[i:e + 1]:
            return i
    return None


def detect(master, sheet=None):
    t0 = time.time()
    segs, dur = _playlist(master)
    if dur < 240 or len(segs) < 20:
        return {"start": None, "dur": dur, "why": "too short"}
    win = max(420.0, min(900.0, dur * 0.20))
    tail = [s for s in segs if s[0] >= dur - win]

    def head(seg):
        try:
            fr = _frames(_get(seg[2], HEAD_BYTES))
            return fr[0] if fr else None
        except Exception:
            return None
    coarse = tail[::2]                                 # every 12 s first; the skipped ones only near the start
    got = [(seg, fr) for seg, fr in ((seg, head(seg)) for seg in coarse) if fr]
    if len(got) < len(coarse) * 0.7:
        return {"start": None, "dur": dur, "why": f"only {len(got)}/{len(coarse)} frames", "retry": True}
    times = [seg[0] for seg, _ in got]
    scores = [_score(fr) for _, fr in got]
    kinds = [_kind(sc) for sc in scores]
    flags = [k != "." for k in kinds]
    i = _find(kinds, times, dur, [sc[0] for sc in scores])
    if i is None:
        return {"start": None, "dur": round(dur, 1), "why": "no text-on-black credits found", "secs": round(time.time() - t0, 1),
                "flags": "".join(kinds)}
    start = times[i]
    # refine: walk back through the segments before the first credit frame (the coarse pass skipped every other
    # one), reading each at 1 frame/s, until one starts with picture
    k = next(n for n, seg in enumerate(tail) if seg[0] == start)
    for seg in (tail[k - 1], tail[k - 2]) if k >= 2 else tail[max(0, k - 1):k]:
        try:
            frs = _frames(_get(seg[2]), fps=1)
        except Exception:
            break
        fine = [_is_credit(_score(fr)) for fr in frs]
        n = len(fine)
        while n > 0 and fine[n - 1]:
            n -= 1
        if n == len(fine):
            break                                      # this segment ends on picture
        start = seg[0] + n
        if n > 0:
            break                                      # the cut to black is inside this segment
    if dur - start < 8:
        return {"start": None, "dur": round(dur, 1), "why": "credits under 8 s", "secs": round(time.time() - t0, 1), "flags": "".join(kinds)}
    res = {"start": round(start, 1), "dur": round(dur, 1), "lead": round(dur - start, 1), "why": "text on black",
           "secs": round(time.time() - t0, 1), "flags": "".join(kinds)}
    if sheet:
        _sheet(sheet, got, flags, i, start)
    return res


def _sheet(path, got, flags, i, start):
    from PIL import Image, ImageDraw
    lo, hi = max(0, i - 12), min(len(got), i + 24)
    cols = 9
    rows = (hi - lo + cols - 1) // cols
    im = Image.new("RGB", (cols * (W + 4), rows * (H + 16)), (40, 40, 40))
    d = ImageDraw.Draw(im)
    for n, k in enumerate(range(lo, hi)):
        x, y = (n % cols) * (W + 4), (n // cols) * (H + 16)
        im.paste(Image.frombytes("L", (W, H), got[k][1]), (x, y))
        t = got[k][0][0]
        d.text((x + 2, y + H + 2), f"{int(t // 60)}:{int(t % 60):02d} {'CREDIT' if flags[k] else ''}{' <START' if k == i else ''}",
               fill=(255, 220, 0) if flags[k] else (200, 200, 200))
    im.save(path, quality=85)


# ---- cache + background runs (used by dashboard\server.py) -----------------------------------------------------------
_lock = threading.Lock()
_running = set()


def _load():
    try:
        return json.loads(STORE.read_text())
    except Exception:
        return {}


def get(tid, s, e):
    return _load().get(f"{tid}:{s}:{e}")


def _save(key, res):
    with _lock:
        d = _load()
        d[key] = res
        tmp = STORE.with_suffix(".tmp")
        tmp.write_text(json.dumps(d))
        for n in range(6):   # Windows: a reader can hold the file for a moment
            try:
                tmp.replace(STORE)
                break
            except PermissionError:
                time.sleep(0.2)


def ensure(tid, s, e, master, log=None):
    """Detect once per episode in a background thread. A None result is retried after a day (a better copy may come)."""
    key = f"{tid}:{s}:{e}"
    old = get(tid, s, e)
    if old and (old.get("start") is not None or time.time() - old.get("at", 0) < 86400):
        return
    with _lock:
        if key in _running or len(_running) >= 2:
            return
        _running.add(key)

    def go():
        try:
            res = detect(master)
        except Exception as ex:
            res = {"start": None, "why": f"{type(ex).__name__}: {ex}"[:120]}
        res.pop("flags", None)
        bad = res.pop("retry", False) or (res.get("start") is None and "dur" not in res)
        res["at"] = int(time.time()) - (86400 - 1800 if bad else 0)   # a failed run is tried again after 30 min, not a day
        try:
            _save(key, res)
            if log:
                log(f"credits {key}: start {res.get('start')} of {res.get('dur')} ({res.get('why')}, {res.get('secs')} s)")
        finally:
            with _lock:
                _running.discard(key)
    threading.Thread(target=go, daemon=True).start()


if __name__ == "__main__":
    r = detect(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
    print(json.dumps(r))
