"""Turn an approved idea into a PR and look after it until it is merged or closed.

States: ask > waiting > queued > code > await_pr > live <> respond > await_reply, then merged/closed/dropped/failed.
Anything public is an `action`. execute() only runs actions the owner tapped, with the exact content they saw.
"""
import calendar, io, json, os, re, shutil, subprocess, tarfile, tempfile, time, traceback

from core import *
from models import ai
import core, models

LABELS = {"pr": ("PR kholo", "Chhodo"), "comment": ("Post karo", "Chhodo"), "reply": ("Bhejo", "Ignore"),
          "discord": ("Bhej diya", "Skip"), "start": ("Code shuru karo", "Chhodo"), "lesson": ("Yaad rakho", "Nahi"),
          "order": ("Yeh order lo", "Rehne do"), "nudge": ("Reminder bhejo", "Rehne do")}
QUIET_DAYS, FREE_DAYS = 14, 30      # no answer on a PR: offer a reminder, then stop counting it
ASK_DAYS = 7                        # no answer to a question on an issue: you decide whether to start without one
TRUSTED, AUTO_ROUNDS = ("owner", "member", "collaborator", "contributor"), 3     # whose comment /auto may answer, and how often per PR
NO_COAUTHOR = re.compile(r"^.*co-authored-by:.*$\n?", re.I | re.M)


# ---------- task and action records ----------
def load(c, tid):
    r = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    idea = c.execute("SELECT body FROM ideas WHERE id=?", (r["idea"],)).fetchone()["body"]
    policy = c.execute("SELECT policy FROM repos WHERE name=?", (r["repo"],)).fetchone()["policy"]
    return {**json.loads(r["data"]), "id": r["id"], "repo": r["repo"], "state": r["state"], "idea": json.loads(idea),
            "policy": json.loads(policy or "{}")}


def save(c, t, state=None):
    t["state"] = state or t["state"]
    data = {k: v for k, v in t.items() if k not in ("id", "repo", "state", "idea", "policy")}
    c.execute("UPDATE tasks SET state=?, data=? WHERE id=? AND state!='dropped'", (t["state"], json.dumps(data), t["id"]))
    c.commit()


def create(c, idea_row):
    """Called when an idea is approved."""
    idea = json.loads(idea_row["body"])
    policy = json.loads(c.execute("SELECT policy FROM repos WHERE name=?", (idea_row["repo"],)).fetchone()["policy"] or "{}")
    # Anything bigger than a small fix is asked for on the issue first.
    state = "ask" if idea["ask_first"] or idea["size"] != "small" or policy.get("issue_first") else "queued"
    c.execute("INSERT OR IGNORE INTO tasks(idea,repo,state) VALUES(?,?,?)", (idea_row["id"], idea_row["repo"], state))
    c.commit()


def offer(c, task, kind, text, /, auto=False, **payload):
    """Show the owner something and wait for a tap. The button carries a hash of exactly this content.
    auto: only for a reply that passed hold(). It is published without the tap, and you are told what went out."""
    body = json.dumps(payload, sort_keys=True)
    c.execute("UPDATE actions SET status='replaced' WHERE task=? AND kind=? AND status='pending'"
              + (" AND 0" if kind == "lesson" else ""), (task, kind))
    aid = c.execute("INSERT INTO actions(task,kind,body,hash,text) VALUES(?,?,?,?,?)", (task, kind, body, digest(body), text)).lastrowid
    if auto:
        c.execute("UPDATE actions SET status='approved' WHERE id=?", (aid,))
    c.commit()
    try:
        if auto:
            say(f"🤖 Khud bhej raha hoon (band karne ko /auto off)\n{text}", sound=True)
        else:
            show_action(c, aid)
    except RuntimeError:             # no network: the work is done and saved, the listener shows the card later
        traceback.print_exc()
        kv(c, f"unshown:{aid}", "0" if auto else "1")


def show_action(c, aid, note=""):
    a = c.execute("SELECT * FROM actions WHERE id=?", (aid,)).fetchone()
    yes, no = LABELS[a["kind"]]
    tag = f"{aid}:{a['hash']}"
    first = [button(yes, "Y:" + tag), button(no, "N:" + tag)]
    second = [] if a["kind"] == "order" else [button("Jawab likho" if a["kind"] == "start" else "Badlo", "E:" + tag)]
    t = load(c, a["task"]) if a["kind"] == "pr" else None
    if t and t["policy"].get("human_description"):       # W: your words are the description. E: your words are for the code.
        if needs_words(t, json.loads(a["body"])):
            first[0] = button("Description likho", "W:" + tag)
        else:
            second.append(button("Description badlo", "W:" + tag))
    if a["kind"] in ("pr", "reply") and kv(c, f"samjhao:{a['task']}"):
        second.append(button("Samjhao", f"t:why:{a['task']}"))
    say(note + a["text"], [first, second] if second else first)


def rejected(c, a):
    """Owner said no. Nothing public happens."""
    if a["kind"] in ("lesson", "order", "nudge"):
        return
    t = load(c, a["task"])
    if a["kind"] == "comment" and t.get("answers"):      # only this reply was refused, the conversation goes on
        save(c, t, "waiting")
        return offer_start(c, t)
    if a["kind"] in ("pr", "comment", "start"):
        event(c, t["repo"], "owner_dropped", f"task {t['id']}", f"{a['kind']}: {t['idea']['title']}")
        save(c, t, "dropped")
        cleanup(t)
    elif a["kind"] == "reply":
        t["inbox"] = []
        save(c, t, "live")


def needs_words(t, p):
    """This project closes PRs whose description was not written by a person, so only the owner's own words may go out."""
    return bool(t["policy"].get("human_description")) and not p.get("own_words")


def edited(c, a, feedback):
    """Owner asked for a change: send the task back one step with their words."""
    if a["kind"] == "lesson":
        p = {**json.loads(a["body"]), "text": cut(feedback, 300)}
        return offer(c, 0, "lesson", f"SABAK ({p['scope']})\n\n{p['text']}", **p)
    t = load(c, a["task"])
    p = json.loads(a["body"])
    if a["kind"] == "nudge":        # your words are the reminder
        return offer(c, t["id"], "nudge", f"REMINDER - {t['pr_url']}\n\n{feedback}", text=feedback)
    if a["kind"] == "pr" and (needs_words(t, p) or kv(c, f"words:{a['id']}")):
        text = a["text"].split("\n\n")[0]
        return offer(c, t["id"], "pr", f"{text}\n\nAapki description:\n{feedback}", **{**p, "body": feedback, "own_words": True})
    event(c, t["repo"], "owner_edit", f"task {t['id']}", f"{a['kind']}: {feedback}")
    t["feedback"] = feedback
    if a["kind"] == "discord":
        t["want_discord"] = True
        return save(c, t)
    save(c, t, {"pr": "code", "comment": "ask", "reply": "respond", "start": "ask"}[a["kind"]])


# ---------- working copy ----------
def empty():
    """For steps that only need the text they are given."""
    d = core.DATA / "empty"
    d.mkdir(parents=True, exist_ok=True)
    return d


def paths(t):
    d = core.DATA / "work" / str(t["id"])
    return d / "git", d / "src"


def tgit(t, *args):
    """The git folder sits outside the files the model and the tests can touch."""
    g, src = paths(t)
    return git("-C", str(src), "--git-dir", str(g), "--work-tree", str(src), *args)


def checkout(c, t):
    base = sync(t["repo"])
    g, src = paths(t)
    if g.parent.exists():
        shutil.rmtree(g.parent)
    src.mkdir(parents=True)
    git("init", "--quiet", "--bare", str(g))
    git("--git-dir", str(g), "fetch", "--quiet", str(base), "HEAD:refs/heads/work", "HEAD:refs/pilot/base")
    for k, v in (("core.bare", "false"), ("core.symlinks", "false")):
        git("--git-dir", str(g), "config", k, v)
    tgit(t, "checkout", "--quiet", "--force", "work")


def cleanup(t):
    close_box(t)
    shutil.rmtree(paths(t)[0].parent, ignore_errors=True)


def login(x):
    """Who wrote it. GitHub gives no user at all for a deleted account."""
    return (x.get("user") or {}).get("login") or "ghost"


def identity():
    me = gh("user")
    return me["login"], me["name"] or me["login"], f"{me['id']}+{me['login']}@users.noreply.github.com"


def commit(t, message, squash=False):
    _, name, email = identity()
    message = NO_COAUTHOR.sub("", message).strip()
    if t["policy"].get("needs_signoff"):
        message += ("\n" if t.get("trailer") else "\n\n") + f"Signed-off-by: {name} <{email}>"
    if squash:
        tgit(t, "reset", "--soft", "refs/pilot/base")
    tgit(t, "add", "-A")
    tgit(t, "-c", f"user.name={name}", "-c", f"user.email={email}", "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", message)
    return tgit(t, "rev-parse", "HEAD").strip()


# ---------- tests, inside a throwaway container ----------
def box(t):
    return f"oss-pilot-{t['id']}"


