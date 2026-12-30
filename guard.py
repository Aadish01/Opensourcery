"""Runs every minute from launchd. Only ever starts code that passed the self-test, and tells you when something breaks.

Kept separate and tiny on purpose: it must still work when everything else is broken.
"""
import hashlib, json, os, shutil, subprocess, sys, time, urllib.parse, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("PILOT_DATA") or ROOT / "data")
LIVE, STATE = DATA / "live", DATA / "guard.json"
FILES = ["core.py", "ideas.py", "tasks.py", "pilot.py", "selftest.py"]
OWNER_ID = 1180301554


def alert(text):
    token = subprocess.run(["security", "find-generic-password", "-a", os.environ["USER"], "-s", "oss-pilot-telegram", "-w"],
                           capture_output=True, text=True).stdout.strip()
    data = urllib.parse.urlencode({"chat_id": OWNER_ID, "text": text[:3500]}).encode()
    try:
        urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data, timeout=20).close()
        return True
    except Exception as e:
        print("alert failed:", type(e).__name__)
        return False


def run(folder, what, limit):
    env = {**os.environ, "PILOT_DATA": str(DATA)}
    try:
        p = subprocess.run([sys.executable, "-B", str(folder / "pilot.py"), what], capture_output=True, text=True, timeout=limit, env=env)
        return p.returncode, p.stdout + p.stderr
    except subprocess.TimeoutExpired:
        return 124, f"took longer than {limit} seconds"


def main():
    DATA.mkdir(mode=0o700, exist_ok=True)
    s = json.loads(STATE.read_text()) if STATE.exists() else {}
    code = hashlib.sha256(b"".join((ROOT / f).read_bytes() if (ROOT / f).exists() else b"missing" for f in FILES)).hexdigest()
    if code != s.get("tested"):
        bad, out = run(ROOT, "test", 180)
        s["tested"] = code
        if bad:
            alert("The changed code failed its self-test, so I'm still running the last working version.\n\n" + out[-800:])
        else:
            new = DATA / "live.new"
            shutil.rmtree(new, ignore_errors=True)
            new.mkdir()
            for f in FILES:
                shutil.copy2(ROOT / f, new / f)
            shutil.rmtree(LIVE, ignore_errors=True)
            new.rename(LIVE)
    if LIVE.exists():
        bad, out = run(LIVE, "tick", 120)
        if out.strip():
            print(time.strftime("%F %T"), out[-3000:])
        s["fails"] = s.get("fails", 0) + 1 if bad else 0
        # Three in a row, so a short network drop stays quiet. Then at most one alert every 6 hours.
        if s["fails"] >= 3 and time.time() - s.get("alerted", 0) > 6 * 3600 and alert("The pipeline keeps failing:\n\n" + out[-800:]):
            s["alerted"] = time.time()
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(s))
    tmp.rename(STATE)


if __name__ == "__main__":
    main()
