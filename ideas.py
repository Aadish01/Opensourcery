"""Find out what a project wants and turn it into ideas for the owner to approve."""
import base64, json, re

from core import *
import core

MAX_IDEAS = 4
POLICY = obj(stance={"enum": ["banned", "disclose", "allowed", "unstated"]}, quote=S, file=S,
             disclosure_format=S, needs_signoff=B, issue_first=B, human_description=B, external_policy_links=LIST)
IDEA = obj(title=S, kind={"enum": ["bug", "feature", "performance", "refactor", "docs", "design", "tests"]},
           problem=S, approach=S, files=LIST, evidence=LIST, value=SCORE, merge_chance=SCORE,
           size={"enum": ["small", "medium", "large"]}, risk=S, ask_first=B)
IDEAS = obj(direction=S, ideas={"type": "array", "items": IDEA})


def research(name):
    info = gh(f"repos/{name}")
    if info["archived"]:
        raise RuntimeError(f"{name} is archived, so it can't accept PRs")
    issue = lambda i: {"url": i["html_url"], "title": i["title"], "labels": [l["name"] for l in i["labels"]],
                       "comments": i["comments"], "assigned": bool(i["assignees"]), "updated": i["updated_at"],
                       "body": cut(i["body"], 900)}
    seen, issues = set(), []
    for sort in ("updated", "comments"):
        for i in gh(f"repos/{name}/issues?state=open&sort={sort}&per_page=50"):
            if "pull_request" not in i and i["html_url"] not in seen:
                seen.add(i["html_url"])
                issues.append(issue(i))
    merged, refused = [], []
    for p in gh(f"repos/{name}/pulls?state=closed&sort=updated&direction=desc&per_page=60"):
        row = {"url": p["html_url"], "title": p["title"], "by": p["author_association"], "body": cut(p["body"], 300)}
        if p["merged_at"]:
            merged.append(row)
        elif len(refused) < 12:
            row["last_comments"] = [{"by": x["author_association"], "text": cut(x["body"], 500)}
                                    for x in gh(f"repos/{name}/issues/{p['number']}/comments?per_page=100")[-3:]]
            refused.append(row)
    return {
        "about": {"url": info["html_url"], "description": info["description"], "language": info["language"],
                  "stars": info["stargazers_count"], "last_push": info["pushed_at"]},
        "open_issues": issues, "merged_prs": merged, "closed_without_merge": refused,
        "open_prs": [{"url": p["html_url"], "title": p["title"]} for p in gh(f"repos/{name}/pulls?state=open&per_page=100")],
        "releases": [{"url": r["html_url"], "name": r["name"] or r["tag_name"], "notes": cut(r["body"], 1500)}
                     for r in gh(f"repos/{name}/releases?per_page=4")],
        "milestones": [{"url": m["html_url"], "title": m["title"], "text": cut(m["description"], 400)}
                       for m in gh(f"repos/{name}/milestones")],
    }


AI_WORDS = re.compile(r"\b(AI|LLMs?|copilot|claude|chatgpt|agentic|genai)\b", re.I)
RULE_LINK = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/blob/([\w.-]+)/([\w./-]*(?:contributing|policy|\bai\b)[\w./-]*)", re.I)


def said_about_ai(name):
    """What maintainers said about AI when they closed PRs. Rules are often only linked from there."""
    out = []
    for p in gh(f"repos/{name}/pulls?state=closed&sort=updated&direction=desc&per_page=60"):
        if not p["merged_at"] and len(out) < 15:
            out += [f"{x['html_url']}: {cut(x['body'], 2000)}" for x in gh(f"repos/{name}/issues/{p['number']}/comments?per_page=100")
                    if x["author_association"] in ("OWNER", "MEMBER", "COLLABORATOR") and AI_WORDS.search(x["body"] or "")]
    return out


def linked_rules(texts):
    found = {}
    for repo, ref, file in sorted({m for t in texts for m in RULE_LINK.findall(t)})[:5]:
        r = gh(f"repos/{repo}/contents/{file}?ref={ref}", default={})
        if isinstance(r, dict) and r.get("content"):
            found[f"{repo}:{file}"] = base64.b64decode(r["content"]).decode(errors="replace")[:60000]
    return found


