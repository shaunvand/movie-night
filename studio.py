"""Studio / platform badge per title: the logo of the studio or platform that made it, beside the genres.

IMDb company credits (production + distribution) -> one brand key from BRANDS, else the first production company's
name as a text badge. Cache: state/studio.json {tid: key | "txt:<name>" | ""}. Logos: Wikimedia Commons PNG thumbs,
cached in state/studio_logo/<key>.png and served by the dashboard server at /studio/<key>.png.
    python studio.py fill        fetch credits for every title in meta.sqlite that has no badge yet
    python studio.py logos       download any missing logo PNGs
"""
import json, re, sqlite3, sys, threading, time, urllib.parse
from pathlib import Path

HERE = Path(__file__).parent
STATE = HERE / "state"
CACHE = STATE / "studio.json"
LOGOS = STATE / "studio_logo"
F = "titleType{id} companyCredits(first:40, filter:{categories:[\"production\",\"distribution\"]}){edges{node{company{companyText{text}} category{id} countries{id}}}}"

# key, label, regex on the company name, Commons logo file (None = text badge), dark=True if the logo is white
PLATFORMS = [
    ("netflix", "Netflix", r"^netflix", "Netflix 2015 logo.svg"),
    ("prime", "Prime Video", r"^amazon (prime video|studios|mgm studios|content services)|^prime video", "Amazon Prime Video logo.svg"),
    ("apple", "Apple TV+", r"^apple (tv|studios|original)", "Apple TV logo.svg"),
    ("hbo", "HBO", r"^(home box office|hbo)( \(hbo\))?$|^hbo (max|films|entertainment|documentary)", "HBO logo.svg"),
    ("disneyplus", "Disney+", r"^disney\+|^disney plus", "Disney+ 2024.svg"),
    ("hulu", "Hulu", r"^hulu", "Hulu logo (2017).svg"),
    ("paramountplus", "Paramount+", r"^paramount\+|^paramount plus", "Paramount+ logo.svg"),
    ("peacock", "Peacock", r"^peacock", None),
    ("crunchyroll", "Crunchyroll", r"^crunchyroll", "Crunchyroll 2024.svg"),
]
STUDIOS = [
    ("marvel", "Marvel Studios", r"^marvel (studios|entertainment)", "Marvel Studios logo.svg"),
    ("pixar", "Pixar", r"^pixar", "Pixar logo.svg"),
    ("lucasfilm", "Lucasfilm", r"^lucasfilm", "Lucasfilm logo.svg"),
    ("ghibli", "Studio Ghibli", r"^studio ghibli", "Studio Ghibli.svg"),
    ("disney", "Disney", r"^(walt )?disney( pictures| television| channel| television animation|$)", "Walt Disney Pictures text logo.svg"),
    ("a24", "A24", r"^a24", "A24 logo.svg"),
    ("blumhouse", "Blumhouse", r"^blumhouse", "Blumhouse Productions logo.svg"),
    ("searchlight", "Searchlight", r"^(fox )?searchlight", "Fox Searchlight Pictures 1997-2020.svg"),
    ("20th", "20th Century", r"^(20th|twentieth) century", "20th Century Studios.svg"),
    ("wb", "Warner Bros.", r"^warner (bros|brothers)", "Warner Bros. Pictures 2019.svg"),
    ("newline", "New Line", r"^new line", "New Line Cinema 2024.svg"),
    ("universal", "Universal", r"^universal (pictures|studios|television|content|cable)", "Universal Pictures 2021 (Blue).svg"),
    ("focus", "Focus Features", r"^focus features", "Focus Features.svg"),
    ("dreamworks", "DreamWorks", r"^dreamworks", "DreamWorks2016.svg"),
    ("illumination", "Illumination", r"^illumination", None),
    ("paramount", "Paramount", r"^paramount (pictures|television|network|players|animation)", "Paramount Pictures Logo 2025.svg"),
    ("columbia", "Columbia", r"^(columbia pictures|tristar|screen gems)", "Columbia Pictures.svg"),
    ("sony", "Sony Pictures", r"^sony pictures", "Sony Pictures logo.svg"),
    ("lionsgate", "Lionsgate", r"^lions ?gate", None),
    ("mgm", "MGM", r"^(metro-goldwyn-mayer|mgm)", "Metro-Goldwyn-Mayer logo.svg"),
    ("legendary", "Legendary", r"^legendary (pictures|entertainment|television)", "Legendary Entertainment logo.svg"),
    ("neon", "NEON", r"^neon( rated)?$", None),
    ("miramax", "Miramax", r"^miramax", "Miramax.svg"),
    ("studiocanal", "StudioCanal", r"^studio ?canal", "Studiocanal 2011 logo.svg"),
    ("bbc", "BBC", r"^(bbc|british broadcasting)", "BBC Logo 2021.svg"),
    ("channel4", "Channel 4", r"^channel 4|^channel four", "Channel 4 logo 2004.svg"),
    ("itv", "ITV", r"^itv", None),
    ("sky", "Sky", r"^sky( (uk|studios|atlantic|one|cinema|originals?))?$", "SKY Basic Logo.svg"),
    ("showtime", "Showtime", r"^showtime", "Showtime.svg"),
    ("starz", "Starz", r"^starz", "Starz 2022.svg"),
    ("amc", "AMC", r"^amc( studios| networks?| original)?$|^american movie classics", None),
    ("fx", "FX", r"^fx( productions| networks?)?$", None),
    ("cbs", "CBS", r"^cbs( studios| television| films| productions|$)", "CBS 1941.svg"),
    ("nbc", "NBC", r"^(nbc|national broadcasting)", "NBC 2023 white logo.svg"),
    ("abc", "ABC", r"^(abc|american broadcasting)( signature| studios|$)", "ABC 2021 Invert.svg"),
    ("fox", "FOX", r"^fox (broadcasting|television|network)|^fox$", "Fox Broadcasting Company logo (2019).svg"),
    ("cw", "The CW", r"^the cw", None),
    ("nickelodeon", "Nickelodeon", r"^nickelodeon", "Nickelodeon 1982.svg"),
    ("cartoonnetwork", "Cartoon Network", r"^cartoon network", "Cartoon Network logo (1992-2004).svg"),
    ("adultswim", "Adult Swim", r"^(adult swim|williams street)", "Adult Swim 2001.svg"),
    ("toho", "Toho", r"^toho", "Toho Logo.svg"),
    ("mappa", "MAPPA", r"^mappa", "MAPPA Logo.svg"),
    ("aniplex", "Aniplex", r"^aniplex", "Aniplex logo.svg"),
    ("canalplus", "Canal+", r"^canal\+", "Logo Canal+ 1984.svg"),
]
BRANDS = {k: {"label": l, "file": f} for k, l, _, f in PLATFORMS + STUDIOS}
WHITE_LOGO = {"nbc", "abc"}   # white artwork: shown on a dark pill
_P = [(k, re.compile(r, re.I)) for k, _, r, _ in PLATFORMS]
_S = [(k, re.compile(r, re.I)) for k, _, r, _ in STUDIOS]
_lock = threading.Lock()
_mem = {"m": None, "v": {}}


