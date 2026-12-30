#!/usr/bin/env python3
"""Opensourcery: finds, builds and looks after open-source contributions, with your tap before anything public.

pilot.py listen     always on: your messages and taps, publishing, GitHub. Starts the worker
pilot.py tick       one round of the listener
pilot.py work       do the waiting jobs that need AI or Docker
pilot.py test       self-test, no network and no AI
pilot.py install    run the guard every minute with launchd, which keeps the listener running
pilot.py uninstall  stop both
"""
import fcntl, json, os, re, signal, sqlite3, subprocess, sys, time, traceback
from pathlib import Path

from core import *
import core, ideas, tasks

HELP = """/add owner/repo - start watching a repo
/remove owner/repo - stop working on a repo
/run owner/repo - look for new ideas in one repo (just /run for all)
/note owner/repo text - save a Discord message or your own hint
/discord owner/repo channel_id - read a channel from your own server
/status - what is going on
/log - the last 15 steps
/code N - the full text and code of a change
/score - how well it is doing
/limits 60 80 - % of your Claude plan: nothing new above the first, pause above the second
/retry N, /drop N - for a stopped task
/stop - halt everything
/resume - start again"""
REPO_RE = re.compile(r"(?:https?://github\.com/)?([A-Za-z0-9][A-Za-z0-9-]*)/([A-Za-z0-9._-]+?)(?:\.git)?/?$")
LABEL = "local.opensourcery.tick"
PLIST = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"


# ---------- your messages and taps ----------
def from_owner(update):
    m = update.get("message") or {}
    q = update.get("callback_query") or {}
    chat = m.get("chat") or (q.get("message") or {}).get("chat") or {}
    sender = (m.get("from") or q.get("from") or {}).get("id")
    return sender == OWNER_ID and chat.get("type") == "private"


def handle(c, u):
    if not from_owner(u):
        return
    q = u.get("callback_query")
    if q:
        reply = decide(c, q.get("data", ""))
        try:
            core.tg("answerCallbackQuery", callback_query_id=q["id"], text=reply[:180])
        except RuntimeError:
            pass             # taps older than a few minutes can't be acknowledged; the decision still counts
        return say(reply)
    text = (u["message"].get("text") or "").strip()
    cmd, _, arg = text.partition(" ")
    arg = arg.strip()
    known = lambda name: c.execute("SELECT 1 FROM repos WHERE name=?", (name,)).fetchone()
    if cmd == "/add":
        m = REPO_RE.match(arg)
        if not m:
            return say("Send it like this: /add owner/repo")
        name = f"{m[1]}/{m[2]}"
        c.execute("INSERT INTO repos(name) VALUES(?) ON CONFLICT(name) DO UPDATE SET want_run=1", (name,))
        kv(c, "off:" + name, "0")
        kv(c, "prep:" + name, "1")
        return say(f"Added {name}. Research takes a few minutes, then I install the project so its first change starts fast.")
    if cmd == "/remove":
        m = REPO_RE.match(arg)
        return say(remove(c, f"{m[1]}/{m[2]}") if m else "Send it like this: /remove owner/repo")
    if cmd == "/run":
        m = REPO_RE.match(arg)
        if arg and not m:
            return say("Send it like this: /run owner/repo, or just /run for all repos")
        name = f"{m[1]}/{m[2]}" if m else ""
        n = c.execute("UPDATE repos SET want_run=1 WHERE (?='' OR name=? COLLATE NOCASE) AND name NOT IN (SELECT substr(k,5) FROM kv WHERE k LIKE 'off:%' AND v='1')", (name, name)).rowcount
        c.commit()
        if not n:
            return say(f"{name or 'No repo'} isn't on the list. Use /add owner/repo")
        return say(f"Looking for new ideas in {name or f'{n} repo(s)'}.")
    if cmd == "/stop":
        kv(c, "stopped", "1")
        stop_worker()
        return say("Stopped. Send /resume to start again.")
    if cmd == "/resume":
        kv(c, "stopped", "0")
        kv(c, "paused_until", "0")
        return say("Running again.")
    if cmd == "/status":
        return say(status(c))
    if cmd == "/code":
        f = core.DATA / "changes" / f"{int(arg) if arg.isdecimal() else 0}.diff"
        return core.send_file(f.name, f.read_text()) if f.exists() else say("No change saved for that task.")
    if cmd == "/score":
        return say(tasks.score(c))
    if cmd == "/log":
        rows = c.execute("SELECT text, strftime('%H:%M', created, 'localtime') t FROM steps ORDER BY id DESC LIMIT 15").fetchall()
        return say("\n".join(f"{r['t']} {r['text']}" for r in reversed(rows)) or "Nothing yet.")
    if cmd == "/limits":
        m = re.fullmatch(r"(\d{1,2}) (\d{1,2})", arg)
        if m and 0 < int(m[1]) <= int(m[2]) <= 95:
            kv(c, "limits", json.dumps([int(m[1]), int(m[2])]))
            kv(c, "paused_until", "0")
        slow, pause = core.limits(c)
        return say(f"Nothing new above {slow}%, everything waits above {pause}%. Change it like this: /limits 60 80 (95 at most)")
    if cmd in ("/retry", "/drop") and arg.isdigit():
        return say(unstick(c, cmd, int(arg)))
    if cmd in ("/note", "/discord"):
        name, _, rest = arg.partition(" ")
        rest = rest.strip()
        if not rest or not known(name) or (cmd == "/discord" and not rest.isdigit()):
            return say(f"Send it like this: {cmd} owner/repo {'text' if cmd == '/note' else 'channel_id'} (add the repo first)")
        if cmd == "/note":
            c.execute("INSERT INTO notes(repo,text) VALUES(?,?)", (name, rest))
        else:
            old = json.loads(c.execute("SELECT channels FROM repos WHERE name=?", (name,)).fetchone()["channels"])
            c.execute("UPDATE repos SET channels=? WHERE name=?", (json.dumps(sorted({*old, rest})), name))
        c.commit()
        return say("Saved. I'll use it in the next run.")
    table, _, rid = kv(c, "editing").partition(":")
    if rid and text and not text.startswith("/"):
        n = c.execute(f"UPDATE {'actions' if table == 'actions' else 'ideas'} SET status='revise', feedback=? "
                      "WHERE id=? AND status='pending'", (text, rid)).rowcount
        kv(c, "editing", "")
        return say("Got it, I'm revising that." if n else "That one is already decided.")
    say(HELP)