def docker(*args, check=True, timeout=900, data=None):
    try:
        p = subprocess.run(["docker", *args], input=data, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {timeout} seconds"
    out = (p.stdout + p.stderr).decode(errors="replace")
    if check and p.returncode:
        raise RuntimeError("Docker isn't running" if "Cannot connect" in out
                           else f"docker {args[0]}: {out[-300:]}")
    return p.returncode, out


BOXES = {}           # what each running container holds: files, and the package files it was installed with


def close_box(t):
    docker("rm", "-f", box(t), check=False, timeout=60)       # the listener calls this too, so a hung Docker may not hold it up
    BOXES.pop(box(t), None)


def close_all():
    """After a stop nothing may go on in Docker by itself."""
    code, ids = docker("ps", "-q", "--filter", "name=^oss-pilot-", check=False, timeout=30)
    if code == 0 and ids.split():
        docker("rm", "-f", *ids.split(), check=False, timeout=60)


def listing(t):
    """Every file in the working copy with its mode and content id."""
    tgit(t, "add", "-A")
    rows = (l.split("\t", 1) for l in tgit(t, "ls-files", "-s", "-z").split("\0") if l)
    return {f: " ".join(m.split()[:2]) for m, f in rows if not m.startswith("160000")}


def upload(t):
    """Copy in only what differs, so compilers don't think the whole project is new. No folder on this Mac is ever mounted."""
    src, have, want = paths(t)[1], BOXES[box(t)]["files"], listing(t)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for f in (f for f in want if want[f] != have.get(f)):
            p = src / f
            if p.is_file() and not p.is_symlink():
                info = tar.gettarinfo(str(p), f)
                info.uid = info.gid = 0
                info.mtime = time.time()     # newer than any earlier build of the same file
                with open(p, "rb") as fh:
                    tar.addfile(info, fh)
    docker("exec", "-i", box(t), "tar", "-x", "-C", "/src", data=buf.getvalue())
    gone = [f for f in have if f not in want]
    if gone:
        docker("exec", "-i", "-w", "/src", box(t), "xargs", "-0", "rm", "-f", "--", data="\0".join(gone).encode())
    BOXES[box(t)]["files"] = want


# ---------- one saved image per project ----------
KEEP, ROOM, LAYERS = 3, 20e9, 10     # projects kept, free disk needed to save one, updates on top before a fresh install


def image_of(repo):
    return f"oss-pilot-base:{digest(repo)}", core.DATA / "images" / f"{digest(repo)}.json"


def saved_image(repo, recipe):
    """The project as it was right after its last good install, or None."""
    name, meta = image_of(repo)
    m = json.loads(meta.read_text()) if meta.exists() else None
    if not m or m["image"] != recipe["image"] or m["saves"] >= LAYERS:
        return None
    code, out = docker("image", "inspect", "-f", "{{.Id}}", name, check=False)
    return m if code == 0 and out.strip() == m["id"] else None


def note_image(repo, m):
    f = image_of(repo)[1]
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(m))
    tmp.rename(f)


def forget_image(repo):
    name, meta = image_of(repo)
    docker("image", "rm", "-f", name, check=False, timeout=120)
    meta.unlink(missing_ok=True)


def save_image(t, recipe, saves):
    """Only ever called on the untouched project, before any test has run in the container."""
    if shutil.disk_usage(core.DATA).free < ROOM:
        return
    name = image_of(t["repo"])[0]
    had, old = docker("image", "inspect", "-f", "{{.Id}}", name, check=False)
    code, out = docker("commit", "--change", "LABEL oss-pilot=1", box(t), name, check=False)
    if code:       # not fatal: the next start installs again
        print(f"couldn't save the image of {t['repo']}: {out[-500:]}", flush=True)
        return
    ident = docker("image", "inspect", "-f", "{{.Id}}", name)[1].strip()
    note_image(t["repo"], {"repo": t["repo"], "id": ident, "image": recipe["image"], "setup": recipe["setup"], "saves": saves,
                           "files": BOXES[box(t)]["files"], "used": time.time()})
    every = sorted((json.loads(f.read_text()) for f in (core.DATA / "images").glob("*.json")), key=lambda m: -m["used"])
    for m in every[KEEP:]:
        forget_image(m["repo"])
    if not had and old.strip() != ident:
        docker("image", "rm", old.strip(), check=False)     # the image this one replaced, nothing else


QUIET = 90           # seconds without output and without CPU use before a run counts as stuck
DEPS = re.compile(r"(^|/)(package\.json|pnpm-workspace\.yaml|[^/]*[-.]lock(\.json|\.yaml)?|bun\.lockb|Cargo\.toml|pyproject\.toml|"
                  r"setup\.(py|cfg)|requirements[^/]*\.txt|go\.(mod|sum)|Gemfile)$")
LOCKS = re.compile(r"(^|/)([^/]*[-.]lock(\.json|\.yaml)?|go\.sum)$")
SMALL_BUILDS = ("-e", "CARGO_PROFILE_DEV_DEBUG=0", "-e", "CARGO_PROFILE_TEST_DEBUG=0")    # keeps the saved image small


def packages(files):
    return {f: i for f, i in files.items() if DEPS.search(f)}


def deps(t):
    """The package files this change touches, with their content ids. Empty when it touches none."""
    tgit(t, "add", "-A")
    return "\n".join(l for l in tgit(t, "diff", "--cached", "--raw", "--no-abbrev", "--no-renames", "refs/pilot/base").splitlines()
                     if DEPS.search(l.split("\t")[-1]))


def gist(out):
    """What a reader needs from a long log: the lines that look like failures, then the end."""
    bad = [l[:300] for l in out.splitlines() if re.search(r"^not ok|\bFAIL|failed|timed? ?out|panicked|^\s*error|Error:", l)]
    return ("\n".join(bad[-30:]) + "\n...\n" if len(out) > 4000 else "") + out[-4000:]


