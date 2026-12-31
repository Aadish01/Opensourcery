#!/usr/bin/env python3
"""Opensourcery: finds, builds and looks after open-source contributions, with your tap before anything public.

pilot.py listen     always on: your messages and taps, publishing, GitHub. Starts the worker
pilot.py tick       one round of the listener
pilot.py work       write and test the waiting changes, one at a time in Docker
pilot.py think      ideas, questions and other texts, so they never wait for a change being built
pilot.py test       self-test, no network and no AI
pilot.py install    run the guard every minute with launchd, which keeps the listener running
pilot.py uninstall  stop both
"""
import difflib, fcntl, json, os, re, shutil, signal, sqlite3, subprocess, sys, time, traceback
from pathlib import Path

from core import *
import core, ideas, tasks

COMMANDS = {"/kaam": "abhi kya chal raha hai", "/ideas": "ideas dekho ya naye dhundo", "/repos": "repos dekho ya hatao",
            "/roko": "sab roko", "/chalu": "dobara chalu karo", "/auto": "PR comments ka jawab khud jaye ya aapke tap se"}
HELP = "\n".join(f"{k} - {v}" for k, v in COMMANDS.items()) + "\nNaya repo jodne ke liye uska GitHub link bhej do. Baaki sab buttons se hota hai."
HINGLISH = re.compile(r"[\u0900-\u097f]|\b(hai|hain|kar|karo|karna|krna|kr|nahi|ni|mein|mere|meri|aur|jaisa|jaisi|wala|wali|isko|yeh|ye|bhi|sahi|lagta|rha|raha)\b", re.I)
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
        data = q.get("data", "")
        reply = decide(c, data) if re.match(r"[areYNEW]:", data) else menu(c, data)
        try:
            core.tg("answerCallbackQuery", callback_query_id=q["id"], text=(reply or "OK")[:180])
        except RuntimeError:
            pass             # taps older than a few minutes can't be acknowledged; the decision still counts
        return reply and say(reply)
    command(c, (u["message"].get("text") or "").strip())