def _match(name, table):
    for k, rx in table:
        if rx.search(name.strip()):
            return k
    return None


def pick(credits, series=False):
    """credits: [(category, name, [countries])] in IMDb order -> brand key, "txt:<name>" or "".
    Series: the network / platform that airs it first (HBO, Netflix...). Movies: the studio that made it, unless a
    platform produced it; a platform only via distribution if it is the FIRST US/worldwide distributor (Amazon rentals
    of Oppenheimer must not win over Universal)."""
    prod = [n for c, n, _ in credits if c == "production"]
    dist_us = [n for c, n, cc in credits if c == "distribution" and "US" in cc] +               [n for c, n, cc in credits if c == "distribution" and (not cc or ("XWW" in cc and "US" not in cc))]
    for n in prod:                       # a platform original (Netflix, Amazon, Apple...)
        k = _match(n, _P)
        if k:
            return k
    if series:
        for n in dist_us[:3]:   # the US network that airs it
            k = _match(n, _P) or _match(n, _S)
            if k:
                return k
    for n in prod:                       # the studio that made it
        k = _match(n, _S)
        if k:
            return k
    for n in dist_us[:3]:
        k = (_match(n, _P) if n == (dist_us[0] if dist_us else None) else None) or _match(n, _S)
        if k:
            return k
    return ("txt:" + prod[0][:28]) if prod else ""