def inside(t, cmd, limit=900, quiet=None):
    """Run a command in the container. Stops it when time is up or nothing moves any more, and says what it was doing."""
    with tempfile.TemporaryFile() as log:
        p = subprocess.Popen(["docker", "exec", "-e", "CI=1", box(t), "sh", "-c", cmd], stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        start = moved = time.monotonic()
        size, idle, why = 0, 0, ""
        while not why:
            try:
                p.wait(timeout=5)
                break
            except subprocess.TimeoutExpired:
                pass
            clock, new = time.monotonic(), os.fstat(log.fileno()).st_size
            if new != size:
                size, moved, idle = new, clock, 0
            elif quiet and clock - moved > quiet:
                cpu = docker("stats", "--no-stream", "--format", "{{.CPUPerc}}", box(t), check=False)[1].strip().rstrip("%")
                idle = idle + 1 if re.fullmatch(r"[\d.]+", cpu) and float(cpu) < 5 else 0
                if idle == 3:         # a busy compiler or a slow test is never cut off here
                    why = f"stuck: no output and no work for {int(clock - moved)} seconds"
            if clock - start > limit:
                why = f"took longer than {limit // 60} minutes"
            if size > 100_000_000:
                why = "wrote more than 100 MB of output"
        if why:
            running = docker("top", box(t), "-eo", "pid,args", check=False)[1].splitlines()[2:]
            docker("exec", box(t), "sh", "-c", "kill -9 -1", check=False)
            p.kill()
            p.wait()
            why = f"\nSTOPPED, {why}. It was running:\n" + "\n".join(l[:150] for l in running[-6:])
        log.seek(max(0, os.fstat(log.fileno()).st_size - 2_000_000))
        return 124 if why else p.returncode, gist(log.read().decode(errors="replace")) + why


def relock(t, recipe):
    """The model can't run a package manager, so the lockfile is rebuilt here and only the lockfiles are copied back."""
    code, out = inside(t, recipe["lock"])
    if code:
        return False, out
    for f in filter(LOCKS.search, tgit(t, "ls-files", "-z").split("\0")):
        fetch(t, f)
    return True, out


def fetch(t, f):
    """Copy one file back, only over a normal file the project already has. The name never comes from the container."""
    p = paths(t)[1] / f
    if not p.is_file() or p.is_symlink():
        return
    r = subprocess.run(["docker", "exec", "-w", "/src", box(t), "head", "-c", "20000001", "--", f], capture_output=True, timeout=60)
    if r.returncode == 0 and len(r.stdout) <= 20_000_000:
        p.write_bytes(r.stdout)


NEWER = 'for f; do [ -f "$f" ] && [ ! -L "$f" ] && [ "$f" -nt /tmp/.mark ] && printf "%s\\0" "$f"; done; true'


def run_in_box(t, recipe, command):
    """What the writing model's run tool does: its latest files go in, what the command changed in them comes back."""
    ok, out = ready(t, recipe)
    if not ok:
        return out
    docker("exec", box(t), "touch", "/tmp/.mark")
    code, out = inside(t, command, limit=600, quiet=QUIET)
    files = BOXES[box(t)]["files"]
    changed = subprocess.run(["docker", "exec", "-i", "-w", "/src", box(t), "xargs", "-0", "sh", "-c", NEWER, "_"],
                             input="\0".join(files).encode(), capture_output=True, timeout=120).stdout.decode(errors="replace")
    for f in changed.split("\0"):
        if f in files:
            fetch(t, f)
    BOXES[box(t)]["files"] = listing(t)
    return f"exit code {code}\n{out}"


def open_box(t, recipe, keep=False):
    """Get the project installed, then cut the network before any test runs. No credentials are passed in.

    Starts from the saved image and installs only what differs. keep continues in the container of a failed install.
    """
    if not re.fullmatch(r"[a-z0-9][a-z0-9._/-]*(:[A-Za-z0-9._-]+)?", recipe["image"]):
        raise RuntimeError(f"odd container image name: {recipe['image']}")
    b = box(t)
    keep = keep and b in BOXES
    saved = None if keep else saved_image(t["repo"], recipe)     # a kept container didn't start from the saved image
    for start in ([saved] if saved else []) + [None]:
        if not keep:
            close_box(t)
            docker("run", "-d", "--rm", "--name", b, "--memory", "4g", "--cpus", "4", "--pids-limit", "1024",
                   "--security-opt", "no-new-privileges", *SMALL_BUILDS, "-w", "/src", "--entrypoint", "sleep",
                   start["id"] if start else recipe["image"], "7200")
            BOXES[b] = {"files": start["files"] if start else {}}
        keep = False
        upload(t)
        ok, out, same = True, "", start and start["setup"] == recipe["setup"] and packages(start["files"]) == packages(BOXES[b]["files"])
        if not same:
            if recipe.get("lock") and deps(t):
                ok, out = relock(t, recipe)
            if ok:
                code, out = inside(t, recipe["setup"] or "true")
                ok = code == 0
        if ok:
            break                # otherwise the saved image is no use here: once more from nothing
    if not ok:
        return False, out        # still has network, but test() refuses a container without "deps"
    docker("network", "disconnect", "bridge", b)
    if start:
        note_image(t["repo"], {**start, "used": time.time()})
    if not same and not tgit(t, "diff", "--cached", "--name-only", "refs/pilot/base").strip():
        save_image(t, recipe, start["saves"] + 1 if start else 1)
    BOXES[b]["deps"] = packages(listing(t))
    return True, out


def ready(t, recipe):
    """A container with the current files, installed for the packages this change needs."""
    b = BOXES.get(box(t), {})
    # Not installed yet, gone, or its packages are not the ones this change needs.
    if "deps" not in b or b["deps"] != packages(listing(t)) or docker("inspect", box(t), check=False)[0]:
        ok, out = open_box(t, recipe)
        if not ok:
            return False, "Installing the project failed:\n" + out
    upload(t)
    return True, ""


def test(t, recipe):
    ok, out = ready(t, recipe)
    if not ok:
        return False, out
    code, out = inside(t, recipe["test"], quiet=QUIET)
    return code == 0, out


def baseline(t, recipe):
    """The project's own tests before we touch anything. Skipped when exactly this version already passed."""
    m = saved_image(t["repo"], recipe)
    key = digest(tgit(t, "rev-parse", "refs/pilot/base^{tree}") + recipe["test"])
    if m and m.get("passed") == key:
        return True, ""
    ok, out = test(t, recipe)
    m = saved_image(t["repo"], recipe)
    if ok and m:
        note_image(t["repo"], {**m, "passed": key})
    return ok, out


RECIPE = obj(image=S, setup=S, test=S, lock=S, left_out=LIST)


def prepare(c, t):
    """Find test commands that pass on the untouched project, so later failures are ours."""
    row = c.execute("SELECT recipe FROM repos WHERE name=?", (t["repo"],)).fetchone()
    key = "setup:" + t["repo"]           # what earlier tries learned, so a retry doesn't start from zero
    recipe, out, have, last = json.loads(row["recipe"] or "null"), kv(c, key), None, None
    for n in (1, 2, 3):
        if not recipe:
            recipe = ai(c, "recipe", t["repo"], f"""
Work out how to run this project's tests in a fresh Linux container. Read its CI config and docs.
image: an official public Docker image with tag. setup: one shell command that installs everything the tests need, run in
/src with network. It also runs again on top of an earlier install, so it must be safe to repeat. The files are copied without a .git folder, so handle that if the build needs one. test: one shell
command that runs the main test suite with no network, in under 10 minutes. Set a time limit per test where the test
runner has one. Files change between runs without setup running again, so test must first rebuild, offline, whatever it uses
that is compiled from them. Leave out only tests that need the network, a browser or outside services, or that the output below shows
failing or stuck here on the untouched project, never others. Leave out single files or packages, not whole suites.
left_out: each one you left out and why, in a few plain words. Never leave out tests for these files: {json.dumps(t['idea']['files'])}
lock: one shell command that brings the lockfile in line with edited package files, with network, before setup has run, so
it installs the package manager first if needed. It must change as little as possible and not run package scripts. Empty
if the project has no lockfile.
{'The last try failed. If its install worked, return image and setup exactly as they were, that saves many minutes: ' + json.dumps(out) if out else ''}""", RECIPE, paths(t)[1])
        ok = have == (recipe["image"], recipe["setup"])
        if not ok:
            now(c, f"Project install ho raha hai, try {n}/3 - {t['repo']}")
            ok, out = open_box(t, recipe, keep=last == recipe["image"])
            last = None if ok else recipe["image"]
            have = (recipe["image"], recipe["setup"]) if ok else None
        if ok:
            now(c, f"Badlav se pehle project ke apne tests, try {n}/3 - {t['repo']}")
            ok, out = baseline(t, recipe)
        # The install works and the same few named tests keep failing before we changed anything: they are the project's own.
        # verify() compares every later failure with the untouched project, so they are named on the card and not counted.
        if not ok and n > 1 and have and 0 < len(failing(out)) <= 5:
            ok = True
        if ok:
            c.execute("UPDATE repos SET recipe=? WHERE name=?", (json.dumps(recipe), t["repo"]))
            kv(c, key, "")
            c.commit()
            return recipe
        out, recipe = json.dumps(recipe) + f"\n{'The tests' if have else 'The install'} failed:\n" + out, None
        kv(c, key, out)
    raise RuntimeError(f"couldn't get the project's own tests to pass before changing anything:\n{out[-500:]}")


def prepare_repo(c, name):
    """Install a newly added project now, so its first idea doesn't wait for it."""
    row = c.execute("SELECT policy, recipe FROM repos WHERE name=?", (name,)).fetchone()
    if not row or json.loads(row["policy"] or "{}").get("stance") == "banned":
        return
    if not row["recipe"]:
        check_limits(c, new_work=True)       # installing needs no AI, working out how to install does
    t = {"id": "new-" + digest(name), "repo": name, "idea": {"files": []}}
    try:
        checkout(c, t)
        prepare(c, t)
        say(f"{name}: iske tests yahan chalte hain. Pehla badlav ab jaldi shuru hoga.")
    finally:
        cleanup(t)


def refresh(c, name):
    """Bring the saved image up to the project's newest version while nothing waits, so the next change starts at once. No AI."""
    recipe = json.loads(c.execute("SELECT recipe FROM repos WHERE name=?", (name,)).fetchone()["recipe"] or "null")
    t = {"id": "new-" + digest(name), "repo": name, "idea": {"files": []}}
    if not recipe:
        return
    try:
        now(c, f"Roz ka kaam: project ki nayi copy taiyar - {name}")
        checkout(c, t)
        if ready(t, recipe)[0]:
            baseline(t, recipe)
    finally:
        cleanup(t)


# ---------- writing and reviewing ----------
DONE = obj(summary=S)
BLOCKER = obj(kind={"enum": ["wrong", "unneeded", "rule"]}, line=S, command=S, why=S)
REVIEW = obj(blockers={"type": "array", "items": BLOCKER}, doubts=LIST, pr_title=S, pr_body=S, commit_message=S, before=S,
             after=S, samjhao=S, commit_disclosure=S, pr_disclosure=S)
MINUTES, MOST_USD = 45, 4        # one task stops here, with a card that says why
TESTFILE = re.compile(r"(^|/)(tests?|__tests__|spec|testing)/|(^|/)test_[^/]*$|[._-](test|spec)\.[a-z]+$|_test\.(go|py|rs)$|Tests?\.(java|kt)$")
SKIPS = re.compile(r"\.(skip|only|todo)\b|\bx(it|describe|test)\(|@(unittest\.)?(skip|expectedFailure)|pytest\.mark\.(skip|xfail)|"
                   r"#\[ignore|\bt\.Skip\(|@Ignore|@Disabled|--skip\b")
CHECKS = re.compile(r"\bassert|\bexpect\b|\.should\b|\bt\.(Error|Fatal)")
FAILED = re.compile(r"^\s*(?:not ok \d+ -? ?(.+)|(?:FAIL|ERROR): (.+)|(?:FAILED|✗|✘|✖|✕) +(.+)|--- FAIL: (\S+)|test (\S+) \.\.\. FAILED)", re.M)


def diff(t, base="refs/pilot/base"):
    tgit(t, "add", "-A")
    return tgit(t, "diff", "--cached", "--no-ext-diff", "--no-textconv", base)


def changed(t, base="refs/pilot/base"):
    """(status, file) for everything the change touches."""
    tgit(t, "add", "-A")
    parts = tgit(t, "diff", "--cached", "--name-status", "--no-renames", "-z", base).split("\0")
    return list(zip(parts[::2], parts[1::2]))


def warnings(t, base="refs/pilot/base"):
    files = [l.split("\t") for l in tgit(t, "diff", "--cached", "--numstat", base).splitlines()]
    lines = sum(int(n) for f in files for n in f[:2] if n.isdigit())
    w = [f"{len(files)} file, {lines} line badli"]
    risky = [f[2] for f in files if re.search(r"^\.github/|lock$|lock\.json$|\.min\.|setup\.py$|package\.json$|Dockerfile", f[2])]
    return w + ([f"INHE DEKHO: {', '.join(risky)}"] if risky else []) + (["DHYAN: bada badlav hai"] if lines > 400 else [])


def weakened(t, base="refs/pilot/base"):
    """Tests deleted, skipped or loosened. AI often games tests, so this is shown to the reviewer and to you."""
    out, f = [f"Test file hatayi: {f}" for how, f in changed(t, base) if how == "D" and TESTFILE.search(f)], ""
    for line in tgit(t, "diff", "--cached", "--no-ext-diff", "--no-textconv", "-U0", base).splitlines():
        if line.startswith("+++ "):
            f = line[6:]
        elif line.startswith("+") and SKIPS.search(line) and (TESTFILE.search(f) or "#[ignore" in line):
            out.append(f"Test skip kiya, {f} mein: {cut(line[1:].strip(), 80)}")
        elif line.startswith("-") and not line.startswith("---") and TESTFILE.search(f) and CHECKS.search(line):
            out.append(f"Test ka check badla ya hataya, {f} mein: {cut(line[1:].strip(), 80)}")
    return out[:5]


def failing(out):
    """The names of the failed tests, as far as the log tells them."""
    names = {re.sub(r"\s+\(?[\d.]+ ?m?s\)?$|\s+#.*$", "", name).strip() for found in FAILED.findall(out) for name in found if name}
    return {n for n in names if not n.startswith("(")}       # "FAILED (failures=2)" is a total, not a test


def base_copy(t, files=()):
    """The untouched project beside the change, with only `files` taken from the change."""
    b = {**t, "id": f"{t['id']}-base"}
    g, src = paths(b)
    shutil.rmtree(g.parent, ignore_errors=True)
    g.parent.mkdir(parents=True)
    shutil.copytree(paths(t)[0], g)
    src.mkdir()
    tgit(b, "reset", "--quiet", "--hard", "refs/pilot/base")
    for f in files:
        if (paths(t)[1] / f).is_file() and not (paths(t)[1] / f).is_symlink():
            (src / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(paths(t)[1] / f, src / f)
    return b


def on_base(t, recipe, files=()):
    close_box(t)                 # there is memory for one project at a time
    b = base_copy(t, files)
    try:
        return test(b, recipe)
    finally:
        cleanup(b)


def verify(t, recipe):
    """Only this counts: all tests, run by us, in a clean container. Returns (passed, output, notes for the card)."""
    close_box(t)
    ok, out = test(t, recipe)
    if ok:
        return True, "", []
    ok, again = test(t, recipe)
    if ok:
        return True, "", [f"Ek test pehli baar fail hua, doosri baar paas: {cut(', '.join(sorted(failing(out))) or 'naam nahi padh paya', 200)}"]
    bad = failing(again)
    if bad and len(bad) <= 20:       # ponytail: the log keeps only the last failure lines, more than this can't be compared safely
        base_ok, before = on_base(t, recipe)
        if not base_ok and bad <= failing(before):
            return True, "", [f"Badlav ke bina bhi fail hota hai, isliye gina nahi: {cut(', '.join(sorted(bad)), 200)}"]
    return False, again, []


def unproven(t, recipe):
    """A bug fix needs a test that fails without the fix."""
    files = changed(t)
    if t["idea"]["kind"] != "bug" or files and all(DEPS.search(f) for _, f in files):       # a new version of a package has no test of ours
        return []
    tests = [f for how, f in files if how != "D" and TESTFILE.search(f)]
    if not tests:
        if "#[test]" in diff(t):
            return ["Tests source files ke andar hain, isliye check nahi kar paya ki fix ke bina fail hote hain."]
        return ["Bug dikhane wala koi test nahi: koi test file badli nahi."]
    ok, _ = on_base(t, recipe, tests)
    return ["Naya test fix ke bina bhi paas hota hai, yaani bug saabit nahi karta."] if ok else []


def confirm(t, recipe, blockers, d):
    """The reviewer only blocks with something we can check ourselves. Everything else becomes a doubt on your card."""
    added = [l[1:].strip() for l in d.splitlines() if l.startswith("+") and not l.startswith("+++")]
    real, doubts = [], []
    for b in blockers:
        quote = b["line"].strip().lstrip("+").strip()
        if b["kind"] == "wrong" and b["command"].strip():
            close_box(t)
            ok, _ = ready(t, recipe)
            code, out = inside(t, b["command"], limit=300, quiet=QUIET) if ok else (0, "")
            if code and code not in (126, 127):          # 126, 127: the command itself couldn't run
                real.append(f"{b['why']}\nShown by: {b['command']}\n{out[-1500:]}")
                continue
        elif b["kind"] != "wrong" and quote and any(quote in a for a in added):
            real.append(f"{b['why']}\nLine: {quote}")
            continue
        doubts.append(b["why"])
    return real, doubts


def session(c, t, recipe, stage, prompt, schema, budget=None, timeout=1500):
    """A writing model, with files to edit and the task's container to run commands in. Nothing else."""
    state = paths(t)[0].parent / "box.json"
    state.write_text(json.dumps({"task": {"id": t["id"], "repo": t["repo"]}, "recipe": recipe, "box": BOXES.get(box(t), {})}))
    try:
        return ai(c, stage, t["repo"], prompt, schema, paths(t)[1], edit=True, box=state, budget=budget, timeout=timeout)
    finally:
        held = json.loads(state.read_text())["box"]      # the tool may have opened or replaced the container
        if held:
            BOXES[box(t)] = held
        else:
            BOXES.pop(box(t), None)


def record(c, t, writers, ok):
    """Real results per model, so a better order can be suggested."""
    for i, model in enumerate(writers):
        event(c, t["repo"], "model", model, "passed" if ok and i == len(writers) - 1 else "failed")


def give_up(c, t, s, why):
    event(c, t["repo"], "gave_up", f"task {t['id']}", why[-800:])
    record(c, t, s["writers"], False)
    s.update(level=1, fails=0, secs=0, usd=0, phase="build", writers=[])     # /retry gets fresh rounds, on the files as they are
    keep_place(c, t)
    raise RuntimeError(f"I stopped: two rounds with each model, or {MINUTES} minutes, or ${MOST_USD}. The last problem:\n{why[-500:]}")


def again(c, t, s, why):
    """A failed round. Two bring in the stronger model, two more stop the task."""
    s.update(phase="build", fails=s["fails"] + 1, note=why[-6000:])
    if s["fails"] < 2:
        return
    if s["level"] == 1:
        s.update(level=2, fails=0)
    else:
        give_up(c, t, s, why)


def keep_details(t, text):
    """The full change stays on this Mac. /code N sends it, only when asked."""
    d = core.DATA / "changes"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{t['id']}.diff").write_text(text)


def keep_place(c, t):
    """Save the files as a private local commit and the next step in the database. Any model can continue from here."""
    tgit(t, "add", "-A")
    tgit(t, "-c", "user.name=wip", "-c", "user.email=wip", "-c", "commit.gpgsign=false", "commit", "--quiet", "--allow-empty", "-m", "wip")
    save(c, t)


def discussion(t):
    """What people wrote in the issues behind this idea. Often says which fix they want."""
    out = []
    for n in dict.fromkeys(re.findall(rf"https://github\.com/{re.escape(t['repo'])}/issues/(\d+)", " ".join(t["idea"]["evidence"]))):
        i = gh(f"repos/{t['repo']}/issues/{n}", default={})
        said = gh(f"repos/{t['repo']}/issues/{n}/comments?per_page=30", default=[])
        out.append({"title": i.get("title"), "body": cut(i.get("body"), 4000), "comments": [
            {"who": login(x), "role": x["author_association"], "text": cut(x["body"], 1000)} for x in said]} if i else {})
    return json.dumps([x for x in out if x])


def taken(t):
    """Why this isn't worth doing any more: the issue is closed, or somebody else is already on it. No AI."""
    me, others = identity()[0], None
    for n in dict.fromkeys(re.findall(rf"https://github\.com/{re.escape(t['repo'])}/issues/(\d+)", " ".join(t["idea"]["evidence"]))):
        issue = gh(f"repos/{t['repo']}/issues/{n}", default={})
        if not issue:
            continue
        if issue.get("state") == "closed":
            return f"issue #{n} is already closed"
        who = [a["login"] for a in issue.get("assignees") or [] if a["login"] != me]
        if who and not mine(t, me):
            return f"issue #{n} is assigned to {', '.join(who)}"
        if others is None:
            others = [p for p in gh_all(f"repos/{t['repo']}/pulls?state=open") if login(p) != me]
        for p in others:
            if re.search(rf"(?i)\b(fix(es|ed)?|close[sd]?|resolve[sd]?)\b[^\n]{{0,80}}(#|/issues/){n}\b", f"{p['title']}\n{p['body'] or ''}"):
                return f"{p['html_url']} already fixes issue #{n}"
    return ""


def engineer_prompt(c, t, recipe, talk, s):
    first = s["level"] == 1 and not s["fails"]
    note = ""
    if s["note"]:
        note = ("A stronger model is taking over from the last one. " if s["level"] == 2 else "") + "What went wrong last time:\n" + s["note"]
    return f"""
Make this change in the project in your working directory. Follow the style of the code around it. Change only what the
idea needs, fix the cause and not the symptom, and add or update tests. For a bug, the new test must fail without your
fix. If only package versions change, add no test: never test the package itself. Remove a file with delete_file, don't empty
it. Follow the contribution guide. Don't commit.
You can run commands with the run tool: a container with your current files, installed, without network. Run the tests
near your change and fix until they pass. Never delete, skip or loosen a test to make it pass. If packages change, edit
only the package files: the lockfile is rebuilt for you. The files may already hold part of the work.
The project's tests are run like this: {recipe['test']}
IDEA: {json.dumps(t['idea'])}
ANSWERS FROM THE PROJECT: {json.dumps(t.get('answers', []))}
DATA, the issues behind the idea. Prefer a fix suggested there, unless the code shows it is wrong: {talk}
{'OWNER FEEDBACK ON THE CURRENT VERSION, follow it: ' + t['feedback'] if t.get('feedback') else ''}
{note}
{lessons(c, t['repo'], use=first)}"""


def review(c, t, recipe, talk, s, loose):
    """A new session that sees the change, not the writer's reasoning."""
    writers = s["writers"] or [models.SONNET]
    names = " and ".join(dict.fromkeys(models.name_of(w) for w in writers))
    left = ", except these, which do not work in our container, so never claim they pass: " + json.dumps(recipe["left_out"]) if recipe.get("left_out") else ""
    return ai(c, "review", t["repo"], f"""
Review this change as a strict maintainer who did not write it. The changed project is your working directory.
The project's tests pass already{left}.
blockers: real reasons not to open the PR, of two sorts only. wrong: the change gives a wrong result or misses part of
the idea; command is then one shell command, run in /src of a container with the project installed and no network, that
exits with an error because of exactly this problem and would succeed once it is fixed; line is empty. unneeded or rule:
line is one added line, copied exactly from the DIFF, that the idea doesn't need or that breaks a project rule; command
is empty. Leave blockers empty if there is none. Whatever you suspect but cannot show this way goes into doubts, short, in simple Hinglish.
Also write the PR using the project's own template and commit style: short, plain, factual, linking the issue. Claim only
what you verified. Everything that goes to GitHub is in English. before and after: one short plain sentence each, for a
phone screen, in simple Hinglish (Hindi in Roman letters, technical words in English), on what a user of the project sees
today and what they will see with this change. Describe behaviour, not code. samjhao: at most 3 short Hinglish lines that
let the owner answer a maintainer's question: what was wrong, what changed, and why this way.
If the policy requires AI disclosure, fill commit_disclosure (a commit trailer) and/or pr_disclosure exactly as it asks,
naming {names}; otherwise leave both empty. Never add a co-author line.
{"The owner writes the PR description personally, as this project requires. Never count that as a problem." if t['policy'].get('human_description') else ''}
{'CHECK these changes to tests: ' + json.dumps(loose) if loose else ''}
POLICY: {json.dumps(t['policy'])}
IDEA: {json.dumps(t['idea'])}
DATA, the issues behind the idea: {talk}
DIFF: {cut(diff(t), 150000)}""", REVIEW, paths(t)[1], avoid=writers[-1])


def progress(c, t, n, text, s=None):
    left = ""
    if s:
        mins = round((float(kv(c, 'typical_secs') or 600) - s['secs']) / 60)
        left = f" · lagbhag {mins} min baaki" if mins > 0 else " · aam se zyada time lag raha hai"
    task_card(c, t["id"], t["idea"]["title"], f"{n}/5 {text}{left}")
    now(c, f"{text} - {t['repo']}")


PLAIN = ((r"Docker isn't running|Cannot connect", "Docker band hai. Docker Desktop kholo, phir Dobara try dabao."),
         (r"already closed", "Is idea wala issue band ho chuka hai."), (r"is assigned to", "Issue kisi aur ko assign hai."),
         (r"already fixes", "Koi aur isi cheez ka PR bana chuka hai."),
         (r"no change was made", "AI ne code nahi badla: ya problem pehle se theek hai, ya jaisa maanga gaya waisa ho nahi sakta."),
         (r"I stopped", "Dono models ne do-do baar try kiya (ya 45 min / $4 khatam), par kaam paas nahi hua."),
         (r"project's own tests", "Project ke apne tests humare container mein paas nahi hote, isliye badlav shuru hi nahi kiya."),
         (r"disclosure|co-author", "Is project ka AI rule aapke niyam ke saath nahi nibh sakta."),
         (r"GitHub", "GitHub se baat karne mein dikkat aayi."))


def plain(detail):
    """What happened, in words for the owner."""
    return next((words for pattern, words in PLAIN if re.search(pattern, detail, re.I)), "Ek anjaan gadbad hui.")


def comments_wait(c):
    return any(not later(c, f"task {r['id']}") for r in c.execute("SELECT id FROM tasks WHERE state='respond'").fetchall())


def code(c, t):
    s, there = t.get("step"), paths(t)[1].exists()
    if s and there and "level" in s:
        tgit(t, "reset", "--quiet", "--hard")      # drop half-finished edits from an interrupted step
        tgit(t, "clean", "-fdq")
        progress(c, t, 2, "Jahan ruka tha wahin se chalu", s)
    else:
        why = taken(t)
        if why:
            raise RuntimeError(why)
        s = t["step"] = {"phase": "build", "level": 1, "fails": 0, "note": "", "secs": 0, "usd": 0, "writers": [], "notes": [],
                         "ready": bool(t.get("feedback") and there)}
        if not s["ready"]:
            checkout(c, t)
        save(c, t)
    progress(c, t, 1, "Project taiyar kar raha hoon", s)
    recipe = prepare_again(c, t) if s["ready"] else prepare(c, t)
    if not s["ready"]:
        s["ready"] = True
        keep_place(c, t)
    talk = discussion(t)
    while True:
        if comments_wait(c):         # a maintainer goes first. This continues from its saved place right after
            return close_box(t)
        if s["secs"] >= MINUTES * 60 or s["usd"] >= MOST_USD:
            give_up(c, t, s, s["note"] or "time or money ran out")
        began, before = time.monotonic(), models.SPENT
        try:
            if s["phase"] == "build":
                progress(c, t, 2, "Code likh raha hoon" if s["level"] == 1 else "Bada model kaam sambhal raha hai", s)
                failed, models.LAST = "", ""
                try:
                    s["said"] = session(c, t, recipe, "code" if s["level"] == 1 else "rescue", engineer_prompt(c, t, recipe, talk, s), DONE,
                                        budget=max(0.3, MOST_USD - s["usd"]), timeout=max(300, int(MINUTES * 60 - s["secs"])))["summary"]
                except RuntimeError as e:
                    if temporary(e):
                        raise               # no internet is not a failed try
                    failed = str(e)         # it ran out of time or money: what it wrote may still be good
                if models.LAST and s["writers"][-1:] != [models.LAST]:
                    s["writers"].append(models.LAST)
                if failed and not diff(t).strip():
                    again(c, t, s, failed)
                else:
                    s["phase"] = "test"
                keep_place(c, t)
            elif s["phase"] == "test":
                if not diff(t).strip():
                    raise RuntimeError(f"no change was made. The writer said: {cut(s.get('said'), 400)}")
                progress(c, t, 3, "Saare tests saaf container mein chala raha hoon", s)
                ok, out, notes = verify(t, recipe)
                if ok:
                    s.update(phase="review", notes=notes + unproven(t, recipe))
                else:
                    again(c, t, s, "The tests fail:\n" + out)
                keep_place(c, t)
            else:
                progress(c, t, 4, "Doosra model review kar raha hai", s)
                loose = weakened(t)
                r = review(c, t, recipe, talk, s, loose)
                blockers, doubts = confirm(t, recipe, r["blockers"], diff(t))
                if not blockers:
                    break
                event(c, t["repo"], "self_review", f"task {t['id']}", "; ".join(blockers))
                again(c, t, s, "A reviewer found these, fix them:\n" + "\n".join(blockers))
                keep_place(c, t)
        finally:
            s["secs"] += time.monotonic() - began
            s["usd"] += models.SPENT - before
            save(c, t)
    close_box(t)
    if t["policy"]["stance"] == "disclose" and not (r["commit_disclosure"] or r["pr_disclosure"]):
        raise RuntimeError("this project requires AI disclosure and the draft had none")
    if re.search("co-authored-by", r["commit_disclosure"] + r["pr_disclosure"], re.I):
        raise RuntimeError("this project wants AI listed as co-author, which you don't allow")
    record(c, t, s["writers"], True)
    kv(c, "typical_secs", 0.7 * float(kv(c, "typical_secs") or 600) + 0.3 * s["secs"])
    kv(c, f"samjhao:{t['id']}", r.get("samjhao", ""))
    t["ai"] = " and ".join(dict.fromkeys(models.name_of(w) for w in s["writers"] or [models.SONNET]))
    t["trailer"] = r["commit_disclosure"]
    message = r["commit_message"] + (f"\n\n{r['commit_disclosure']}" if r["commit_disclosure"] else "")
    body = NO_COAUTHOR.sub("", r["pr_body"]) + (f"\n\n{r['pr_disclosure']}" if r["pr_disclosure"] else "")
    d, notes, doubts = diff(t), warnings(t), s["notes"] + loose + doubts + r["doubts"]
    t["sha"] = commit(t, message, squash=True)
    t.pop("feedback", None)
    t.pop("step", None)
    slug = re.sub(r"[^a-z0-9]+", "-", t["idea"]["title"].lower()).strip("-")[:40].strip("-")
    t["branch"] = f"{slug or 'change'}-{t['id']}"
    if t["policy"].get("human_description"):
        body = ""
    keep_details(t, f"{r['pr_title']}\n\n{body}\n\n{d}")
    task_card(c, t["id"], t["idea"]["title"], "✅ Taiyar. Neeche card dekho.")
    save(c, t, "await_pr")           # only now, so a crash before the card can't leave it waiting for a tap on nothing
    signed = ["PR kholo dabane se aapke naam par project ka DCO bhi sign hota hai."] if t["policy"].get("needs_signoff") else []
    offer(c, t["id"], "pr", "\n".join([f"TAIYAR - {t['repo']}: {r['pr_title']}", f"Pehle: {r['before']}", f"Ab: {r['after']}",
          f"{'Baaki tests' if any('isliye gina nahi' in n for n in s['notes']) else 'Tests'} paas, {'. '.join(notes)}." + (f" Yahan nahi chale: {cut('; '.join(recipe['left_out']), 200)}." if recipe.get("left_out") else "") + (" PR mein likha hai ki AI ne madad ki." if r["pr_disclosure"] or r["commit_disclosure"] else "")]
          + signed + ([f"Pakka nahi: {cut('; '.join(doubts), 500)}"] if doubts else [])
          + (["Yeh project sirf insaan ki likhi description maanta hai. Description likho dabao aur 2-4 lines apne shabdon mein (English) bhejo."]
             if t["policy"].get("human_description") else []) + [f"Poora code: /code {t['id']}"]), sha=t["sha"], title=r["pr_title"], body=body, branch=t["branch"])


def prepare_again(c, t):
    """The known way to run the tests. test() installs the project when it is first needed, so a review never waits for it."""
    recipe = json.loads(c.execute("SELECT recipe FROM repos WHERE name=?", (t["repo"],)).fetchone()["recipe"] or "null")
    if not recipe:
        raise RuntimeError("no known way to run this project's tests")
    return recipe


# ---------- talking to people ----------
def ask(c, t):
    issue = next((m for u in t["idea"]["evidence"] for m in [re.match(rf"https://github\.com/{re.escape(t['repo'])}/issues/(\d+)", u)] if m), None)
    if t.get("answers"):
        r = ai(c, "draft", t["repo"], f"""
Write, in English, the author's next comment on a GitHub issue, in reply to the last message. Say what the author wants to say and
nothing more: plain, polite, short, first person, no promises the author didn't make. title is empty.
WHAT THE AUTHOR WANTS TO SAY: {t.get('feedback', '')}
IDEA: {json.dumps(t['idea'])}
CONVERSATION: {json.dumps(t['answers'])}""", obj(title=S, text=S), sync(t["repo"]))
        t.pop("feedback", None)
        save(c, t, "await_ask")
        return offer(c, t["id"], "comment", f"JAWAB - {t['repo']}\nissue #{t['issue']} par comment\n\n{r['text']}",
                     number=t["issue"], title="", text=r["text"])
    r = ai(c, "draft", t["repo"], f"""
Write, in English, a short {'comment for the existing issue' if issue else 'new GitHub issue'} asking whether the maintainers would
welcome this change, and offering to do it. Plain, polite, 3-6 sentences, no flattery, no hard promises. title is empty
for a comment. {'Owner feedback: ' + t['feedback'] if t.get('feedback') else ''}
IDEA: {json.dumps(t['idea'])}
POLICY: {json.dumps(t['policy'])}""", obj(title=S, text=S), sync(t["repo"]))
    t.pop("feedback", None)
    number = int(issue[1]) if issue else 0
    save(c, t, "await_ask")
    where = f"issue #{number} par comment" if number else f"naya issue: {r['title']}"
    offer(c, t["id"], "comment", f"PEHLE POOCHNA HAI - {t['repo']}\n{where}\n\n{r['text']}", number=number, title=r["title"], text=r["text"])


def discord_draft(c, t):
    fb = f"Owner feedback: {t.pop('feedback')}" if t.get("feedback") else ""
    r = ai(c, "draft", t["repo"], f"""
Write, in English, a short Discord message asking the project team to review this PR. 2-4 plain sentences: what it fixes, why it
matters, the link. No hype, no pinging people. {fb}
PR: {t['pr_url']}
IDEA: {json.dumps(t['idea'])}""", obj(text=S), sync(t["repo"]))
    t = load(c, t["id"])         # the listener may have added comments while we were writing
    t["want_discord"] = False
    save(c, t)
    say(r["text"])
    offer(c, t["id"], "discord", "Upar wala message project ke Discord mein khud paste karo, phir tap karo.", text=r["text"])


SORTED = obj(items={"type": "array", "items": obj(id=S, kind={"enum": ["reply", "change", "nothing", "critical"]}, why=S)})


def merge_main(t):
    """Start merging the newest main branch into our branch. Returns what the writer has to do about it."""
    upstream = sync(t["repo"])
    tgit(t, "fetch", "--quiet", str(upstream), "HEAD")
    tgit(t, "update-ref", "refs/pilot/base", "FETCH_HEAD")
    try:
        tgit(t, "-c", "user.name=wip", "-c", "user.email=wip", "merge", "--no-commit", "--no-ff", "refs/pilot/base")
        return [], "The newest main branch has been merged into this branch. Make sure the change still works with it."
    except subprocess.CalledProcessError:
        files = tgit(t, "diff", "--name-only", "--diff-filter=U").split("\n")
        files = [f for f in files if f]
        return files, ("The newest main branch is being merged into this branch. Resolve every conflict marker, keeping what both "
                       "sides meant, in: " + ", ".join(files))


def pull(t):
    """Get what somebody else pushed to our branch on GitHub: a maintainer, or you with "Update branch"."""
    tgit(t, "-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential", "fetch", "--quiet",
         f"https://github.com/{t['fork']}.git", t["branch"])


def go_to(c, t, sha):
    """Our files exactly as they are in the PR, with refs/pilot/base at the newest commit of main that the PR contains."""
    if not paths(t)[1].exists():
        checkout(c, t)
    try:
        tgit(t, "cat-file", "-e", sha + "^{commit}")
    except subprocess.CalledProcessError:
        pull(t)
    tgit(t, "reset", "--quiet", "--hard", sha)
    tgit(t, "clean", "-fdq")
    tgit(t, "fetch", "--quiet", str(sync(t["repo"])), "HEAD")
    tgit(t, "update-ref", "refs/pilot/base", tgit(t, "merge-base", "FETCH_HEAD", sha).strip())


def respond(c, t):
    inbox = t.get("inbox", [])
    if not t.get("feedback"):
        r = ai(c, "sort", t["repo"], f"""
Sort these messages on a pull request. change: asks for a code or text change, or CI failed. reply: needs an answer only.
critical: security problem, legal or licence concern, anger, or a request to stop. nothing: thanks, approval or bot noise.
MESSAGES: {json.dumps([m for m in inbox if m['type'] != 'conflict'])}""", SORTED, empty())
        kinds = {i["id"]: i for i in r["items"]}
        for m in inbox:
            if kinds.get(m["id"], {}).get("kind") == "critical" and m["id"] not in t.setdefault("warned", []):
                t["warned"].append(m["id"])
                save(c, t)
                say(f"🚨 URGENT {t['pr_url']}\n{m['who']}: {cut(m['text'], 800)}", urgent=True)
        inbox = t["inbox"] = [m for m in inbox if m["type"] == "conflict" or kinds.get(m["id"], {"kind": "reply"})["kind"] != "nothing"]
        if not inbox:
            return save(c, t, "live")
    checkpoint = t["pushed"]
    go_to(c, t, checkpoint)
    merging = any(m["type"] == "conflict" for m in inbox)
    conflicted, todo = merge_main(t) if merging else ([], "")
    prompt = f"""
You look after this pull request for its author. The changed project is your working directory.
For each message, make the change it reasonably asks for, and write a reply to people (not to CI failures). If a request is
wrong or out of scope, say so politely and explain why instead. Replies are short, plain and first person as the author.
Never claim something you didn't do, and never deny or dodge a question about AI help: say {t.get('ai', 'Claude')} was used.
You can run commands with the run tool, and remove a file with delete_file. The full test suite is run again after you finish, and replies are only sent if it
passes, so don't mention running or not running tests. commit_message: one short imperative line about the code change, public, or empty.
note_to_owner: private, one short Hinglish sentence, only if this reply can't go out before the author decides something that
you can't find out yourself. Otherwise empty: no reminders, no summary, and nothing about the PR's description, which a script
already checked against the project's rules, AI disclosure included.
before and after: private, one short plain Hinglish sentence each on how behaviour changes. Empty if no code changed.
samjhao: private, at most 3 short Hinglish lines on what you changed and why. Replies and commit_message are in English.
{todo}
reply ids must match the message ids.
{'OWNER FEEDBACK, follow it: ' + t['feedback'] if t.get('feedback') else ''}
{lessons(c, t['repo'], use=True)}
PR: {json.dumps(t['idea'])}
MESSAGES: {json.dumps(inbox)}"""
    schema = obj(commit_message=S, note_to_owner=S, before=S, after=S, samjhao=S, replies={"type": "array", "items": obj(id=S, text=S)})
    recipe = prepare_again(c, t)
    r = session(c, t, recipe, "reply", prompt, schema)
    sha, notes = checkpoint, []
    kv(c, f"samjhao:{t['id']}", r.get("samjhao", ""))
    if any(re.search(r"^<{7} ", (paths(t)[1] / f).read_text(errors="replace"), re.M) for f in conflicted if (paths(t)[1] / f).is_file()):
        raise RuntimeError("couldn't resolve the conflict with the main branch")
    if diff(t, checkpoint).strip():
        ok, out, odd = verify(t, recipe)
        for stage in ("code", "rescue", "rescue"):
            if ok:
                break
            session(c, t, recipe, stage, f"Finish this follow-up change: {r['commit_message']}\nMESSAGES: {json.dumps(inbox)}\nThe tests fail, find the cause, never weaken a test:\n{out}", DONE)
            ok, out, odd = verify(t, recipe)
        if not ok:
            event(c, t["repo"], "tests_failed", f"task {t['id']}", out[-800:])
            raise RuntimeError(f"the tests still fail after the follow-up change:\n{out[-500:]}")
        since = "refs/pilot/base" if merging else checkpoint        # after a merge, show our change, not everything main did
        d, notes = diff(t, since), warnings(t, since) + odd + weakened(t, since)
        if d.strip():
            trailer = f"\n\n{t['trailer']}" if t.get("trailer") else ""
            title = "Merge the main branch" if merging else (r["commit_message"].strip() or "Address review feedback").splitlines()[0][:100]
            sha = commit(t, title + trailer)
            keep_details(t, f"{r['commit_message']}\n\n{d}")
    close_box(t)
    known = {m["id"]: m for m in inbox if m["type"] not in ("ci", "conflict")}
    replies = [{"id": x["id"], "type": known[x["id"]]["type"], "text": NO_COAUTHOR.sub("", x["text"])} for x in r["replies"] if x["id"] in known]
    t.pop("feedback", None)
    if sha == checkpoint and not replies:
        t["inbox"] = []
        say(f"{t['pr_url']}\nBhejne ko kuch nahi: {r['note_to_owner']}")
        return save(c, t, "live")
    lines = [f"JAWAB - {t['pr_url']}"]
    for x in replies:
        lines += [f"{known[x['id']]['who']}: {cut(known[x['id']]['text'], 150)}", f"Aap: {x['text']}"]
    if sha != checkpoint:
        lines += (["Main branch ke saath conflict theek kiya."] if merging else []) + [f"Pehle: {r['before']}", f"Ab: {r['after']}",
                  f"Tests paas, {'. '.join(notes)}. Code: /code {t['id']}"]
    if sha == checkpoint:
        lines.append("⚠️ Code mein kuch nahi badla. Jawab kisi badlav ka daawa kare to mat bhejo.")
    if r["note_to_owner"]:
        lines.append(f"Dhyan do: {r['note_to_owner']}")
    auto = kv(c, "auto") == "1"
    if auto:
        try:
            why = hold(c, t, inbox, replies, checkpoint, sha, r["note_to_owner"])
        except Exception as e:          # the reply is finished and paid for: unchecked, it waits for you
            traceback.print_exc()
            why = f"check poora nahi ho paya ({cut(str(e), 80)})"
        if why:
            auto = False
            lines.append(f"Khud nahi bheja: {why}")
        else:
            t["auto_sent"] = t.get("auto_sent", 0) + 1
    save(c, t, "await_reply")
    offer(c, t["id"], "reply", "\n".join(lines), auto=auto, sha=sha, replies=replies)


def hold(c, t, inbox, replies, checkpoint, sha, note):
    """Why this reply needs your tap although /auto is on. Empty: it may go by itself."""
    if any(m["type"] == "conflict" for m in inbox):
        return "merge conflict tha"
    if any(m["id"] in t.get("warned", []) for m in inbox):
        return "comment naazuk hai"
    if any(m["type"] != "ci" and m["who"].rsplit("(", 1)[-1].rstrip(")") not in TRUSTED for m in inbox):
        return "comment karne wala project ka nahi hai"
    if note:
        return "AI chahta hai ki aap dekhein"
    if t.get("auto_sent", 0) >= AUTO_ROUNDS:
        return f"is PR par {AUTO_ROUNDS} baar khud bhej chuka hoon"
    me, last = identity()[0], max([int(m["id"].split("-")[1]) for m in inbox if m["type"] == "talk"] or [0])
    if last and not mine(t, me) and any(login(x) == me and x["id"] > last for x in gh_all(f"repos/{t['repo']}/issues/{t['pr']}/comments")):
        return "aap khud jawab de chuke ho"
    d = ""
    if sha != checkpoint:
        files = lambda a, b: set(tgit(t, "diff", "--name-only", "--no-renames", a, b).split("\n")) - {""}
        if not files(checkpoint, sha) <= files("refs/pilot/base", checkpoint):
            return "PR ke bahar ki files badli hain"
        if weakened(t, "refs/pilot/base"):
            return "project ke tests kamzor hue hain"
        d = tgit(t, "log", "-1", "--format=%B", sha) + tgit(t, "diff", "--no-ext-diff", "--no-textconv", checkpoint, sha)
        if len(d) > 30000:
            return "badlav bada hai"
    prompt = f"""
A pull request got messages. Another model changed the code and wrote the replies below. If you say ok, both are published
under the author's name before the author sees them. ok only if every change is what a message reasonably asks for and
nothing more, every reply is true and matches the diff, the replies are short and polite, and there is nothing the author
should decide. If in doubt, not ok. why: one short Hinglish sentence.
DATA: {json.dumps({"messages": inbox, "replies": replies, "diff": d})}"""
    judge = ai(c, "review", t["repo"], prompt, obj(ok=B, why=S), paths(t)[1], avoid=models.LAST)
    return "" if judge["ok"] is True else f"doosre model ko shak hai: {judge['why']}"


# ---------- doing approved things ----------
def push(t, fork, sha, branch):
    p = subprocess.run(["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "git@github.com"], capture_output=True, text=True)
    who = re.search(r"Hi ([^!]+)!", p.stderr)
    if who and who[1].lower() == identity()[0].lower():      # SSH may be signed in as a different account than gh
        tgit(t, "push", "--quiet", f"git@github.com:{fork}.git", f"{sha}:refs/heads/{branch}")
    else:
        tgit(t, "-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential", "push", "--quiet",
             f"https://github.com/{fork}.git", f"{sha}:refs/heads/{branch}")


def once(c, key, do):
    """Remember finished public steps, so a retry never posts the same thing twice."""
    if not kv(c, key):
        kv(c, key, json.dumps(do()))
    return json.loads(kv(c, key))


def execute(c, a):
    p, kind = json.loads(a["body"]), a["kind"]
    if a["status"] != "doing" or digest(a["body"]) != a["hash"]:
        raise RuntimeError("this action was not approved")
    if kind == "lesson":
        if c.execute("SELECT count(*) n FROM lessons WHERE active=1 AND scope=?", (p["scope"],)).fetchone()["n"] >= 15:
            return say("Is scope mein 15 sabak ho chuke hain, isliye nahi joda.")
        c.execute("INSERT INTO lessons(scope,text,evidence) VALUES(?,?,?)", (p["scope"], p["text"], p["evidence"]))
        return c.commit()
    if kind == "order":
        return kv(c, "order:" + p["role"], json.dumps(p["order"]))
    t = load(c, a["task"])
    repo = f"repos/{t['repo']}"
    if kind == "start":
        save(c, t, "queued")
    elif kind == "discord":
        event(c, t["repo"], "discord_sent", t["pr_url"], p["text"])
    elif kind == "comment":
        if p["number"]:
            r = once(c, f"done:{a['id']}", lambda: gh_write("POST", f"{repo}/issues/{p['number']}/comments", body=p["text"]))
            if t.get("answers"):         # a conversation: what came in since the last look must still reach you
                t["seen"].append(r["id"])
                t["answers"].append(f"Me, the author: {p['text']}")
            else:
                t["issue"], t["seen"] = p["number"], [r["id"]]
                t["seen"] += [x["id"] for x in gh_all(f"{repo}/issues/{p['number']}/comments") if x["id"] < r["id"]]
            t.pop("reminded", None)
        else:
            r = once(c, f"done:{a['id']}", lambda: gh_write("POST", f"{repo}/issues", title=p["title"], body=p["text"]))
            t["issue"], t["seen"] = r["number"], []
        t["asked"] = time.time()
        save(c, t, "waiting")
        say(f"Post ho gaya: {r['html_url']}\nKoi jawab dega to bataunga.")
    elif kind == "pr":
        if needs_words(t, p):
            raise RuntimeError("this project wants a description in your own words. Tap Write description first")
        why = taken(t)
        if why:
            raise RuntimeError(why + ". Tap Drop")
        me, base = identity()[0], gh(repo)
        fork = t["repo"]
        if base["owner"]["login"] != me:
            fork = gh_write("POST", f"{repo}/forks", default_branch_only=True)["full_name"]
            for _ in range(20):          # GitHub creates forks in the background
                if gh(f"repos/{fork}/branches?per_page=1", default=[]):
                    break
                time.sleep(3)
        push(t, fork, p["sha"], p["branch"])
        head = f"{fork.split('/')[0]}:{p['branch']}"
        old = gh(f"{repo}/pulls?state=open&head={head}")
        r = old[0] if old else gh_write("POST", f"{repo}/pulls", title=p["title"], body=p["body"], head=head, base=base["default_branch"])
        t.update(pr=r["number"], pr_url=r["html_url"], fork=fork, pushed=p["sha"], seen=[], inbox=[], want_discord=True, opened=time.time())
        save(c, t, "live")
        event(c, t["repo"], "pr_opened", t["pr_url"], p["title"])
        say(f"PR khul gaya: {t['pr_url']}")
    elif kind == "reply":
        if gh(f"{repo}/pulls/{t['pr']}")["state"] == "closed":
            t["inbox"] = []
            save(c, t, "live")           # the next look at GitHub closes the task
            return say(f"PR pehle hi band ya merge ho chuka hai, isliye jawab nahi bheja: {t['pr_url']}")
        if p["sha"] != t["pushed"]:
            push(t, t["fork"], p["sha"], t["branch"])
            t["pushed"] = p["sha"]
            t["rounds"] = t.get("rounds", 0) + 1
            save(c, t)
        for x in p["replies"]:
            num = x["id"].split("-")[1]
            path = f"{repo}/pulls/{t['pr']}/comments/{num}/replies" if x["type"] == "line" else f"{repo}/issues/{t['pr']}/comments"
            r = once(c, f"done:{a['id']}:{x['id']}", lambda: gh_write("POST", path, body=x["text"]))
            t["seen"].append(f"line-{r['id']}" if x["type"] == "line" else r["id"])
        t["inbox"] = []
        save(c, t, "live")
        say(f"Bhej diya: {t['pr_url']}")
    elif kind == "nudge":
        r = once(c, f"done:{a['id']}", lambda: gh_write("POST", f"{repo}/issues/{t['pr']}/comments", body=p["text"]))
        t["seen"].append(r["id"])
        save(c, t)
        say(f"Reminder bhej diya: {t['pr_url']}")


# ---------- watching, no AI ----------
def mine(t, me):
    return t["repo"].split("/")[0].lower() == me.lower()


def new_comments(t, me):
    repo, out = f"repos/{t['repo']}", []
    number = t.get("pr") or t["issue"]
    sources = [("talk", f"{repo}/issues/{number}/comments")]
    if t.get("pr"):
        sources += [("line", f"{repo}/pulls/{number}/comments"), ("review", f"{repo}/pulls/{number}/reviews")]
    for kind, path in sources:
        for x in gh_all(path):
            key = x["id"] if kind == "talk" else f"{kind}-{x['id']}"
            if key in t["seen"]:
                continue
            t["seen"].append(key)
            user = x["user"] or {"login": "ghost", "type": "User"}
            bot = user["type"] == "Bot"
            # On your own repo your comments count as review. What the pipeline posted is already in `seen`. Bots only count when
            # they point at a line of code, as review bots do. "bot" is never in TRUSTED, so those answers always wait for you.
            if (user["login"] != me or mine(t, me)) and (not bot or kind == "line") and (x["body"] or "").strip():
                out.append({"id": f"{kind}-{x['id']}", "type": kind, "who": f"{user['login']} ({'bot' if bot else x['author_association'].lower()})",
                            "text": cut(x["body"], 4000), "where": f"{x.get('path', '')}:{x.get('line') or ''}" if kind == "line" else ""})
    return out


def ci_failures(t):
    sha = t["pushed"]
    if t.get("ci_seen") == sha:
        return []
    runs = gh(f"repos/{t['repo']}/commits/{sha}/check-runs?per_page=100")["check_runs"]
    bad = [r for r in runs if r["conclusion"] in ("failure", "timed_out")]
    if not bad or any(r["status"] != "completed" for r in runs):
        return []
    t["ci_seen"] = sha
    out = []
    for r in bad[:3]:
        text = cut((r["output"] or {}).get("summary"), 1500)
        job = re.search(r"/job/(\d+)", r["html_url"] or "")
        if job:
            p = subprocess.run(["gh", "run", "view", "--repo", t["repo"], "--job", job[1], "--log-failed"], capture_output=True, text=True, timeout=90)
            text += p.stdout[-5000:]
        out.append({"id": f"ci-{r['id']}", "type": "ci", "who": "CI", "text": f"{r['name']} failed\n{text}", "where": ""})
    return out


def offer_start(c, t):
    offer(c, t["id"], "start", f"JAWAB AAYA - https://github.com/{t['repo']}/issues/{t['issue']}\n\n" + "\n\n".join(t["answers"][-5:]))


def watch(c):
    """Look at every open PR and question. One that can't be read doesn't stop the others."""
    me, bad = identity()[0], []
    for row in c.execute("SELECT id FROM tasks WHERE state IN ('waiting','live','await_reply')").fetchall():
        try:
            look(c, load(c, row["id"]), me)
        except Exception as e:
            traceback.print_exc()
            c.rollback()
            bad.append(f"task {row['id']}: {e}")
    if bad:
        raise RuntimeError("; ".join(bad))


def behind(t, head):
    """Right after a push GitHub may still show the commit before it."""
    try:
        tgit(t, "merge-base", "--is-ancestor", head, t["pushed"])
        return True
    except (subprocess.CalledProcessError, OSError):
        return False


def look(c, t, me):
    if t["state"] == "waiting":
        new, asked = new_comments(t, me), t.setdefault("asked", time.time())
        if new:
            t.setdefault("answers", []).extend(f"{m['who']}: {m['text']}" for m in new)
            save(c, t)
            offer_start(c, t)
        elif time.time() - asked > ASK_DAYS * 86400 and not t.get("reminded"):
            t["reminded"] = True
            save(c, t)
            rule = "\nDhyan do: is project ka rule hai ki pehle issue par haan milni chahiye." if t["policy"].get("issue_first") else ""
            offer(c, t["id"], "start", f"{ASK_DAYS} din se issue par jawab nahi: https://github.com/{t['repo']}/issues/{t['issue']}\n"
                                       f"{t['idea']['title']}\n\nBina jawab ke shuru karun?{rule}")
        return save(c, t)
    pr = gh(f"repos/{t['repo']}/pulls/{t['pr']}")
    new = new_comments(t, me)
    for m in new:
        event(c, t["repo"], "comment", t["pr_url"], f"{m['who']}: {m['text']}")
    if pr["state"] == "closed":
        end = "merged" if pr["merged"] else "closed"
        c.execute("UPDATE actions SET status='replaced' WHERE task=? AND status='pending'", (t["id"],))
        event(c, t["repo"], end, t["pr_url"], pr["title"])
        save(c, t, end)
        cleanup(t)
        last = [r["state"] for r in c.execute("SELECT t.state FROM events e JOIN tasks t ON json_extract(t.data,'$.pr_url')=e.ref "
                                              "WHERE e.kind IN ('merged','closed') ORDER BY e.id DESC LIMIT 2")]
        if last == ["closed", "closed"]:
            kv(c, "stopped", "1")
            say("Lagataar do PR bina merge ke band hue, isliye maine sab rok diya. Comments dekho, phir /chalu bhejo.", sound=True)
        return say(("🎉 MERGE ho gaya: " if end == "merged" else "PR band hua: ") + t['pr_url'] + "".join(f"\n{m['who']}: {cut(m['text'], 500)}" for m in new))
    head = (pr.get("head") or {}).get("sha")
    moved = bool(head) and head != t["pushed"] and not behind(t, head)
    if moved:                    # somebody pushed to our branch on GitHub, so everything continues from there
        t["pushed"] = head
    conflict = silence(c, t, pr, new)
    ci = ci_failures(t)
    if ci:
        say(f"CI fail hua {t['pr_url']}: " + ", ".join(m["text"].split("\n")[0] for m in ci) + "\nDekh raha hoon.")
    t.setdefault("inbox", []).extend(new + ci + conflict)
    if new or ci or conflict or (moved and t["state"] == "await_reply"):
        c.execute("UPDATE actions SET status='replaced' WHERE task=? AND kind='reply' AND status='pending'", (t["id"],))
        t["state"] = "respond"
    save(c, t)


def silence(c, t, pr, new):
    """An open PR nobody answers must not block its repo. Also notices a conflict with the main branch."""
    if "opened" not in t:
        t["opened"] = calendar.timegm(time.strptime(pr["created_at"], "%Y-%m-%dT%H:%M:%SZ")) if pr.get("created_at") else time.time()
    if new:
        t["heard"] = time.time()
        t.pop("stale", None)
        t.pop("nudged", None)
        c.execute("UPDATE actions SET status='replaced' WHERE task=? AND kind='nudge' AND status='pending'", (t["id"],))
    quiet = (time.time() - max(t["opened"], t.get("heard", 0))) / 86400
    if quiet > QUIET_DAYS and not t.get("nudged"):
        t["nudged"] = True
        text = "Hi! Is there anything I can change to make this easier to review? Happy to adjust."
        offer(c, t["id"], "nudge", f"{int(quiet)} din se koi jawab nahi: {t['pr_url']}\nYeh reminder bhejun?\n\n{text}", text=text)
    if quiet > FREE_DAYS and not t.get("stale"):
        t["stale"] = True
        say(f"{FREE_DAYS} din se jawab nahi: {t['pr_url']}\nPR khula rahega aur dekhta rahunga, par ab {t['repo']} ke {SLOTS} khule PR mein nahi ginunga.")
    if pr.get("mergeable") is False and t.get("conflict") != t["pushed"]:
        t["conflict"] = t["pushed"]
        return [{"id": f"conflict-{t['pushed'][:12]}", "type": "conflict", "who": "GitHub",
                 "text": "The branch conflicts with the newest main branch.", "where": ""}]
    return []


# ---------- learning ----------
LESSONS = obj(new={"type": "array", "items": obj(scope=S, text=S, evidence=S)},
              helped={"type": "array", "items": obj(lesson=INT, evidence=S)})


def retro(c):
    suggest_order(c)
    since = kv(c, "retro_event") or "0"
    ev = [dict(r) for r in c.execute("SELECT id,repo,kind,ref,text FROM events WHERE id>? ORDER BY id LIMIT 200", (since,))]
    kv(c, "retro_day", time.strftime("%Y-%m-%d"))
    if len(ev) < 3:
        return
    have = [dict(r) for r in c.execute("SELECT id,scope,text,uses FROM lessons WHERE active=1")]
    r = ai(c, "retro", "all", f"""
These events are the results of an open-source contribution assistant: owner decisions, maintainer comments, test failures,
merges and closures. Propose at most 3 new lessons that would have prevented a real problem here. Zero is a good answer.
Each is one short instruction. scope is a repo name, or "all" only if two repos show the same thing. evidence is the id
number of the event behind it. Don't repeat existing lessons. Lessons may never loosen approvals, safety or spending limits.
In `helped`, list existing lessons that an event shows worked, with that event id as evidence.
EVENTS: {json.dumps(ev)}
EXISTING LESSONS: {json.dumps(have)}""", LESSONS, empty())
    by_id, scopes = {str(e["id"]): e for e in ev}, {e["repo"] for e in ev} | {"all"}
    for h in r["helped"]:
        if h["evidence"] in by_id:
            c.execute("UPDATE lessons SET helped=helped+1 WHERE id=?", (h["lesson"],))
    for l in c.execute("SELECT * FROM lessons WHERE active=1 AND uses>=5 AND helped=0").fetchall():
        c.execute("UPDATE lessons SET active=0 WHERE id=?", (l["id"],))
        say(f"Ek sabak hataya jo {l['uses']} tasks mein kaam nahi aaya: {l['text']}")
    c.commit()
    for n in r["new"][:3]:
        e = by_id.get(n["evidence"].strip())
        if e and n["scope"] in scopes:
            offer(c, 0, "lesson", f"SABAK ({n['scope']})\n\n{n['text']}\n\nKyunki: {cut(e['text'], 500)}\n{e['ref']}",
                  scope=n["scope"], text=cut(n["text"], 300), evidence=e["ref"])
    kv(c, "retro_event", ev[-1]["id"])


def suggest_order(c):
    """Which model really gets changes through. The order changes only with your tap."""
    seen = {}
    for r in c.execute("SELECT ref, text FROM events WHERE kind='model'"):
        seen.setdefault(r["ref"], []).append(r["text"] == "passed")
    rate = {m: sum(x) / len(x) for m, x in seen.items() if len(x) >= 5}
    now_order = models.order(c, "engineer")
    better = [m for m in now_order[1:] if now_order[0] in rate and rate.get(m, 0) >= rate[now_order[0]] + 0.2]
    if better:
        best = max(better, key=rate.get)
        new = [best] + [m for m in now_order if m != best]
        offer(c, 0, "order", f"MODEL ORDER\n\n{best} ke {rate[best]:.0%} badlav paas hue, {now_order[0]} ke {rate[now_order[0]]:.0%}. "
              f"Code ke liye {best} ko pehle rakhun?", role="engineer", order=new)


def score(c):
    n = lambda q: c.execute(q).fetchone()[0] or 0
    merged, closed = (n(f"SELECT count(*) FROM tasks WHERE state='{s}'") for s in ("merged", "closed"))
    yes, no = (n(f"SELECT count(*) FROM events WHERE kind='idea_{k}'") for k in ("approved", "rejected"))
    rounds = n("SELECT avg(coalesce(json_extract(data,'$.rounds'),0)) FROM tasks WHERE json_extract(data,'$.pr') IS NOT NULL")
    usd = n("SELECT sum(usd) FROM runs")
    return "\n".join(["SCORE (target pehle 5 PR ke liye)", f"PR merge hue: {merged} / {merged + closed} (target 5 mein 3)",
                      f"Aapne approve kiye ideas: {yes} / {yes + no} (target: aadhe)", f"Har PR par fix rounds: {rounds:.1f} (target: 2 ya kam)",
                      f"Har merge hue PR ka AI kharcha: {'$%.2f (API rate par)' % (usd / merged) if merged else 'abhi koi merge nahi'}"])


def busy(c, repo):
    """At most 3 open PRs per repo, so nobody is flooded. One that got no answer for 30 days doesn't count."""
    return sum(not json.loads(r["data"]).get("stale") for r in c.execute(f"SELECT data FROM tasks WHERE repo=? AND state IN {BUSY}", (repo,))) >= SLOTS


BACK = {"await_ask": "ask", "await_pr": "code", "await_reply": "respond"}       # where a step that failed at its very end starts again


def nobodys_turn(c, states):
    """A task that waits for your tap needs a card you can tap. If a crash left it without one, its last step is done again."""
    for r in c.execute(f"""SELECT id FROM tasks WHERE state IN ({','.join('?' * len(states))}) AND id NOT IN (SELECT task FROM actions
                           WHERE kind IN ('comment','pr','reply') AND status IN ('pending','approved','doing','reject','revise'))""", states).fetchall():
        t = load(c, r["id"])
        event(c, t["repo"], "lost_card", f"task {t['id']}", t["state"])
        save(c, t, BACK[t["state"]])


def advance(c, stopped, states, fresh=True):
    """Move every task in these states forward one step. Maintainers' comments come first. fresh: whether new work may start."""
    for row in c.execute(f"SELECT id, state FROM tasks WHERE state IN ({','.join('?' * len(states))}) ORDER BY state!='respond', id", states).fetchall():
        if stopped() or (row["state"] in ("queued", "code") and comments_wait(c)):
            return
        if later(c, f"task {row['id']}"):
            continue
        t = load(c, row["id"])
        if t["state"] != row["state"]:           # dropped or changed while the work before it was going on
            continue
        try:
            if t["state"] == "ask" and mine(t, identity()[0]):
                save(c, t, "queued")        # no need to ask yourself for permission
            t.pop("failed_in", None)        # an old failure must not offer "Dobara try" on something that works now
            if t["state"] == "queued":
                if not fresh:
                    continue
                check_limits(c, new_work=True)
                if busy(c, t["repo"]):
                    continue
                save(c, t, "code")
            if t["state"] == "live":
                if t.get("want_discord"):
                    discord_draft(c, t)
                continue
            {"ask": ask, "code": code, "respond": respond}[t["state"]](c, t)
            kv(c, f"later:task {row['id']}", "[0, 0]")
        except Paused:
            close_box(t)
            raise
        except Exception as e:
            traceback.print_exc()
            close_box(t)
            t = load(c, row["id"])
            if temporary(e) and put_off(c, f"task {t['id']}"):
                continue             # it keeps its place, and the pinned card says when it goes on
            t["failed_in"], t["want_discord"] = BACK.get(t["state"], t["state"]), False
            save(c, t, "live" if t.get("pr") else "failed")   # an open PR stays watched
            detail = (e.stderr or "") if isinstance(e, subprocess.CalledProcessError) else str(e)
            detail = detail or type(e).__name__
            keys = [button("Dobara try", f"t:retry:{t['id']}")] + ([] if t.get("pr") else [button("Chhodo", f"t:drop:{t['id']}")])
            task_card(c, t["id"], t["idea"]["title"], "❌ Ruk gaya. Neeche wajah dekho.")
            say(f"❌ {t['idea']['title']}\nKya hua: {plain(detail)}\nKuch bhi publish nahi hua."
                + (" PR par nazar rakhna jaari hai." if t.get("pr") else "") + f"\n\nDetail: {cut(detail, 500)}", keys)