def command(c, text):
    cmd, _, arg = text.partition(" ")
    cmd, arg = cmd.split("@")[0].lower() if cmd.startswith("/") else cmd, arg.strip()
    cmd = {"/stop": "/roko", "/resume": "/chalu"}.get(cmd, cmd)
    known = lambda name: c.execute("SELECT 1 FROM repos WHERE name=?", (name,)).fetchone()
    if cmd == "/kaam":
        return show_work(c)
    if cmd == "/ideas":
        return show_ideas(c)
    if cmd in ("/repos", "/add"):
        m = REPO_RE.match(arg)
        if m:
            return say(add(c, f"{m[1]}/{m[2]}"))
        return say("Aise bhejo: /add owner/repo") if cmd == "/add" or arg else show_repos(c)
    if cmd == "/remove":
        m = REPO_RE.match(arg)
        return say(remove(c, f"{m[1]}/{m[2]}") if m else "Aise bhejo: /remove owner/repo")
    if cmd == "/run":
        m = REPO_RE.match(arg)
        if arg and not m:
            return say("Aise bhejo: /run owner/repo, ya sirf /run")
        return say(run_research(c, f"{m[1]}/{m[2]}" if m else ""))
    if cmd == "/roko":
        kv(c, "stopped", "1")
        stop_worker()
        say("Sab rok diya. Dobara shuru karne ko /chalu.")
        return tasks.close_all()
    if cmd == "/chalu":
        kv(c, "stopped", "0")
        kv(c, "paused_until", "0")
        kv(c, "paused_new", "0")
        return say("Phir se chalu.")
    if cmd == "/status":
        return say(status(c))
    if cmd == "/auto":
        if arg in ("on", "off"):
            kv(c, "auto", "1" if arg == "on" else "0")
        if kv(c, "auto") == "1":
            return say("Auto jawab CHALU: PR ke comment ka fix aur reply saare checks paas hone par khud jayega, aur main batata rahunga.",
                       [button("Band karo", "auto:off")], sound=False)
        return say("Auto jawab BAND: har jawab aapke tap ke baad jayega.", [button("Chalu karo", "auto:on")], sound=False)
    if cmd == "/code":
        return send_code(int(arg) if arg.isdecimal() else 0)
    if cmd == "/score":
        return say(tasks.score(c))
    if cmd == "/log":
        rows = c.execute("SELECT text, strftime('%H:%M', created, 'localtime') t FROM steps ORDER BY id DESC LIMIT 15").fetchall()
        return say("\n".join(f"{r['t']} {r['text']}" for r in reversed(rows)) or "Abhi kuch nahi.")
    if cmd == "/limits":
        m = re.fullmatch(r"(\d{1,2}) (\d{1,2})", arg)
        if m and 0 < int(m[1]) <= int(m[2]) <= 95:
            kv(c, "limits", json.dumps([int(m[1]), int(m[2])]))
            kv(c, "paused_until", "0")
            kv(c, "paused_new", "0")
        slow, pause = core.limits(c)
        return say(f"{slow}% ke baad naya kaam nahi, {pause}% ke baad sab ruka. Badalne ko: /limits 60 80 (zyada se zyada 95)")
    if cmd in ("/retry", "/drop") and arg.isdigit():
        return say(unstick(c, cmd, int(arg)))
    if cmd in ("/note", "/discord"):
        name, _, rest = arg.partition(" ")
        rest = rest.strip()
        if not rest or not known(name) or (cmd == "/discord" and not rest.isdigit()):
            return say(f"Aise bhejo: {cmd} owner/repo {'text' if cmd == '/note' else 'channel_id'} (pehle repo jodo)")
        if cmd == "/note":
            c.execute("INSERT INTO notes(repo,text) VALUES(?,?)", (name, rest))
        else:
            old = json.loads(c.execute("SELECT channels FROM repos WHERE name=?", (name,)).fetchone()["channels"])
            c.execute("UPDATE repos SET channels=? WHERE name=?", (json.dumps(sorted({*old, rest})), name))
        c.commit()
        return say("Save ho gaya. Agli baar use karunga.")
    table, rid, asked = (kv(c, "editing").split(":") + ["", ""])[:3]
    # Only the answer to a question I asked within the hour. A bare link is a new repo, not an answer.
    if rid and text and not text.startswith("/") and time.time() - float(asked or 0) < 3600 and not re.fullmatch(r"(https?://)?github\.com/\S+", text):
        if table == "words":
            if len({w.lower() for w in HINGLISH.findall(text)}) >= 2 or re.search(r"[\u0900-\u097f]", text):
                return say("Yeh Hinglish lag raha hai. Description hu-ba-hu GitHub par jaati hai, isliye English mein likho aur phir se bhejo. Kuch nahi bheja gaya.")
            kv(c, f"words:{rid}", "1")
            table = "actions"
        n = c.execute(f"UPDATE {'actions' if table == 'actions' else 'ideas'} SET status='revise', feedback=? "
                      "WHERE id=? AND status='pending'", (text, rid)).rowcount
        kv(c, "editing", "")
        return say("Samajh gaya, badal raha hoon." if n else "Us par faisla ho chuka hai.")
    link = re.search(r"github\.com/[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+", text)
    if link and (m := REPO_RE.match("https://" + link[0].rstrip("."))):
        name = f"{m[1]}/{m[2]}"
        kv(c, "add:" + digest(name), name)
        return say(f"{name} jodun?", [button("Haan, jodo", "add:" + digest(name))])
    close = difflib.get_close_matches(cmd.lower(), list(COMMANDS), n=2, cutoff=0.5) if cmd.startswith("/") else []
    if close:
        return say("Kya matlab tha?", [button(x, "cmd:" + x) for x in close])
    say(HELP)


