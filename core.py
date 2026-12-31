"""Shared plumbing: storage, Telegram, GitHub, git and the model runner."""
import fcntl, hashlib, json, os, re, shutil, sqlite3, subprocess, threading, time, traceback
import urllib.error, urllib.parse, urllib.request
from pathlib import Path

os.environ["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:" + os.environ.get("PATH", "") + f":{Path.home()}/.local/bin"
ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("PILOT_DATA") or ROOT / "data")
PROBE_MODEL = "claude-haiku-5-5"      # asks Claude how much of the limit is used; the models that do work are in models.py
CODEX = Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex")      # inside the ChatGPT app
if not CODEX.exists():
    CODEX = Path(shutil.which("codex") or CODEX)
COMPANIES = ("claude", "codex")
DAILY_USD = 15                 # Claude stops until tomorrow once a day costs this much
SLOW, PAUSE = 60, 80           # % of each company's limit: nothing new above the first, nothing at all above the second (/limits)
DAILY_HOUR = 9


# ---------- storage ----------
def db():
    DATA.mkdir(mode=0o700, exist_ok=True)
    c = sqlite3.connect(DATA / "pilot.db", timeout=30)
    c.row_factory = sqlite3.Row
    c.executescript("""
    CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
    CREATE TABLE IF NOT EXISTS repos(name TEXT PRIMARY KEY, policy TEXT, want_run INT DEFAULT 1, last_run TEXT,
        recipe TEXT, channels TEXT DEFAULT '[]');
    CREATE TABLE IF NOT EXISTS ideas(id INTEGER PRIMARY KEY, repo TEXT, body TEXT, hash TEXT,
        status TEXT, feedback TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE IF NOT EXISTS notes(id INTEGER PRIMARY KEY, repo TEXT, text TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, stage TEXT, repo TEXT, model TEXT, usd REAL,
        ok INT, created TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE IF NOT EXISTS tasks(id INTEGER PRIMARY KEY, idea INT UNIQUE, repo TEXT, state TEXT, data TEXT DEFAULT '{}',
        created TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE IF NOT EXISTS actions(id INTEGER PRIMARY KEY, task INT, kind TEXT, body TEXT, hash TEXT, text TEXT,
        status TEXT DEFAULT 'pending', feedback TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, repo TEXT, kind TEXT, ref TEXT, text TEXT,
        created TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE IF NOT EXISTS lessons(id INTEGER PRIMARY KEY, scope TEXT, text TEXT, evidence TEXT, uses INT DEFAULT 0,
        helped INT DEFAULT 0, active INT DEFAULT 1, created TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE IF NOT EXISTS steps(id INTEGER PRIMARY KEY, text TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP);
    """)
    return c


def kv(c, k, v=None):
    if v is None:
        r = c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return r["v"] if r else ""
    c.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, str(v)))
    c.commit()


def digest(body):
    return hashlib.sha256(body.encode()).hexdigest()[:12]


def event(c, repo, kind, ref, text):
    c.execute("INSERT INTO events(repo,kind,ref,text) VALUES(?,?,?,?)", (repo, kind, str(ref), cut(text, 1500)))
    c.commit()


def lessons(c, repo, use=False):
    rows = c.execute("SELECT * FROM lessons WHERE active=1 AND scope IN (?, 'all')", (repo,)).fetchall()
    if use:
        c.executemany("UPDATE lessons SET uses=uses+1 WHERE id=?", [(r["id"],) for r in rows])
        c.commit()
    return "LESSONS FROM EARLIER WORK: " + json.dumps([r["text"] for r in rows]) if rows else ""


def cut(s, n):
    return (s or "")[:n]


# ---------- telegram ----------
def secret(name):
    p = subprocess.run(["security", "find-generic-password", "-a", os.environ["USER"], "-s", name, "-w"],
                       capture_output=True, text=True)
    return p.stdout.strip()


OWNER_ID = int(secret("oss-pilot-owner") or 0)      # the only Telegram user the bot obeys; 0 is nobody


