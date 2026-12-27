"""Control an LG webOS TV over the LAN (config: lg_host, lg_mac).

Usage: python lgtv.py <cmd> [args]
  pair | status | toast "<text>" | off | on (Wake-on-LAN) | screen-off | screen-on
  vol <0-100> | vol-up | vol-down | mute | unmute
  inputs | input <HDMI_1|...> | apps | app <youtube|netflix|browser|<appId>> | url <https://...>
  play <imdb id> [title]   (starts a title in the Movie Night app; wakes the TV if it's off)
The client key lives in state/client_key.json (gitignored, never printed).
"""
import asyncio, json, socket, sys, time
from pathlib import Path

from aiowebostv import WebOsClient

import config

HOST = config.LG_HOST
MAC = config.LG_MAC
STATE = Path(__file__).parent / "state"
KEY_FILE = STATE / "client_key.json"
APPS = {"youtube": "youtube.leanback.v4", "netflix": "netflix", "browser": "com.webos.app.browser",
        "movienight": config.APP_ID}


def load_key():
    try:
        return json.loads(KEY_FILE.read_text())["client_key"]
    except Exception:
        return None


def save_key(key):
    STATE.mkdir(exist_ok=True)
    KEY_FILE.write_text(json.dumps({"client_key": key}))


def wake():
    mac = bytes.fromhex(MAC.replace(":", ""))
    pkt = b"\xff" * 6 + mac * 16
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    for addr in ("255.255.255.255", HOST.rsplit(".", 1)[0] + ".255"):
        for port in (9, 7):
            s.sendto(pkt, (addr, port))
    s.close()
    return "Wake-on-LAN sent (needs 'Turn on via Wi-Fi' enabled on the TV)"


def play_in_app(tid, title="", s=None, e=None):
    """Start a title in the Movie Night app: full screen, resuming where you stopped. Wakes the TV if it's off."""
    params = {"play": tid, "title": title, "at": int(time.time())}   # "at": webOS replays old params on a plain open
    if s:
        params.update(s=s, e=e or 1)

    async def go():
        c = WebOsClient(HOST, load_key(), timeout_connect=8)
        await c.connect()
        try:
            await c.launch_app_with_params(config.APP_ID, params)
        finally:
            await c.disconnect()
    for attempt in range(4):
        try:
            asyncio.run(go())
            return True
        except Exception:
            if attempt == 0:
                wake()
            time.sleep(8)
    return False


async def run(cmd, args):
    if cmd == "on":
        return wake()
    key = load_key()
    if cmd != "pair" and not key:
        return "Not paired yet: run 'python lgtv.py pair' and press Allow on the TV"
    c = WebOsClient(HOST, key, timeout_connect=60 if cmd == "pair" else 8)
    await c.connect()
    try:
        if c.client_key and c.client_key != key:
            save_key(c.client_key)
        a = " ".join(args)
        if cmd == "pair":
            return "Paired, key saved"
        if cmd == "status":
            v = await c.get_volume()
            if isinstance(v, dict):
                v = (v.get("volumeStatus") or v).get("volume")
            return f"on, app={await c.get_current_app()}, volume={v}, muted={await c.get_muted()}"
        if cmd == "toast":
            await c.send_message(a or "Hello"); return "toast sent"
        if cmd == "off":
            await c.power_off(); return "TV off"
        if cmd == "screen-off":
            await c.turn_screen_off(); return "screen off"
        if cmd == "screen-on":
            await c.turn_screen_on(); return "screen on"
        if cmd == "vol":
            await c.set_volume(max(0, min(100, int(a)))); return f"volume {a}"
        if cmd == "vol-up":
            await c.volume_up(); return "volume up"
        if cmd == "vol-down":
            await c.volume_down(); return "volume down"
        if cmd in ("mute", "unmute"):
            await c.set_mute(cmd == "mute"); return cmd + "d"
        if cmd == "inputs":
            r = await c.get_inputs()
            return "\n".join(f"{i['id']}: {i.get('label','')}" for i in r)
        if cmd == "input":
            await c.set_input(a); return f"input {a}"
        if cmd == "apps":
            r = await c.get_apps()
            return "\n".join(f"{x['id']}: {x.get('title','')}" for x in r)
        if cmd == "app":
            await c.launch_app(APPS.get(a.lower(), a)); return f"launched {a}"
        if cmd == "url":
            if not a.startswith(("http://", "https://")):
                return "url must start with http:// or https://"
            await c.launch_app_with_params("com.webos.app.browser", {"target": a}); return f"opened {a}"
        return __doc__
    finally:
        await c.disconnect()


def main(argv):
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__); return 0
    try:
        if argv[0].lower() == "play" and len(argv) > 1:
            print("started" if play_in_app(argv[1], " ".join(argv[2:])) else "TV didn't answer")
        else:
            print(asyncio.run(run(argv[0].lower(), argv[1:])))
        return 0
    except Exception as e:
        print(f"TV error: {type(e).__name__}: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