def menu(c, data):
    """Buttons that only look, or change your own lists. Nothing public happens here."""
    kind, _, rest = data.partition(":")
    if kind == "auto" and rest in ("on", "off"):
        return command(c, "/auto " + rest) and None
    if kind == "cmd" and rest in COMMANDS:
        return command(c, rest) and None
    if kind == "add" and kv(c, "add:" + rest):
        return add(c, kv(c, "add:" + rest))
    m = re.fullmatch(r"(\w+):(\d+)", rest)
    if kind == "t" and m:
        what, tid = m[1], int(m[2])
        if what in ("retry", "drop"):
            return unstick(c, "/" + what, tid)
        if what == "why":
            return say(kv(c, f"samjhao:{tid}") or "Iske liye samjhaane ko kuch save nahi hai.") and None
        if what == "code":
            return send_code(tid) and None
    row = m and c.execute("SELECT name FROM repos WHERE rowid=?", (m[2],)).fetchone()
    if kind == "p" and row:
        if m[1] == "run":
            return run_research(c, row["name"])
        if m[1] == "del":
            return say(f"{row['name']} hataun?", [button("Haan, hatao", f"p:yes:{m[2]}")]) and None
        if m[1] == "yes":
            return remove(c, row["name"])
    return "Yeh button purana ho gaya."


def send_code(tid):
    f = core.DATA / "changes" / f"{tid}.diff"
    return core.send_file(f.name, f.read_text()) if f.exists() else say("Is task ka koi code save nahi hai.")


def add(c, name):
    c.execute("INSERT INTO repos(name) VALUES(?) ON CONFLICT(name) DO UPDATE SET want_run=1", (name,))
    kv(c, "off:" + name, "0")
    kv(c, "prep:" + name, "1")
    return f"{name} jud gaya. Kuch minute mein ideas aayenge, phir project install karke rakhunga taaki pehla badlav jaldi ho."


def active(c):
    return c.execute("SELECT rowid AS id, * FROM repos WHERE name NOT IN (SELECT substr(k,5) FROM kv WHERE k LIKE 'off:%' AND v='1')").fetchall()


def run_research(c, name):
    n = c.execute("UPDATE repos SET want_run=1 WHERE (?='' OR name=? COLLATE NOCASE) AND name NOT IN (SELECT substr(k,5) FROM kv WHERE k LIKE 'off:%' AND v='1')", (name, name)).rowcount
    c.commit()
    if not n:
        return f"{name or 'Koi repo'} list mein nahi hai. Uska GitHub link bhej do."
    return f"{name or f'{n} repo'} mein naye ideas dhundh raha hoon."


def show_repos(c):
    rows = active(c)
    if not rows:
        return say("Koi repo nahi juda. GitHub link bhej do.")
    for r in rows:
        say(r["name"], [button("Naye ideas", f"p:run:{r['id']}"), button("Hatao", f"p:del:{r['id']}")], sound=False)


def show_ideas(c):
    waiting = c.execute("SELECT * FROM ideas WHERE status='pending' ORDER BY id LIMIT 5").fetchall()
    for row in waiting:
        ideas.show(c, row, sound=False)
    idle = [r for r in active(c) if r["name"] not in {w["repo"] for w in waiting}]
    if idle or not waiting:
        say("Naye ideas kahan dhundun?" if idle else "Koi idea pending nahi. Repo jodne ko GitHub link bhejo.",
            [[button(r["name"], f"p:run:{r['id']}")] for r in idle] or None, sound=False)


def show_work(c):
    rows = c.execute("SELECT t.id, t.state, t.data, t.repo, i.body FROM tasks t JOIN ideas i ON i.id=t.idea "
                     "WHERE t.state NOT IN ('dropped','merged','closed') ORDER BY t.id").fetchall()
    for r in rows:
        data, tid = json.loads(r["data"]), r["id"]
        keys = []
        if r["state"] == "failed" or (r["state"] == "live" and data.get("failed_in")):
            keys.append(button("Dobara try", f"t:retry:{tid}"))
        if r["state"] in ("failed", "queued", "waiting", "ask", "code"):
            keys.append(button("Chhodo", f"t:drop:{tid}"))
        if r["state"] == "live":
            keys += [button("Samjhao", f"t:why:{tid}"), button("Code", f"t:code:{tid}")]
        if keys:          # everything else is already in the summary at the end
            say(f"{json.loads(r['body'])['title']}\n{r['repo']} · {STATES.get(r['state'], r['state'])} {data.get('pr_url', '')}", keys, sound=False)
    for a in c.execute("SELECT id FROM actions WHERE status='pending'").fetchall():
        tasks.show_action(c, a["id"])
    say(status(c) + ("" if rows else "\n\nAbhi koi kaam nahi chal raha. /ideas bhejo."))