def read_policy(c, name, path):
    org = name.split("/")[0]
    docs = {}
    # Org-wide files live in a separate .github repo that the clone doesn't contain.
    for f in ("CONTRIBUTING.md", ".github/CONTRIBUTING.md", "AI_POLICY.md"):
        r = gh(f"repos/{org}/.github/contents/{f}", default={})
        if r.get("content"):
            docs[f"{org}/.github:{f}"] = base64.b64decode(r["content"]).decode(errors="replace")[:20000]
    said = said_about_ai(name)
    local = [f.read_text(errors="replace") for f in path.rglob("*") if re.match(r"(contributing|ai_policy|readme)", f.name, re.I)
             and f.is_file() and ".git" not in f.parts and "node_modules" not in f.parts][:20]
    docs.update(linked_rules(said + local + list(docs.values())))
    if said:
        docs["maintainer comments"] = "\n\n".join(said)
    p = claude(c, "policy", name, BUILD, "medium", f"""
Find this project's rules about AI or LLM generated contributions. Check CONTRIBUTING, AI policy files, PR and issue
templates, code of conduct, AGENTS.md, README, and docs, and grep for AI, LLM, generative, Copilot, ChatGPT and Claude.
stance: banned (includes "substantial" or autonomous-agent bans), disclose (any disclosure or tag required), allowed,
or unstated. Maintainers enforcing a rule in comments counts as a rule. quote: the exact sentence copied verbatim that supports the stance, or empty if unstated. file: where it is (a path in the repo, or a DATA key).
disclosure_format: what they require, or empty. needs_signoff: whether a DCO sign-off is required. issue_first: whether
an issue or approval is expected before a PR. human_description: whether PR descriptions must be written by a person. external_policy_links: links to contribution rules hosted elsewhere.
DATA (rules kept outside this repo, and what maintainers said): {json.dumps(docs)}""", POLICY, path)
    # Check the quote really exists, so a made-up policy can't slip through.
    squash = lambda s: re.sub(r"\W+", "", s).lower()
    p["verified"] = p["stance"] == "unstated" and not said
    if p["quote"] and len(squash(p["quote"])) > 10:
        f = (path / p["file"]).resolve()
        text = docs.get(p["file"], "")
        if not text and path.resolve() in f.parents and f.is_file():
            text = f.read_text(errors="replace")
        p["verified"] = squash(p["quote"]) in squash(text)
    c.execute("UPDATE repos SET policy=? WHERE name=?", (json.dumps(p), name))
    c.commit()
    return p


def urls_in(x):
    return set(re.findall(r'https://github\.com/[^\s"\\)>\]]+', json.dumps(x)))


def keep(idea, known):
    """Drop evidence we never fetched, then drop ideas left with none."""
    idea["evidence"] = [u for u in idea["evidence"] if u in known]
    return bool(idea["evidence"])


def show(c, row):
    i = json.loads(row["body"])
    lines = [f"IDEA {row['id']} - {row['repo']}: {i['title']}", f"Now: {i['problem']}", f"After: {i['approach']}",
             f"{i['size'].capitalize()} {i['kind']}, value {i['value']}/5, merge chance {i['merge_chance']}/5. Risk: {i['risk']}", i["evidence"][0]]
    tag = f"{row['id']}:{row['hash']}"
    say("\n".join(lines), [{"text": "Approve", "callback_data": "a:" + tag}, {"text": "Reject", "callback_data": "r:" + tag},
                           {"text": "Edit", "callback_data": "e:" + tag}])


