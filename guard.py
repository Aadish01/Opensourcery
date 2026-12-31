"""Runs every minute from launchd. Only ever starts code that passed the self-test, keeps the listener running and tells
you when something breaks.

Kept separate and tiny on purpose: it must still work when everything else is broken.
"""
import hashlib, json, os, plistlib, shutil, subprocess, sys, time, urllib.parse, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("PILOT_DATA") or ROOT / "data")
LIVE, STATE = DATA / "live", DATA / "guard.json"
FILES = ["core.py", "models.py", "mcpbox.py", "ideas.py", "tasks.py", "pilot.py", "selftest.py"]
LISTENER = "local.opensourcery.listen"
SILENT = 600           # seconds without a sign of life before the listener counts as hung


def secret(name):
    return subprocess.run(["security", "find-generic-password", "-a", os.environ["USER"], "-s", name, "-w"],
                          capture_output=True, text=True).stdout.strip()


def alert(text):
    token = secret("oss-pilot-telegram")
    data = urllib.parse.urlencode({"chat_id": secret("oss-pilot-owner"), "text": text[:3500]}).encode()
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


def listener(awake):
    """launchd restarts the listener if it dies. This starts it when it isn't there, and restarts it if it hangs.
    awake: when the Mac last woke up. Silence before that was sleep, not a hang."""
    domain, log = f"gui/{os.getuid()}", DATA / "listen.log"
    if subprocess.run(["launchctl", "print", f"{domain}/{LISTENER}"], capture_output=True).returncode:
        plist = Path.home() / "Library/LaunchAgents" / f"{LISTENER}.plist"
        plist.write_bytes(plistlib.dumps({
            "Label": LISTENER, "ProgramArguments": ["/usr/bin/python3", "-B", str(LIVE / "pilot.py"), "listen"],
            "RunAtLoad": True, "KeepAlive": True, "AbandonProcessGroup": True, "EnvironmentVariables": {"PILOT_DATA": str(DATA)},
            "StandardErrorPath": str(log), "StandardOutPath": str(log)}))
        p = subprocess.run(["launchctl", "bootstrap", domain, str(plist)], capture_output=True, text=True)
        return p.returncode, "couldn't start the listener: " + p.stderr
    beat = DATA / "listen.beat"
    if time.time() - max(awake, beat.stat().st_mtime if beat.exists() else 0) < SILENT:
        return 0, ""
    subprocess.run(["launchctl", "kickstart", "-k", f"{domain}/{LISTENER}"], capture_output=True)
    return 1, "the listener stopped answering, restarted it.\n" + (log.read_text(errors="replace")[-600:] if log.exists() else "")


def main():
    DATA.mkdir(mode=0o700, exist_ok=True)
    s = json.loads(STATE.read_text()) if STATE.exists() else {}
    if time.time() - s.get("ran", 0) > 300:          # this runs every minute, so the Mac was asleep or off
        s["awake"] = time.time()
    s["ran"] = time.time()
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
        bad, out = listener(s.get("awake", 0))
        if out.strip() and bad:
            print(time.strftime("%F %T"), out[-3000:])
        s["fails"] = s.get("fails", 0) + 1 if bad else 0
        # Three in a row, so a short network drop stays quiet. Then at most one alert every 6 hours.
        if s["fails"] >= 3 and time.time() - s.get("alerted", 0) > 6 * 3600 and alert("The pipeline keeps failing:\n\n" + out[-800:]):
            s["alerted"] = time.time()
    for log in (DATA / "tick.log", DATA / "listen.log"):
        if log.exists() and log.stat().st_size > 5_000_000:
            log.write_text("")
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(s))
    tmp.rename(STATE)


if __name__ == "__main__":
    main()