def decide(c, data):
    """Apply a button press. The hash ties the tap to the exact content that was shown."""
    m = re.fullmatch(r"([areYNEW]):(\d+):([0-9a-f]{12})", data)
    table = "ideas" if m and m[1] in "are" else "actions"
    row = m and c.execute(f"SELECT * FROM {table} WHERE id=?", (m[2],)).fetchone()
    if not row or row["hash"] != m[3]:
        return "Us message ke baad yeh badal chuka hai. Sabse naya wala use karo."
    if row["status"] != "pending":
        return f"Yeh ho chuka hai ({row['status']})."
    key = m[1].lower()
    words = key == "w" or key == "e" and table == "actions" and row["kind"] == "pr" and tasks.needs_words(tasks.load(c, row["task"]), json.loads(row["body"]))
    if words or key == "e":
        kv(c, "editing", f"{'words' if words else table}:{row['id']}:{int(time.time())}")
        if words:
            return "PR ki description likho: English mein, 2-4 lines. Jo bhejoge wahi hu-ba-hu GitHub par dikhega, isliye mujhe instruction mat likhna."
        if table == "actions" and row["kind"] == "start":
            return "Maintainer ko kya kehna hai? Kisi bhi bhasha mein likho, main English mein bana kar pehle aapko dikhaunga."
        return "Kya badalna hai? Message mein likh do."
    new = {"a": "approved", "y": "approved", "r": "rejected", "n": "reject"}[key]
    c.execute(f"UPDATE {table} SET status=? WHERE id=? AND status='pending'", (new, row["id"]))
    c.commit()
    if table == "ideas":
        event(c, row["repo"], f"idea_{new}", f"idea {row['id']}", json.loads(row["body"])["title"])
        if new == "approved":
            tasks.create(c, row)
    return "Theek, kar raha hoon." if new == "approved" else "Theek, chhod diya."


def remove(c, name):
    """Forget a repo. A PR that is already open is still looked after, so nobody is left without an answer."""
    row = c.execute("SELECT name FROM repos WHERE name=? COLLATE NOCASE", (name,)).fetchone()
    if not row:
        return "Yeh repo list mein nahi hai. /repos dekho."
    name = row["name"]
    todo = [t for t in c.execute("SELECT id, state, data FROM tasks WHERE repo=? AND state NOT IN ('dropped','merged','closed')", (name,)).fetchall()]
    drop = [t for t in todo if not json.loads(t["data"]).get("pr")]
    if any(t["state"] == "code" for t in drop):
        stop_worker(("work",))        # other repos continue from their saved place within a minute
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
    return f"{name} hata diya. Wapas jodne ko uska link bhej do." + (f" Iske {kept} open PR par nazar rakhunga." if kept else "")


def unstick(c, cmd, tid):
    row = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    back = row and json.loads(row["data"]).get("failed_in")
    if cmd == "/retry" and back and row["state"] in ("failed", "live"):
        # A draft step is only a flag on a live task, every other step is a state.
        if back == "live":
            c.execute("UPDATE tasks SET data=json_set(data,'$.want_discord',json('true')) WHERE id=?", (tid,))
        else:
            c.execute("UPDATE tasks SET state=? WHERE id=?", (back, tid))
        c.execute("UPDATE tasks SET data=json_remove(data,'$.failed_in') WHERE id=?", (tid,))
        c.commit()
        return "Dobara try kar raha hoon."
    if cmd == "/drop" and row and row["state"] in ("failed", "queued", "waiting", "ask", "code"):
        if row["state"] == "code":
            stop_worker(("work",))   # other work continues from its saved place within a minute
        c.execute("UPDATE tasks SET state='dropped' WHERE id=?", (tid,))
        c.execute("UPDATE actions SET status='replaced' WHERE task=? AND status IN ('pending','approved','revise')", (tid,))
        c.commit()
        tasks.cleanup({"id": tid})
        return "Chhod diya."
    return "Is task ko abhi badal nahi sakte. /kaam dekho."


