"""Settings: config.json beside this file (copy config.example.json), or MN_<NAME> environment variables."""
import json, os, re, socket
from pathlib import Path

HERE = Path(__file__).parent
DEFAULTS = {
    "port": 8743,
    "library": "library.json",     # your titles, see provider.py
    "media_dir": "",               # folder with your own video files, served at /media/
    "browse_all": True,            # True: rows show every IMDb title; False: only titles in your library
    "lg_host": "",                 # LG TV address, for lgtv.py and voice
    "lg_mac": "",                  # LG TV MAC address, for Wake-on-LAN
    "samsung_host": "",            # Samsung TV address, for samsung.py
    "samsung_profile": "",         # profile a Samsung TV opens by default ("" = the default viewer)
    "profiles": {},                # more viewers: {"alex": "Alex"} -> http://<pc>:8743/alex
    "app_id": "com.example.movienight",
    "voice_token": "",             # secret for /api/voice; empty = voice off
}


def _load():
    c = dict(DEFAULTS)
    f = HERE / "config.json"
    if f.exists():
        c.update(json.loads(f.read_text(encoding="utf-8")))
    for k, d in DEFAULTS.items():
        v = os.environ.get("MN_" + k.upper())
        if v is not None:
            c[k] = v if isinstance(d, str) else json.loads(v)
    return c


C = _load()
PORT = int(C["port"])
LIBRARY = HERE / C["library"]
MEDIA_DIR = Path(C["media_dir"]).expanduser() if C["media_dir"] else None
BROWSE_ALL = bool(C["browse_all"])
LG_HOST, LG_MAC, SAMSUNG_HOST = C["lg_host"], C["lg_mac"], C["samsung_host"]
PROFILES = {k: v for k, v in C["profiles"].items() if re.fullmatch(r"[a-z]+", k)}   # lower-case letters only (it's a URL)
SAMSUNG_PROFILE = C["samsung_profile"]
APP_ID = C["app_id"]
VOICE_TOKEN = C["voice_token"]


def pc_ip():
    """This PC's address on the home network (no packet is sent)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect((LG_HOST or SAMSUNG_HOST or "192.168.1.1", 9))
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"