def tg(method, **params):
    token = secret("oss-pilot-telegram")
    data = urllib.parse.urlencode({k: v if isinstance(v, str) else json.dumps(v) for k, v in params.items()}).encode()
    try:
        with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/{method}", data, timeout=20 + params.get("timeout", 0)) as r:
            return json.load(r)["result"]
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"telegram {method}: {e.code} {cut(e.read().decode(errors='replace'), 200)}") from None
    except Exception as e:   # never let the token reach a log through the URL
        raise RuntimeError(f"telegram {method}: {type(e).__name__}") from None


def quiet_hours():
    hour = time.localtime().tm_hour
    return hour >= 23 or hour < 8


def say(text, buttons=None, sound=None, urgent=False):
    """Sound only when you are needed (a button to tap), and not from 23:00 to 08:00 unless it is urgent."""
    loud = urgent or (bool(buttons) if sound is None else sound) and not quiet_hours()
    rows = [] if not buttons else buttons if isinstance(buttons[0], list) else [buttons]
    chunks = [text[i:i + 4000] for i in range(0, len(text), 4000)] or ["(khaali)"]
    for i, part in enumerate(chunks):
        extra = {} if loud else {"disable_notification": True}
        if rows and i == len(chunks) - 1:
            extra["reply_markup"] = {"inline_keyboard": rows}
        for wait in (3, 15, 0):
            try:
                sent = tg("sendMessage", chat_id=OWNER_ID, text=part, link_preview_options={"is_disabled": True}, **extra)
                break
            except RuntimeError as e:
                if not wait or re.search(r"sendMessage: (?!429)\d", str(e)):      # Telegram said no: the same again won't help
                    raise
                time.sleep(wait)
    return (sent or {}).get("message_id")


def button(text, data):
    return {"text": text, "callback_data": data}


def task_card(c, tid, title, line):
    """One message per contribution that edits itself."""
    text = f"🔨 {title}\n{line}"
    try:
        mid = kv(c, f"card:{tid}")
        if mid:
            return tg("editMessageText", chat_id=OWNER_ID, message_id=int(mid), text=text)
        kv(c, f"card:{tid}", say(text, sound=False) or "")
    except RuntimeError as e:
        if "not modified" not in str(e):
            traceback.print_exc()      # a missed progress update must never stop the work


LANES = {"work": "now", "think": "now_think"}      # the two workers, and where each notes what it is doing
LANE = "work"                                      # which of them this process is


def now(c, text):
    """Record the current step and refresh the pinned message."""
    kv(c, LANES[LANE], json.dumps([text, time.time()]) if text else "[]")
    if text:
        c.execute("INSERT INTO steps(text) VALUES(?)", (text,))
        c.execute("DELETE FROM steps WHERE id <= (SELECT max(id) FROM steps) - 500")
        c.commit()
    card(c)


STATES = {"ask": "sawal likh raha hoon", "await_ask": "aapke tap ka intezaar", "waiting": "maintainer ke jawab ka intezaar",
          "queued": "line mein", "code": "ban raha hai", "await_pr": "PR card aapke tap ka intezaar mein", "live": "PR khula hai",
          "respond": "PR ke comments dekh raha hoon", "await_reply": "jawab aapke tap ka intezaar mein", "failed": "ruk gaya"}
BUSY, SLOTS = ("code", "await_pr", "live", "respond", "await_reply"), 3       # at most 3 of these per repo at a time
STEPS = ("Taiyari (install)", "Code", "Tests", "Review", "PR card aapko")


def later(c, key):
    """When work that met a dead internet or Docker is tried again. 0: it isn't waiting."""
    at = json.loads(kv(c, "later:" + key) or "[0, 0]")[1]
    return at if at > time.time() else 0


def put_off(c, key):
    """Try again by itself after 2, 4, 8... minutes. False once that has gone on for two hours: then it is your turn."""
    n = json.loads(kv(c, "later:" + key) or "[0, 0]")[0] + 1
    kv(c, "later:" + key, json.dumps([n, time.time() + 60 * 2 ** n] if n <= 6 else [0, 0]))
    return n <= 6