def status(c):
    out = [core.overview(c), "\nRepos:"]
    for r in active(c):
        n = c.execute("SELECT count(*) n FROM ideas WHERE repo=? AND status='pending'", (r["name"],)).fetchone()["n"]
        out.append(f"{r['name']}: {n} idea(s) aapke intezaar mein" + (", research line mein" if r["want_run"] else ""))
    done = {r["state"]: r["n"] for r in c.execute("SELECT state, count(*) n FROM tasks GROUP BY state")}
    usd = c.execute("SELECT coalesce(sum(usd),0) s FROM runs WHERE created > datetime('now','-7 days')").fetchone()["s"]
    out.append(f"\nPR comments ka jawab: {'khud (/auto off se band)' if kv(c, 'auto') == '1' else 'aapke tap se (/auto on se khud)'}")
    out.append(f"Merge: {done.get('merged', 0)}, band: {done.get('closed', 0)}")
    return "\n".join(out + [f"Pichhle 7 din ka Claude kharcha: ${usd:.2f} (API rate par)"])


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


def stop_worker(lanes=tuple(core.LANES)):
    """Kill the running worker groups. The held lock proves the saved pid is really ours."""
    for lane in lanes:
        held = lock(lane)
        if held:
            held.close()
            continue
        try:
            os.killpg(int((core.DATA / f"{lane}.pid").read_text()), signal.SIGTERM)
        except (OSError, ValueError):
            pass


def complain(c, what, e, every=6 * 3600):
    """Report a problem once every 6 hours, not every minute."""
    traceback.print_exc()
    detail = (e.stderr or "") if isinstance(e, subprocess.CalledProcessError) else str(e)
    key = "err:" + digest(what + type(e).__name__)
    if time.time() - float(kv(c, key) or 0) > every:
        kv(c, key, time.time())
        say(f"Dikkat ({what}): {cut(detail, 500) or type(e).__name__}", sound=True)


def run_actions(c):
    for r in c.execute("SELECT substr(k,9) id FROM kv WHERE k LIKE 'unshown:%' AND v='1'").fetchall():      # cards the network lost
        if c.execute("SELECT 1 FROM actions WHERE id=? AND status='pending'", (r["id"],)).fetchone():
            tasks.show_action(c, int(r["id"]))
        kv(c, "unshown:" + r["id"], "0")
    for a in c.execute("SELECT * FROM actions WHERE status='doing'").fetchall():
        c.execute("UPDATE actions SET status='pending' WHERE id=?", (a["id"],))
        c.commit()
        tasks.show_action(c, a["id"], "Yeh karte waqt main ruk gaya tha. Pehle GitHub dekho, wahan na ho to dobara tap karo.\n\n")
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
            tasks.show_action(c, a["id"], f"Nahi ho paya: {cut(detail, 400) or type(e).__name__}\nDobara tap karke try karo.\n\n")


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


