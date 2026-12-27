"""Keep LG Developer Mode alive: reset the session timer through LG's official endpoint.

Reads the session token from the TV over the Dev Mode SSH key (ares device 'tv'); never prints it.
Run it a few times a day (Task Scheduler / cron). Result line goes to state/devmode_renew.log.
"""
import subprocess, time, urllib.request
from pathlib import Path

LOG = Path(__file__).parent / "state" / "devmode_renew.log"
URL = "https://developer.lge.com/secure/ResetDevModeSession.dev?sessionToken="


def token():
    r = subprocess.run("ares-novacom --device tv --run \"cat /var/luna/preferences/devmode_enabled\"",
                       capture_output=True, text=True, shell=True, timeout=60)
    lines = [l.strip() for l in r.stdout.splitlines() if l.strip() and not l.startswith("[")]
    return lines[-1] if lines else ""


def main():
    try:
        tok = token()
        if not tok:
            msg = "no token (TV off or Dev Mode key not set up)"
        else:
            with urllib.request.urlopen(URL + tok, timeout=30) as r:
                body = r.read().decode("utf-8", "replace")
            msg = "renewed" if '"result":"success"' in body.replace(" ", "") else "LG answered: " + body[:200].replace(tok, "***")
    except Exception as e:
        msg = f"error {type(e).__name__}: {e}"
    line = f"{time.strftime('%Y-%m-%d %H:%M')} {msg}"
    LOG.parent.mkdir(exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")
    print(line)


if __name__ == "__main__":
    main()