def temporary(e):
    """The internet or Docker was away, so nothing is wrong with the work. Looks only at messages from our own tools: a
    project's failing tests may well say "connection refused"."""
    text = str((e.stderr if isinstance(e, subprocess.CalledProcessError) else e) or "")
    if text.startswith("Docker isn't running"):
        subprocess.run(["open", "-g", "-a", "Docker"], capture_output=True)
        return True
    ours = isinstance(e, subprocess.CalledProcessError) or re.match(r"GitHub |telegram |\w+ step failed: ", text)
    return isinstance(e, subprocess.TimeoutExpired) or bool(ours and HICCUP.search(text))


def on_battery():
    """A sleeping Mac does nothing, and on battery it sleeps."""
    try:
        out = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""
    m = re.search(r"(\d+)%", out)
    return f"🔋 Mac battery par hai ({m[1]}%). So gaya to kaam rukega, charger lagao." if m and "'Battery Power'" in out else ""


def overview(c):
    """What is going on, what comes next and whether you are needed: the same words on the pinned card and in /kaam."""
    steps = {lane: s for lane, s in ((lane, json.loads(kv(c, k) or "[]")) for lane, k in LANES.items()) if s}
    paused, stopped = float(kv(c, "paused_until") or 0), kv(c, "stopped") == "1"
    if stopped:
        head = f"⏸ RUKA HUA {time.strftime('%H:%M')} - /chalu bhejo"
    elif paused > time.time():
        head = "⏳ AI limit ka intezaar, " + time.strftime("%a %H:%M", time.localtime(paused)) + " tak"
    else:
        head = f"Chalu hai {time.strftime('%H:%M')}"
    fresh = float(kv(c, "paused_new") or 0)
    late = ("⏳ Naya kaam " + time.strftime("%a %H:%M", time.localtime(fresh)) + " tak ruka hai (AI limit). Khule PR par kaam jaari hai."
            if fresh > time.time() >= paused and not stopped else "")
    taps = c.execute("SELECT (SELECT count(*) FROM actions WHERE status='pending') + (SELECT count(*) FROM ideas WHERE status='pending') n").fetchone()["n"]
    out = [head, f"👉 Aapko: {taps} cheez tap karni hai (/kaam)" if taps else "👉 Aapko abhi kuch nahi karna", late, on_battery()]
    since = lambda s: f"({int((time.time() - s[1]) / 60)} min se)"
    rows = c.execute("SELECT t.id, t.state, t.data, t.repo, i.body FROM tasks t JOIN ideas i ON i.id=t.idea "
                     "WHERE t.state NOT IN ('dropped','merged','closed') AND t.repo NOT IN "
                     "(SELECT substr(k,5) FROM kv WHERE k LIKE 'off:%' AND v='1') ORDER BY t.id").fetchall()
    taken = [r["repo"] for r in rows if r["state"] in BUSY and not json.loads(r["data"]).get("stale")]
    for r in rows:
        data = json.loads(r["data"])
        s = data.get("step")
        out.append(f"\n{cut(json.loads(r['body'])['title'], 70)}\n({r['repo'].split('/')[1]})")
        if r["state"] == "code" and s:
            at = {"build": 1, "test": 2, "review": 3}[s["phase"]] if s["ready"] else 0
            out += [f"{'✅' if n < at else ('⏸' if stopped or paused > time.time() else '🔄') if n == at else '⬜'} {name}"
                    for n, name in enumerate(STEPS)]
            if s.get("fails"):
                out.append(f"↩️ Tests ya review ne {s['fails']} baar wapas bheja, theek kar raha hai")
            if steps.get("work", [""])[0].endswith(r["repo"]):
                s = steps.pop("work")
                out.append(f"Abhi: {s[0].rsplit(' - ', 1)[0]} {since(s)}")
        else:
            why = "" if r["state"] != "queued" else f": is repo par {SLOTS} PR pehle se khule hain" if taken.count(r["repo"]) >= SLOTS \
                else ": abhi wala kaam khatam hote hi shuru" if "work" in steps or "code" in {x["state"] for x in rows} else ""
            out.append(f"{STATES.get(r['state'], r['state'])}{why} {data.get('pr_url', '')}".strip())
        if later(c, f"task {r['id']}"):
            out.append("🔁 Internet ya Docker ki dikkat thi, " + time.strftime("%H:%M", time.localtime(later(c, f"task {r['id']}"))) + " par khud phir try karunga")
    out += [f"\nAbhi: {s[0]} {since(s)}" for s in steps.values()]          # research, installing a new repo and so on
    return "\n".join(x for x in out if x)