def decide(c, data):
    """Apply a button press. The hash ties the tap to the exact content that was shown."""
    m = re.fullmatch(r"([areYNE]):(\d+):([0-9a-f]{12})", data)
    table = "ideas" if m and m[1] in "are" else "actions"
    row = m and c.execute(f"SELECT * FROM {table} WHERE id=?", (m[2],)).fetchone()
    if not row or row["hash"] != m[3]:
        return "This has changed since that message. Use the latest one."
    if row["status"] != "pending":
        return f"Already handled ({row['status']})."
    key = m[1].lower()
    if key == "e":
        kv(c, "editing", f"{table}:{row['id']}")
        return "What should change? Send it as a message."
    new = {"a": "approved", "y": "approved", "r": "rejected", "n": "reject"}[key]
    c.execute(f"UPDATE {table} SET status=? WHERE id=? AND status='pending'", (new, row["id"]))
    c.commit()
    if table == "ideas":
        event(c, row["repo"], f"idea_{new}", f"idea {row['id']}", json.loads(row["body"])["title"])
        if new == "approved":
            tasks.create(c, row)
    return "OK, doing it." if new == "approved" else "OK, dropped."


def remove(c, name):
    """Forget a repo. A PR that is already open is still looked after, so nobody is left without an answer."""
    row = c.execute("SELECT name FROM repos WHERE name=? COLLATE NOCASE", (name,)).fetchone()
    if not row:
        return "That repo isn't on the list. See /status."
    name = row["name"]
    todo = [t for t in c.execute("SELECT id, state, data FROM tasks WHERE repo=? AND state NOT IN ('dropped','merged','closed')", (name,)).fetchall()]
    drop = [t for t in todo if not json.loads(t["data"]).get("pr")]
    if any(t["state"] == "code" for t in drop):
        stop_worker()        # other repos continue from their saved place within a minute
    kv(c, "off:" + name, "1")
    kv(c, "prep:" + name, "0")
    c.execute("UPDATE repos SET want_run=0 WHERE name=?", (name,))
    c.execute("UPDATE ideas SET status='removed' WHERE repo=? AND status IN ('pending','revise')", (name,))
    for t in drop:
        c.execute("UPDATE tasks SET state='dropped' WHERE id=?", (t["id"],))
        c.execute("UPDATE actions SET status='replaced' WHERE task=? AND status IN ('pending','approved','revise')", (t["id"],))
    c.commit()
    for t in drop:
        tasks.cleanup({"id": t["id"]})
    kept = len(todo) - len(drop)
    if not kept:
        tasks.forget_image(name)
    return f"Removed {name}. Use /add to bring it back." + (f" I'll still look after its {kept} open PR." if kept else "")