def propose(c, name):
    path = sync(name)
    policy = read_policy(c, name, path)
    if policy["stance"] == "banned" or not policy["verified"]:
        why = "bans AI contributions" if policy["stance"] == "banned" else "has an AI policy I couldn't confirm"
        return say(f"Skipping {name}: it {why}.\n\"{policy['quote']}\"\nSource: {policy['file'] or 'maintainer comments on closed PRs'}")
    data = research(name)
    own = name.split("/")[0].lower() == gh("user")["login"].lower()
    past = [{"title": json.loads(r["body"])["title"], "status": r["status"], "feedback": r["feedback"]}
            for r in c.execute("SELECT * FROM ideas WHERE repo=? ORDER BY id DESC LIMIT 40", (name,))]
    notes = [r["text"] for r in c.execute("SELECT text FROM notes WHERE repo=? ORDER BY id DESC LIMIT 30", (name,))]
    for ch in json.loads(c.execute("SELECT channels FROM repos WHERE name=?", (name,)).fetchone()["channels"]):
        notes += discord_messages(ch)
    out = claude(c, "plan", name, PLAN, "high", f"""
You are choosing contributions for an outside contributor to this project. The repo is your working directory.
First work out where the maintainers are heading from releases, milestones, merged PRs and discussions, and what they
refuse from PRs closed without merging. Write that as `direction` in 2 short plain sentences.
Then propose at most {MAX_IDEAS} ideas, best first. Fewer is better than weak ones, and zero is a valid answer.
Rules:
- Read the relevant code before proposing, and confirm the problem still exists there. Name the real files.
- evidence must be URLs copied exactly from DATA. Each idea needs at least one that shows somebody wants it.
- Skip anything assigned, already in an open PR, or similar to a past idea. Learn from past rejections and feedback.
{"- The person you work for owns this project. Their notes count as demand; cite the repo URL as evidence for those." if own else ""}
- No typo-only or cosmetic changes. A maintainer must gain more than the review costs them.
- ask_first is true for anything beyond a small fix, or whenever the project expects an issue first.
- Write problem and approach in one short plain sentence each, for someone reading on a phone: what happens today, and
  what will happen instead. Describe behaviour, not code. risk is a few words.
- Notes may come from a private chat: use them to understand direction, never quote them.
{lessons(c, name, use=True)}
CONTRIBUTION POLICY: {json.dumps(policy)}
PAST IDEAS: {json.dumps(past)}
DATA: {json.dumps({**data, "notes_from_owner_and_discord": notes})}""", IDEAS, path)
    known = urls_in(data)
    ideas = [i for i in out["ideas"][:MAX_IDEAS] if keep(i, known)]
    rule = {"disclose": f"requires AI disclosure: {policy['disclosure_format']}", "allowed": "allows AI help",
            "unstated": "no AI rule found"}[policy["stance"]]
    links = "\nCheck these rules yourself, I can't read them: " + ", ".join(policy["external_policy_links"]) \
        if policy["external_policy_links"] else ""
    say(f"{name}\n\nWhere it's heading: {out['direction']}\n\nAI policy: {rule}{links}\n\n{len(ideas)} idea(s) follow.")
    for i in ideas:
        body = json.dumps(i, sort_keys=True)
        cur = c.execute("INSERT INTO ideas(repo,body,hash,status) VALUES(?,?,?,'pending')", (name, body, digest(body)))
        c.commit()
        show(c, c.execute("SELECT * FROM ideas WHERE id=?", (cur.lastrowid,)).fetchone())


def revise(c, row):
    old = json.loads(row["body"])
    path = core.DATA / "repos" / row["repo"].replace("/", "__")
    new = claude(c, "revise", row["repo"], PLAN, "medium", f"""
Revise this contribution idea to follow the owner's feedback. Check the code in the working directory first.
Keep the evidence URLs. Keep the text short and plain.
IDEA: {row['body']}
OWNER FEEDBACK: {row['feedback']}""", IDEA, path)
    if not keep(new, set(old["evidence"])):
        new["evidence"] = old["evidence"]
    body = json.dumps(new, sort_keys=True)
    c.execute("UPDATE ideas SET body=?, hash=?, status='pending' WHERE id=?", (body, digest(body), row["id"]))
    c.commit()
    show(c, c.execute("SELECT * FROM ideas WHERE id=?", (row["id"],)).fetchone())