def card(c):
    """One pinned message that edits itself, so progress never makes the phone buzz."""
    try:
        text = cut("\n".join([overview(c), "", *[f"{co.title()} limit: " + (", ".join(f"{k} {v['pct']}%" for k, v in usage(c, co).items())
                                                                           or "abhi padhi nahi") for co in COMPANIES]]), 4000)
        mid = kv(c, "card")
        if mid:
            try:
                return tg("editMessageText", chat_id=OWNER_ID, message_id=int(mid), text=text)
            except RuntimeError as e:
                if "not modified" in str(e) or "not found" not in str(e):
                    return
        mid = tg("sendMessage", chat_id=OWNER_ID, text=text, disable_notification=True).get("message_id")
        kv(c, "card", mid or "")
        tg("pinChatMessage", chat_id=OWNER_ID, message_id=mid, disable_notification=True)
    except Exception:
        traceback.print_exc()    # a missed progress update must never stop the work


def send_file(name, content, caption=""):
    edge = "pilot" + hashlib.sha256(content.encode()).hexdigest()
    part = lambda k, v: f'--{edge}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'
    body = (part("chat_id", OWNER_ID) + part("caption", caption) + f'--{edge}\r\nContent-Disposition: form-data; '
            f'name="document"; filename="{name}"\r\nContent-Type: text/plain\r\n\r\n{content}\r\n--{edge}--\r\n').encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{secret('oss-pilot-telegram')}/sendDocument", body,
                                 {"Content-Type": f"multipart/form-data; boundary={edge}"})
    try:
        urllib.request.urlopen(req, timeout=40).close()
    except Exception as e:
        raise RuntimeError(f"telegram sendDocument: {type(e).__name__} {getattr(e, 'code', '')}") from None