def unstick(c, cmd, tid):
    row = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    back = row and json.loads(row["data"]).get("failed_in")
    if cmd == "/retry" and back and row["state"] in ("failed", "live"):
        # A draft step is only a flag on a live task, every other step is a state.
        if back == "live":
            c.execute("UPDATE tasks SET data=json_set(data,'$.want_discord',json('true')) WHERE id=?", (tid,))
        else:
            c.execute("UPDATE tasks SET state=? WHERE id=?", (back, tid))
        c.commit()
        return f"Trying task {tid} again."
    if cmd == "/drop" and row and row["state"] in ("failed", "queued", "waiting", "ask"):
        c.execute("UPDATE tasks SET state='dropped' WHERE id=?", (tid,))
        c.commit()
        return f"Dropped task {tid}."
    return "That task can't be changed right now. See /status."


def status(c):
    out = ["STOPPED" if kv(c, "stopped") == "1" else "Running"]
    for r in c.execute("SELECT * FROM repos WHERE name NOT IN (SELECT substr(k,5) FROM kv WHERE k LIKE 'off:%' AND v='1')").fetchall():
        n = c.execute("SELECT count(*) n FROM ideas WHERE repo=? AND status='pending'", (r["name"],)).fetchone()["n"]
        out.append(f"\n{r['name']}: {n} idea(s) waiting for you" + (", research queued" if r["want_run"] else ""))
        for t in c.execute("SELECT * FROM tasks WHERE repo=? AND state NOT IN ('dropped','merged','closed')", (r["name"],)):
            idea = json.loads(c.execute("SELECT body FROM ideas WHERE id=?", (t["idea"],)).fetchone()["body"])
            out.append(f"  task {t['id']} [{t['state']}] {idea['title']} {json.loads(t['data']).get('pr_url', '')}")
    done = {r["state"]: r["n"] for r in c.execute("SELECT state, count(*) n FROM tasks GROUP BY state")}
    usd = c.execute("SELECT coalesce(sum(usd),0) s FROM runs WHERE created > datetime('now','-7 days')").fetchone()["s"]
    waiting = c.execute("SELECT count(*) n FROM actions WHERE status='pending'").fetchone()["n"]
    out.append(f"\nWaiting for your tap: {waiting}\nMerged: {done.get('merged', 0)}, closed: {done.get('closed', 0)}")
    return "\n".join(out + [f"AI use, last 7 days: about ${usd:.2f} at API prices"])


