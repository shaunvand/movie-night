"""Samsung (Tizen) TV helper (config: samsung_host). The TV must allow the PC: Settings > General > External Device
Manager > Device Connection Manager.

python samsung.py pair            first connect: the TV shows an Allow prompt; the token goes to state/samsung_token.txt
python samsung.py open [url]      opens Movie Night in the TV browser
python samsung.py key KEY_ENTER   sends a remote key
python samsung.py apps            installed apps
"""
import sys
from pathlib import Path
from samsungtvws import SamsungTVWS

import config

HERE = Path(__file__).parent
HOST = config.SAMSUNG_HOST
TOKEN = HERE / "state" / "samsung_token.txt"


def tv(timeout=60):
    return SamsungTVWS(host=HOST, port=8002, token_file=str(TOKEN), name="Movie Night PC", timeout=timeout)


if __name__ == "__main__":
    a = sys.argv[1:] or ["pair"]
    t = tv()
    if a[0] == "pair":
        print(t.rest_device_info()["device"]["modelName"]); t.open(); print("paired:", TOKEN.exists())
    elif a[0] == "open":
        t.open_browser(a[1] if len(a) > 1 else f"http://{config.pc_ip()}:{config.PORT}/tv"); print("opened")
    elif a[0] == "key":
        t.send_key(a[1]); print("sent", a[1])
    elif a[0] == "apps":
        for x in t.app_list() or []:
            print(x.get("appId"), x.get("name"))