def discord_messages(channel):
    """Read a channel in a server where the owner added their own bot. Never uses a personal account."""
    token = secret("oss-pilot-discord")
    if not token:
        return []
    req = urllib.request.Request(f"https://discord.com/api/v10/channels/{int(channel)}/messages?limit=50",
                                 headers={"Authorization": f"Bot {token}", "User-Agent": "DiscordBot (local, 1.0)"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return [f"{m['timestamp'][:10]}: " + cut(m["content"] or json.dumps(m["embeds"]), 800) for m in json.load(r)
                    if m["content"] or m["embeds"]]          # skips "joined the server" notices
    except Exception as e:
        raise RuntimeError(f"discord: {type(e).__name__} {getattr(e, 'code', '')}") from None


# ---------- github and git ----------
HICCUP = re.compile(r"connection (reset|refused|error)|ECONNRESET|ETIMEDOUT|timed out|resolve host|error connecting|unable to connect|network is (unreachable|down)|overloaded|HTTP 50[234]|\b529\b|TLS handshake|no such host|i/o timeout", re.I)


def gh(path, default=None):
    for attempt in (1, 2):           # reading is safe to repeat, so a network hiccup gets one more try
        p = subprocess.run(["gh", "api", "--method", "GET", path], capture_output=True, text=True, timeout=60)
        if not (p.returncode and attempt == 1 and HICCUP.search(p.stderr)):
            break
        time.sleep(3)
    if p.returncode:
        if default is not None and "HTTP 404" in p.stderr:
            return default
        raise RuntimeError(f"GitHub {path.split('?')[0]}: {p.stderr.strip()[:200]}")
    return json.loads(p.stdout)


def gh_all(path):
    """Every page of a list. GitHub gives at most 100 at a time, the oldest first, so new comments are on the last page."""
    out = []
    for page in range(1, 31):
        got = gh(f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}")
        out += got
        if len(got) < 100:
            break
    return out


def gh_write(method, path, **fields):
    """The only function that changes anything on GitHub. Called only from tasks.execute, after a tap or /auto's checks."""
    p = subprocess.run(["gh", "api", "--method", method, path, "--input", "-"], input=json.dumps(fields),
                       capture_output=True, text=True, timeout=90)
    if p.returncode:
        raise RuntimeError(f"GitHub {method} {path}: {cut(p.stdout + p.stderr, 300)}")
    return json.loads(p.stdout) if p.stdout.strip() else {}


def git(*args):
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_LFS_SKIP_SMUDGE": "1"}
    return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", *args], check=True,
                          capture_output=True, text=True, errors="replace", timeout=900, env=env).stdout


def sync(name):
    """Our copy of a project at its newest version. One worker at a time, git allows no more."""
    (DATA / "repos").mkdir(parents=True, exist_ok=True)
    with open(DATA / "repos" / (name.replace("/", "__") + ".lock"), "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        return fetch_repo(name)


def fetch_repo(name):
    path = DATA / "repos" / name.replace("/", "__")
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        subprocess.run(["rm", "-rf", str(tmp)], check=True)
        git("clone", "--quiet", "-c", "core.symlinks=false", f"https://github.com/{name}.git", str(tmp))
        tmp.rename(path)
    else:
        git("-C", str(path), "fetch", "--quiet", "--prune", "origin")
        git("-C", str(path), "remote", "set-head", "origin", "--auto")
        git("-C", str(path), "checkout", "--quiet", "--force", "--detach", "origin/HEAD")
    return path


# ---------- your plan's limits ----------
class Paused(Exception):
    """Not a failure: the work keeps its place and continues at `until`. new_work: only new work waits, open PRs go on."""
    def __init__(self, why, until, new_work=False):
        super().__init__(why)
        self.until, self.new_work = until, new_work


def limits(c):
    return json.loads(kv(c, "limits") or json.dumps([SLOW, PAUSE]))


def usage(c, company="claude"):
    """Last known use of each window. A window that has reset since then counts as empty."""
    raw = json.loads(kv(c, usage_key(company)) or "{}").get("windows", {})
    return {{"five_hour": "5h", "seven_day": "week"}.get(k, k): {"pct": round(w["utilization"] * 100) if w["resetsAt"] > time.time() else 0,
            "resets": w["resetsAt"]} for k, w in raw.items()}


def usage_key(company):
    return "usage" if company == "claude" else "usage_" + company


def codex_usage(c):
    """Ask the Codex app how much of its limit is used. Runs no AI. Only the percentages and reset times are kept."""
    p = subprocess.Popen([str(CODEX), "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    timer = threading.Timer(30, p.kill)
    timer.start()
    try:
        def call(i, method, params):
            p.stdin.write(json.dumps({"id": i, "method": method, "params": params}) + "\n")
            p.stdin.flush()
            for line in p.stdout:
                d = json.loads(line)
                if d.get("id") == i:
                    return d.get("result") or {}
            return {}
        call(1, "initialize", {"clientInfo": {"name": "opensourcery", "version": "1"}})
        p.stdin.write('{"method": "initialized"}\n')
        r = call(2, "account/rateLimits/read", None).get("rateLimits") or {}
    except (OSError, ValueError):
        r = {}
    finally:
        timer.cancel()
        p.kill()
        p.wait()
    windows = {name: {"utilization": r[k]["usedPercent"] / 100, "resetsAt": r[k]["resetsAt"]}
               for k, name in (("primary", "five_hour"), ("secondary", "seven_day")) if (r.get(k) or {}).get("resetsAt")}
    if windows:
        kv(c, usage_key("codex"), json.dumps({"at": time.time(), "windows": windows}))


def refresh_usage(c, company):
    """You may have used it yourself since the last reading."""
    if time.time() - json.loads(kv(c, usage_key(company)) or '{"at": 0}')["at"] > 900:
        probe(c) if company == "claude" else codex_usage(c)


def used_up(c, company):
    """It refused a run, so treat it as full until its own reset, or for an hour."""
    resets = max([w["resets"] for w in usage(c, company).values() if w["pct"] >= 90] or [time.time() + 3600])
    kv(c, usage_key(company), json.dumps({"at": time.time(), "windows": {"five_hour": {"utilization": 1, "resetsAt": resets}}}))


def blocked(c, company, new_work=False):
    """Why this company can't take work now, as (reason, until when), or None."""
    if company == "codex" and not CODEX.exists():
        return ("Codex isn't installed", time.time() + 3600)
    refresh_usage(c, company)
    top = limits(c)[0 if new_work else 1]
    over = [w for w in usage(c, company).values() if w["pct"] >= top]
    if over:
        return (f"{company.title()} ki {max(w['pct'] for w in over)}% limit use ho chuki hai", max(w["resets"] for w in over))
    if company == "claude":
        spent = c.execute("SELECT coalesce(sum(usd),0) s FROM runs WHERE date(created,'localtime')=date('now','localtime')").fetchone()["s"]
        if spent >= DAILY_USD:
            t = time.localtime()
            return (f"today's ${DAILY_USD} limit is used up", time.mktime((t.tm_year, t.tm_mon, t.tm_mday + 1, 0, 1, 0, 0, 0, -1)))
    if company == "codex" and not usage(c, company):
        return ("its limit can't be read", time.time() + 900)
    return None


def check_limits(c, new_work=False):
    """Raise Paused only when no company can take the work. Plain arithmetic, no model decides this."""
    why = [blocked(c, company, new_work) for company in COMPANIES]
    if all(why):
        raise Paused(*min(why, key=lambda w: w[1]), new_work)


def read_stream(c, text):
    """Pick the result and the latest limit reading out of Claude's output."""
    result, info = {}, None
    for line in text.splitlines():
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if m.get("type") == "result":
            result = m
        elif m.get("type") == "rate_limit_event":
            info = m["rate_limit_info"]
    if info:
        windows = {k: w for k, w in (info.get("unifiedWindows") or {}).items() if w.get("utilization") is not None and w.get("resetsAt")}
        if info.get("status") == "rejected" and info.get("resetsAt"):
            windows["now"] = {"utilization": 1, "resetsAt": info["resetsAt"]}
        if windows:
            kv(c, "usage", json.dumps({"at": time.time(), "windows": windows}))
    return result, bool(info and info.get("status") == "rejected")


def ask_claude(args, prompt, cwd, timeout=1500):
    env = {k: v for k, v in os.environ.items()
           if not re.search(r"TOKEN|SECRET|PASSWORD|API_KEY|^CLAUDECODE$|^CLAUDE_CODE_", k) or k == "CLAUDE_CODE_OAUTH_TOKEN"}
    return subprocess.run(["claude", "-p", "--restricted", "--strict-mcp-config", "--setting-sources", "", "--settings",
                           '{"disableAllHooks":true}', "--permission-prompts", "none", "--no-session-persistence",
                           "--output-format", "stream-json", "--verbose", *args],
                          input=prompt, capture_output=True, text=True, cwd=cwd, env=env, timeout=timeout)


def probe(c):
    p = ask_claude(["--tools", "", "--model", PROBE_MODEL, "--max-budget-usd", "0.05"], "Reply with ok", DATA)
    read_stream(c, p.stdout)


def obj(**props):
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


S, B, INT = {"type": "string"}, {"type": "boolean"}, {"type": "integer"}
LIST = {"type": "array", "items": S}
SCORE = {"type": "integer", "minimum": 1, "maximum": 5}