# ---------- jobs ----------
def lock(name):
    core.DATA.mkdir(mode=0o700, exist_ok=True)
    f = open(core.DATA / f"{name}.lock", "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except BlockingIOError:
        f.close()
        return None


def stop_worker():
    """Kill the running worker group. The held lock proves the saved pid is really ours."""
    held = lock("work")
    if held:
        return held.close()
    try:
        os.killpg(int((core.DATA / "work.pid").read_text()), signal.SIGTERM)
    except (OSError, ValueError):
        pass


def complain(c, what, e):
    """Report a problem once every 6 hours, not every minute."""
    traceback.print_exc()
    detail = (e.stderr or "") if isinstance(e, subprocess.CalledProcessError) else str(e)
    key = "err:" + digest(what + type(e).__name__)
    if time.time() - float(kv(c, key) or 0) > 6 * 3600:
        kv(c, key, time.time())
        say(f"Problem with {what}: {cut(detail, 500) or type(e).__name__}")


def run_actions(c):
    for a in c.execute("SELECT * FROM actions WHERE status='doing'").fetchall():
        c.execute("UPDATE actions SET status='pending' WHERE id=?", (a["id"],))
        c.commit()
        tasks.show_action(c, a["id"], "I was interrupted while doing this. Check GitHub first, then tap again if it isn't there.\n\n")
    for a in c.execute("SELECT * FROM actions WHERE status IN ('approved','reject','revise') ORDER BY id").fetchall():
        try:
            if a["status"] == "approved":
                c.execute("UPDATE actions SET status='doing' WHERE id=?", (a["id"],))
                c.commit()
                tasks.execute(c, c.execute("SELECT * FROM actions WHERE id=?", (a["id"],)).fetchone())
                end = "done"
            elif a["status"] == "reject":
                tasks.rejected(c, a)
                end = "rejected"
            else:
                tasks.edited(c, a, a["feedback"])
                end = "edited"
            c.execute("UPDATE actions SET status=? WHERE id=?", (end, a["id"]))
            c.commit()
        except Exception as e:
            traceback.print_exc()
            detail = (e.stderr or "") if isinstance(e, subprocess.CalledProcessError) else str(e)
            c.execute("UPDATE actions SET status='pending' WHERE id=?", (a["id"],))
            c.commit()
            tasks.show_action(c, a["id"], f"That didn't work: {cut(detail, 400) or type(e).__name__}\nTap again to retry.\n\n")


def serve(c):
    """Publish what you approved and look at GitHub. No AI, so it never waits for the worker."""
    if kv(c, "stopped") == "1":
        return
    run_actions(c)
    if time.time() - float(kv(c, "watched") or 0) > 290:
        kv(c, "watched", time.time())
        try:
            tasks.watch(c)           # ponytail: taps wait these few seconds, move to its own process if that is felt
        except Exception as e:
            complain(c, "checking GitHub", e)


def work():
    """One pass over everything that is waiting. Reaching a limit is normal: it keeps its place and continues later."""
    held = lock("work")
    if not held:
        return
    c = db()
    try:
        jobs(c)
    except Paused as e:
        new = e.until > float(kv(c, "paused_until") or 0) + 60
        kv(c, "paused_until", e.until)
        if new:
            say(f"Waiting: {e}. Nothing is lost, I'll continue on {time.strftime('%A at %H:%M', time.localtime(e.until))}.")
    except Exception as e:
        complain(c, "the worker", e)
    finally:
        now(c, "")


def jobs(c):
    (core.DATA / "work.pid").write_text(str(os.getpgrp()))
    stopped = lambda: kv(c, "stopped") == "1"
    if stopped() or time.time() < float(kv(c, "paused_until") or 0):
        return
    tasks.advance(c, stopped)
    for r in c.execute("SELECT * FROM ideas WHERE status='revise'").fetchall():
        if stopped():
            return
        try:
            event(c, r["repo"], "owner_edit", f"idea {r['id']}", r["feedback"])
            ideas.revise(c, r)
        except Paused:
            raise
        except Exception as e:
            c.execute("UPDATE ideas SET status='pending' WHERE id=?", (r["id"],))
            c.commit()
            complain(c, f"revising idea {r['id']}", e)
    for r in c.execute("SELECT name FROM repos WHERE want_run=1").fetchall():
        if stopped():
            return
        core.check_limits(c, new_work=True)
        # Cleared first so a failure waits for /run instead of spending again every minute.
        c.execute("UPDATE repos SET want_run=0, last_run=date('now','localtime') WHERE name=?", (r["name"],))
        c.commit()
        try:
            ideas.propose(c, r["name"])
        except Paused:
            c.execute("UPDATE repos SET want_run=1 WHERE name=?", (r["name"],))
            c.commit()
            raise
        except Exception as e:
            complain(c, r["name"], e)
    # Last but one in line: research went first, so a project that bans AI is never installed.
    for r in c.execute("SELECT substr(k,6) name FROM kv WHERE k LIKE 'prep:%' AND v='1'").fetchall():
        if stopped():
            return
        kv(c, "prep:" + r["name"], "0")
        try:
            tasks.prepare_repo(c, r["name"])
        except Paused:
            kv(c, "prep:" + r["name"], "1")
            raise
        except Exception as e:
            complain(c, f"installing {r['name']}", e)
    if time.localtime().tm_wday == 6 and kv(c, "retro_day") != time.strftime("%Y-%m-%d") and not stopped():
        try:
            core.check_limits(c, new_work=True)
            say(tasks.score(c))
            tasks.retro(c)
        except Paused:
            raise
        except Exception as e:
            complain(c, "the weekly review", e)


def backup(c):
    """One copy of the database a day, the last 7 kept."""
    d = core.DATA / "backups"
    d.mkdir(exist_ok=True)
    f = d / time.strftime("pilot-%Y-%m-%d.db")
    if f.exists():
        return
    tmp = f.with_suffix(".tmp")
    copy = sqlite3.connect(tmp)
    c.backup(copy)
    copy.close()
    tmp.rename(f)
    for old in sorted(d.glob("pilot-*.db"))[:-7]:
        old.unlink()


def listen():
    """Never does anything slow itself, so your taps are answered while AI is working. launchd restarts it if it dies."""
    held = lock("tick")
    if not held:
        return time.sleep(5)
    subprocess.Popen(["caffeinate", "-s", "-w", str(os.getpid())])      # on power the Mac doesn't sleep while we run
    c, home = db(), Path(__file__).parent
    started = home.stat().st_ino
    while home.exists() and home.stat().st_ino == started:      # new code was put in place: leave, launchd starts it
        try:
            one_round(c, wait=25)
            (core.DATA / "listen.beat").touch()
        except Exception:
            c.rollback()
            traceback.print_exc()    # no message from here: usually the network is down, and the guard watches for longer trouble
            time.sleep(10)


def tick():
    held = lock("tick")
    if held:
        one_round(db())


def one_round(c, wait=0):
    for u in core.tg("getUpdates", offset=int(kv(c, "offset") or 0), timeout=wait, allowed_updates=["message", "callback_query"]):
        try:
            handle(c, u)
        except Exception:
            traceback.print_exc()
        kv(c, "offset", u["update_id"] + 1)
    idle = lock("work")
    if idle:                 # nothing is running, so clear a step left behind by a killed worker
        kv(c, "now", "[]")
        idle.close()
    card(c)
    backup(c)
    if kv(c, "stopped") == "1":
        return
    serve(c)
    today = time.strftime("%Y-%m-%d")
    if time.localtime().tm_hour >= DAILY_HOUR and kv(c, "daily") != today:
        kv(c, "daily", today)
        # Only look for new ideas where nothing is waiting or in progress.
        c.execute("""UPDATE repos SET want_run=1 WHERE last_run < date('now','localtime')
                     AND name NOT IN (SELECT substr(k,5) FROM kv WHERE k LIKE 'off:%' AND v='1')
                     AND name NOT IN (SELECT repo FROM ideas WHERE status IN ('pending','revise'))
                     AND name NOT IN (SELECT repo FROM tasks WHERE state NOT IN ('dropped','merged','closed','failed'))""")
        c.commit()
        if c.execute("SELECT 1 FROM tasks WHERE state NOT IN ('dropped','merged','closed')").fetchone():
            say("Daily summary\n" + status(c))
    log = core.DATA / "work.log"
    if log.exists() and log.stat().st_size > 5_000_000:
        log.unlink()
    if not idle:
        return                  # a worker is already running
    with open(log, "a") as f:
        subprocess.Popen([sys.executable, "-B", __file__, "work"], stdout=f, stderr=f, stdin=subprocess.DEVNULL, start_new_session=True)


def install():
    import plistlib
    core.DATA.mkdir(mode=0o700, exist_ok=True)
    PLIST.parent.mkdir(exist_ok=True)
    PLIST.write_bytes(plistlib.dumps({
        "Label": LABEL, "ProgramArguments": ["/usr/bin/python3", "-B", str(core.ROOT / "guard.py")], "StartInterval": 60,
        "RunAtLoad": True, "ProcessType": "Background", "AbandonProcessGroup": True,
        "StandardErrorPath": str(core.DATA / "tick.log"), "StandardOutPath": str(core.DATA / "tick.log")}))
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
    subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(PLIST)], check=True)
    print("Running. The guard starts the listener within a minute.")


def uninstall():
    for label in (LABEL, "local.opensourcery.listen"):          # the guard first, or it would start the listener again
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{label}"], capture_output=True)
        PLIST.with_name(f"{label}.plist").unlink(missing_ok=True)
    print("Schedule removed.")


if __name__ == "__main__":
    def test():
        import selftest
        selftest.main()
    {"listen": listen, "tick": tick, "work": work, "test": test, "install": install, "uninstall": uninstall}.get(
        sys.argv[1] if len(sys.argv) > 1 else "", lambda: print(__doc__))()