def _credits(d):
    return [(e["node"]["category"]["id"], e["node"]["company"]["companyText"]["text"],
             [c["id"] for c in e["node"].get("countries") or []])
            for e in ((d.get("companyCredits") or {}).get("edges") or [])]


def load():
    try:
        m = CACHE.stat().st_mtime
    except OSError:
        return {}
    if m != _mem["m"]:
        try:
            _mem["v"] = json.loads(CACHE.read_text(encoding="utf-8"))
            _mem["m"] = m
        except Exception:
            pass
    return _mem["v"]


def get(tid):
    """Badge for the item: {"k": key, "label": text} or None (unknown yet / none)."""
    v = load().get(tid)
    if not v:
        return None
    if v.startswith("txt:"):
        return {"k": "", "label": v[4:]}
    b = BRANDS.get(v)
    if not b:
        return None
    return {"k": v if b["file"] else "", "label": b["label"], **({"dark": 1} if v in WHITE_LOGO else {})}


def fill(ids, batch=20, sleep=0.3, force=False):
    import meta
    have = load()
    todo = [t for t in dict.fromkeys(ids) if meta.valid(t) and (force or t not in have)]
    new = {}
    for i in range(0, len(todo), batch):
        chunk = todo[i:i + batch]
        try:
            got = meta._gql(chunk, F)
        except Exception as ex:
            print("gql error", type(ex).__name__, ex, file=sys.stderr)
            time.sleep(5)
            continue
        for t in chunk:
            if t in got:
                new[t] = pick(_credits(got[t]), ((got[t].get("titleType") or {}).get("id") or "").startswith("tv"))
        time.sleep(sleep)
    if new:
        with _lock:
            cur = dict(load())
            cur.update(new)
            STATE.mkdir(exist_ok=True)
            tmp = CACHE.with_suffix(".tmp")
            tmp.write_text(json.dumps(cur), encoding="utf-8")
            tmp.replace(CACHE)
    return new


def logo_path(key):
    if key not in BRANDS or not BRANDS[key]["file"]:
        return None
    p = LOGOS / f"{key}.png"
    return p if p.exists() else None


def trim(path):
    """Crop transparent margins so the artwork fills the badge (Disney+ has wide empty borders)."""
    try:
        from PIL import Image
        im = Image.open(path).convert("RGBA")
        box = im.getchannel("A").point(lambda a: 255 if a > 16 else 0).getbbox()
        if box and (box[2] - box[0] < im.width - 4 or box[3] - box[1] < im.height - 4):
            im.crop(box).save(path)
    except Exception:
        pass


def fetch_logos(force=False):
    import meta
    LOGOS.mkdir(parents=True, exist_ok=True)
    out = {}
    for k, b in BRANDS.items():
        if not b["file"] or ((LOGOS / f"{k}.png").exists() and not force):
            continue
        url = "https://commons.wikimedia.org/wiki/Special:FilePath/" + urllib.parse.quote(b["file"]) + "?width=240"
        for i in range(4):
            try:
                raw = meta._http(url, headers={"User-Agent": "MovieNightHome/1.0 (personal TV app; home LAN; low volume)"}, timeout=30)
                if raw[:8] != b"\x89PNG\r\n\x1a\n" and raw[:3] != b"\xff\xd8\xff":
                    raise ValueError("not an image")
                (LOGOS / f"{k}.png").write_bytes(raw)
                trim(LOGOS / f"{k}.png")
                out[k] = len(raw)
                break
            except Exception as ex:
                out[k] = f"ERR {ex}"[:60]
                time.sleep(8 * (i + 1))
        time.sleep(2)
    return out


if __name__ == "__main__":
    cmd = (sys.argv[1:] or ["fill"])[0]
    if cmd == "fill":
        c = sqlite3.connect(STATE / "meta.sqlite")
        ids = [r[0] for r in c.execute("select id from meta")]
        c.close()
        n = fill(ids, force="--force" in sys.argv)
        print(f"filled {len(n)}; cache {len(load())}")
    elif cmd == "logos":
        print(fetch_logos("--force" in sys.argv))
