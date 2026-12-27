"""Build the TV apps into build/.

python build_apps.py webos [version]   LG app: a copy of web/movies.html that finds this PC by itself. Packs an .ipk when
                                       the webOS CLI (ares-package) is installed.
python build_apps.py tizen             Samsung app: a launcher that opens the page on this PC. Sign and pack it in Tizen Studio.
"""
import json, re, shutil, subprocess, sys
from pathlib import Path

import config

HERE = Path(__file__).parent
WEB = HERE / "web"


def webos(version="1.0.0"):
    out = HERE / "build" / "webos"
    out.mkdir(parents=True, exist_ok=True)
    page = (WEB / "movies.html").read_text(encoding="utf-8")
    page, n = re.subn(r'var PORT = \d+, PCS = \[[^\]]*\];', f'var PORT = {config.PORT}, PCS = ["{config.pc_ip()}"];', page)
    assert n == 1, "PCS line not found in web/movies.html"
    (out / "index.html").write_text(page, encoding="utf-8")
    for f in (WEB / "hls.min.js", WEB / "icons" / "icon.png", WEB / "icons" / "largeIcon.png"):
        shutil.copy(f, out)
    (out / "appinfo.json").write_text(json.dumps({
        "id": config.APP_ID, "version": version, "vendor": "Movie Night", "type": "web", "main": "index.html",
        "title": "Movie Night", "icon": "icon.png", "largeIcon": "largeIcon.png", "resolution": "1920x1080",
        "bgColor": "#0b0e14", "disableBackHistoryAPI": True}, indent=2), encoding="utf-8")
    print(f"built {out} for PC {config.pc_ip()}")
    ares = shutil.which("ares-package")
    if ares:
        subprocess.run([ares, str(out), "-o", str(HERE / "build")], check=True)
        print(f"install: ares-install --device tv build/{config.APP_ID}_{version}_all.ipk")
    else:
        print("ares-package not found: install it with  npm install -g @webos-tools/cli")


def tizen():
    out = HERE / "build" / "tizen"
    out.mkdir(parents=True, exist_ok=True)
    url = f"http://{config.pc_ip()}:{config.PORT}/tv"
    (out / "index.html").write_text(
        '<!DOCTYPE html><html><head><meta charset="utf-8"><title>Movie Night</title></head>'
        '<body style="background:#0b0e14;color:#fff;font:36px sans-serif"><p>Movie Night…</p>'
        f'<script>location.replace("{url}");</script></body></html>\n', encoding="utf-8")
    shutil.copy(WEB / "icons" / "icon.png", out)
    (out / "config.xml").write_text('''<?xml version="1.0" encoding="UTF-8"?>
<widget xmlns="http://www.w3.org/ns/widgets" xmlns:tizen="http://tizen.org/ns/widgets" id="http://example.com/movienight" version="1.0.0" viewmodes="maximized">
  <tizen:application id="mvnight001.MovieNight" package="mvnight001" required_version="4.0"/>
  <content src="index.html"/>
  <icon src="icon.png"/>
  <name>Movie Night</name>
  <access origin="*" subdomains="true"/>
  <tizen:profile name="tv-samsung"/>
  <tizen:privilege name="http://tizen.org/privilege/internet"/>
  <tizen:privilege name="http://tizen.org/privilege/tv.inputdevice"/>
  <tizen:setting screen-orientation="landscape" context-menu="disable" background-support="disable" encryption="disable" install-location="auto" hwkey-event="enable"/>
</widget>
''', encoding="utf-8")
    print(f"built {out}, opens {url}")


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] == ["webos"]:
        webos(*a[1:2])
    elif a[:1] == ["tizen"]:
        tizen()
    else:
        print(__doc__)