def work(lane="work"):
    """One pass over everything that is waiting. Reaching a limit is normal: it keeps its place and continues later."""
    held = lock(lane)
    if not held:
        return
    core.LANE, c = lane, db()
    try:
        (core.DATA / f"{lane}.pid").write_text(str(os.getpgrp()))
        stopped = lambda: kv(c, "stopped") == "1"
        if not stopped() and time.time() >= float(kv(c, "paused_until") or 0):
            fresh = time.time() >= float(kv(c, "paused_new") or 0)       # at the lower limit only new work waits, not your open PRs
            (build if lane == "work" else think)(c, stopped, fresh)
    except Paused as e:
        key = "paused_new" if e.new_work else "paused_until"
        new = e.until > float(kv(c, key) or 0) + 60
        kv(c, key, e.until)
        when = time.strftime('%A %H:%M', time.localtime(e.until))
        if new:
            say(f"Naya kaam ruka hai: {e}. {when} par shuru hoga. Khule PR ke comments par kaam jaari rahega." if e.new_work
                else f"Ruk raha hoon: {e}. Kuch kho nahi gaya, {when} par aage badhunga.")
    except Exception as e:
        complain(c, "the worker", e)
    finally:
        now(c, "")


def build(c, stopped, fresh):
    """Everything that needs Docker, one at a time: there is memory for one project."""
    tasks.nobodys_turn(c, ("await_pr", "await_reply"))
    tasks.advance(c, stopped, ("respond", "code", "queued"), fresh)
    # Only once its AI rules are known, so a project that bans AI is never installed.
    for r in c.execute("SELECT name FROM repos JOIN kv ON k='prep:' || name WHERE v='1' AND policy IS NOT NULL").fetchall() if fresh else []:
        if stopped() or core.later(c, "prep " + r["name"]):
            continue
        kv(c, "prep:" + r["name"], "0")
        try:
            tasks.prepare_repo(c, r["name"])
        except Paused:
            kv(c, "prep:" + r["name"], "1")
            raise
        except Exception as e:
            if core.temporary(e) and core.put_off(c, "prep " + r["name"]):
                kv(c, "prep:" + r["name"], "1")
            else:
                complain(c, f"installing {r['name']}", e)
    for r in c.execute("SELECT substr(k,6) name FROM kv WHERE k LIKE 'prep:%' AND v='2'").fetchall():
        if stopped() or core.on_battery():       # heavy and never urgent
            break
        kv(c, "prep:" + r["name"], "0")
        try:
            tasks.refresh(c, r["name"])
        except Exception:
            traceback.print_exc()        # the next change installs it then


