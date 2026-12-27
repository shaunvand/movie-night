"""Phone or speaker shortcut: GET /api/voice?k=<voice_token>&q=<words> controls the LG TV. Returns {"ok", "say"}.

play <title> [season N episode N] | on | off | mute | unmute | volume <0-100>
"""
import asyncio, re, threading

import home, lgtv, provider

_busy = threading.Lock()


def handle(text):
    text = " ".join((text or "").split())[:120]
    low = text.lower()
    if not text:
        return {"ok": False, "say": "Say a title"}
    if not _busy.acquire(blocking=False):
        return {"ok": False, "say": "Already starting something, try again in a moment"}
    try:
        m = re.fullmatch(r"volume (\d{1,3})", low)
        if low in ("on", "off", "mute", "unmute") or m:
            return {"ok": True, "say": asyncio.run(lgtv.run("vol", [m.group(1)]) if m else lgtv.run(low, []))}
        q = re.sub(r"^(?:play|watch|put on) ", "", text, flags=re.I)
        ep = re.search(r" season (\d+)(?: episode (\d+))?$", q, re.I)
        if ep:
            q = q[:ep.start()]
        hit = next((x for x in home.search(q) if provider.status(x["id"])), None)
        if not hit:
            return {"ok": False, "say": f"{q} is not in the library"}
        ok = lgtv.play_in_app(hit["id"], hit["title"], *((int(ep.group(1)), int(ep.group(2) or 1)) if ep else ()))
        return {"ok": ok, "say": f"Playing {hit['title']}" if ok else "The TV didn't answer"}
    except Exception as ex:
        return {"ok": False, "say": f"TV error: {type(ex).__name__}"}
    finally:
        _busy.release()