def think(c, stopped, fresh):
    """Everything that only reads and writes texts."""
    if kv(c, "searching"):           # the last search was cut off by a stop or a restart
        c.execute("UPDATE repos SET want_run=1 WHERE name=?", (kv(c, "searching"),))
        kv(c, "searching", "")
    for r in c.execute("SELECT * FROM ideas WHERE status='approved' AND id NOT IN (SELECT idea FROM tasks)").fetchall():
        tasks.create(c, r)           # approved, but something broke before the work was noted
    tasks.nobodys_turn(c, ("await_ask",))
    tasks.advance(c, stopped, ("ask", "live"))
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
    if not fresh:
        return
    for r in c.execute("SELECT name FROM repos WHERE want_run=1").fetchall():
        if stopped():
            return
        if core.later(c, "ideas " + r["name"]):
            continue
        core.check_limits(c, new_work=True)
        # Cleared first so a failure waits for /run instead of spending again every minute.
        kv(c, "searching", r["name"])
        c.execute("UPDATE repos SET want_run=0, last_run=date('now','localtime') WHERE name=?", (r["name"],))
        c.commit()
        try:
            ideas.propose(c, r["name"])
            kv(c, "later:ideas " + r["name"], "[0, 0]")
        except Paused:
            c.execute("UPDATE repos SET want_run=1 WHERE name=?", (r["name"],))
            c.commit()
            raise
        except Exception as e:
            if core.temporary(e) and core.put_off(c, "ideas " + r["name"]):
                c.execute("UPDATE repos SET want_run=1 WHERE name=?", (r["name"],))
                c.commit()
            else:
                complain(c, r["name"], e, every=0)       # you asked for this one, so you always hear how it ended
        finally:                     # a killed worker never gets here, that is how the next one knows
            kv(c, "searching", "")
    last = kv(c, "retro_day")
    late = last and last <= time.strftime("%Y-%m-%d", time.localtime(time.time() - 8 * 86400))     # the Mac was off on Sunday
    if (time.localtime().tm_wday == 6 or late) and last != time.strftime("%Y-%m-%d") and not stopped():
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
    try:
        core.tg("setMyCommands", commands=[{"command": k[1:], "description": v} for k, v in COMMANDS.items()])
    except RuntimeError:
        traceback.print_exc()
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
        except Exception as e:
            traceback.print_exc()
            c.rollback()
            try:
                say(f"Yeh karte waqt gadbad hui, dobara try karo: {cut(str(e), 200) or type(e).__name__}")
            except RuntimeError:
                pass
        kv(c, "offset", u["update_id"] + 1)
    idle = []
    for lane, key in core.LANES.items():
        held = lock(lane)
        if held:             # nothing is running, so clear a step left behind by a killed worker
            kv(c, key, "[]")
            held.close()
            idle.append(lane)
        elif hung(lane, kv(c, key)):
            stop_worker((lane,))
            say(f"Ek kaam {HUNG // 3600} ghante se ek hi jagah atka tha: {json.loads(kv(c, key) or '[0]')[0]}\nUse rok kar wahin se dobara shuru kar raha hoon.", sound=True)
    card(c)
    backup(c)
    if kv(c, "stopped") == "1":
        return
    serve(c)
    today = time.strftime("%Y-%m-%d")
    if time.localtime().tm_hour >= DAILY_HOUR and kv(c, "daily") != today:
        kv(c, "daily", today)
        # Only look for new ideas where none is waiting for you and there is room for another PR.
        c.execute("""UPDATE repos SET want_run=1 WHERE last_run < date('now','localtime')
                     AND name NOT IN (SELECT substr(k,5) FROM kv WHERE k LIKE 'off:%' AND v='1')
                     AND name NOT IN (SELECT repo FROM ideas WHERE status IN ('pending','revise'))
                     AND (SELECT count(*) FROM tasks WHERE repo=name AND state NOT IN ('dropped','merged','closed','failed')
                          AND coalesce(json_extract(data,'$.stale'),0)=0) < ?""", (core.SLOTS,))
        c.execute("INSERT OR REPLACE INTO kv SELECT 'prep:' || name, '2' FROM repos WHERE recipe IS NOT NULL "
                  "AND name NOT IN (SELECT substr(k,5) FROM kv WHERE k LIKE 'off:%' AND v='1')")
        c.commit()
        if c.execute("SELECT 1 FROM tasks WHERE state NOT IN ('dropped','merged','closed')").fetchone():
            say("Aaj ka haal\n" + status(c))
    log = core.DATA / "work.log"
    if log.exists() and log.stat().st_size > 5_000_000:
        log.unlink()
    with open(log, "a") as f:
        for lane in idle:
            subprocess.Popen([sys.executable, "-B", __file__, lane], stdout=f, stderr=f, stdin=subprocess.DEVNULL, start_new_session=True)


HUNG, STEPS = 2 * 3600, {}       # no single step takes this long: every AI run, test and download has its own time limit


def hung(lane, step):
    """Whether this worker has been at the very same step for hours. monotonic() stands still while the Mac sleeps."""
    if STEPS.get(lane, ("",))[0] != step:
        STEPS[lane] = (step, time.monotonic())
    return json.loads(step or "[]") != [] and time.monotonic() - STEPS[lane][1] > HUNG


def install():
    import plistlib
    need = [("the bot token (Keychain item oss-pilot-telegram)", core.secret("oss-pilot-telegram")),
            ("your Telegram ID (Keychain item oss-pilot-owner)", core.OWNER_ID)] + [(x, shutil.which(x)) for x in ("docker", "gh", "claude")]
    missing = [what for what, there in need if not there]
    if missing:
        sys.exit("Not installed, see the README. Missing: " + ", ".join(missing))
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
    {"listen": listen, "tick": tick, "work": work, "think": lambda: work("think"), "test": test, "install": install, "uninstall": uninstall}.get(
        sys.argv[1] if len(sys.argv) > 1 else "", lambda: print(__doc__))()
