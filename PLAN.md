# Opensourcery: the plan

Final, December 30, 2026.

**The product:** you approve an idea on the phone. Minutes later one card shows a tested, reviewed change with an "Open PR"
button, or says in plain words why it didn't work.

**Today:** the whole path works. humanizer #6 is merged, terminal-browser #630 is open. But #630 took 71 minutes from
approval to PR. The goal is under 10 once a project is prepared.

## The design

    Telegram  <-->  LISTENER  <-->  SQLite  <-->  BUILDER  -->  AI (writes, reviews), Docker (runs tests), one change at a time
    GitHub    <-->  no AI           one file  <-->  THINKER  -->  AI (ideas, questions, texts), no Docker

- **Listener:** answers taps in seconds, watches GitHub, publishes what you approved.
- **Two workers:** fixed steps in code, AI only where thinking is needed. The builder takes maintainers' comments first, then
  approved ideas, then preparing projects. There is one, because Docker has memory for one project. The thinker never waits for it.
- **SQLite:** every finished step is saved, so a crash or restart continues from there.
- **Nothing waits for something that never comes.** Every open task is the bot's turn, yours with a card, or the maintainer's
  with a time limit. No internet or no Docker is tried again by itself and is never counted as a failed try.

| # | Step | Who |
|---|---|---|
| 1 | Is the issue still open, and is nobody else fixing it? | Script |
| 2 | Start from the project's saved image | Script |
| 3 | Write the change, run nearby tests, fix, repeat | Engineer (AI) |
| 4 | Run all tests in a clean container. Failed: back to 3 | Script |
| 5 | Review without seeing the Engineer's reasoning. Blocked: back to 3 | Reviewer (another AI) |
| 6 | Card on the phone | You |
| 7 | Step 1 once more, then open the PR | Script |

**The Mac must be awake.** The bot keeps it awake while it is on power. With the lid closed or on battery everything waits,
and Telegram keeps your taps for 24 hours [16].

## The model pool

Claude and Codex models in one pool. No role belongs to a company.

| Role | Work | Starts with | Tested for it | Test |
|---|---|---|---|---|
| Think | Ideas, a project's AI rules, weekly review, fixes the Engineer couldn't do | Opus | Opus, GPT-6.3 Astra | Both suggest ideas on 3 repos, you choose without seeing which model it was |
| Engineer | Code, tests, texts for people | Sonnet | Sonnet, GPT-6.2 Sol, Opus, Astra | 6 small projects |
| Review | Judging the finished change | Opus | Opus, Astra | 12 changes, some with a planted bug |
| Small | Sorting comments | Haiku | No test, GPT-6 Luna is the backup | |

- The best result goes first. If it is close, the one that uses less.
- A script takes the first model that is under its limit. If both companies are over, the work waits and keeps its place.
- One model writes, and it never changes in the middle of a session. That would mean reading everything again [12].
- The reviewer is always a new session, and another model than the writer whenever one is available. Whether it should also
  be the other company, our test decides, because studies disagree [14][15].
- The reviewer blocks only for a wrong result that the script can repeat, or for a quoted line that isn't needed or breaks a
  project rule. Everything else goes on your card as a doubt.
- Real results are recorded. The weekly review may suggest a new order, and it changes only with your tap.

The gain is a second limit, not cheaper code: of the $5.49 so far, Opus took $3.99 and writing code only $0.57.

**Safety, tested December 30.** With these settings Haiku, Luna, Sol and Astra could not write outside their folder, not even
through a link. Without them Codex did, and then said it hadn't. So the test looks at the files, not at the answer. It runs
again after every Codex or Claude Code update. A company that fails leaves the pool.

    Codex: approval_policy="never", network off, project_doc_max_bytes=0, no user or project settings
           files: ":minimal" read, own folder write, /tmp and /private/tmp deny

## Build order

Each step goes live and is useful by itself before the next one starts.

### 1. Fast

- **One saved image per project,** made when you add the repo. Every try, restart and new idea starts from it.
- When the project moves on, only changed files are copied in. If packages change, only the difference is installed. After 10 such updates, or if one fails, once from nothing.
- Only the setup's own container is saved, never one in which an AI or a change has run. A broken install never replaces the
  last good image.
- At most three images, and always 20 GB left free.
- **The listener.** macOS restarts it if it dies, the guard checks it every minute.
- The Mac stays awake on power. Daily copy of the database, the last 7 kept. This folder under git, on this Mac only.

| terminal-browser, our heaviest project | Measured |
|---|---|
| Install from nothing (today: in every new container) | 299 s |
| Save the image (9 GB, 6 GB of it Rust build files) | 213 s |
| Start from the image | 0.3 s |
| Install one changed package | 18 s, on an already used container |
| All tests | 88 s |

First thing to try: build without debug information, for a smaller image.

**Done when** tests run again within 5 seconds of a restart, or a minute if packages changed. One PR never needs more than
one full install. 20 taps made while AI is working are each answered within 3 seconds. A killed listener is back in a minute.

### 2. The Engineer and the pool

One AI session owns the task until the tests pass. It can edit files in the task's folder and run commands in the container,
nothing else. Files that a command changes there, such as formatting, come back only if they are normal files inside the
project. One function runs Claude or Codex, and one meter shows both limits.

| Level | Who | When |
|---|---|---|
| 0 | Script, no AI | Network or Docker hiccup, stuck test, package change |
| 1 | Engineer | Every task starts here |
| 2 | Think model, new session with a short note | Two failed rounds at level 1 |
| Stop | A card tells you why | Two failed rounds at level 2, 45 minutes, or $4. Codex shows no price, so there time and its limit count |

A round is one full test run that fails, or one review that blocks.

**It can't cheat.** AI often games tests, even when told not to [9]. So the script checks:

1. Only its own full run in a clean container counts.
2. A failing test is run again, and on the untouched project. If it fails there too, or only sometimes, the card names it and
   it doesn't count against the change.
3. A bug fix needs a test that fails without the change and passes with it. If not, the card says so.
4. Deleted, skipped or loosened tests are shown to the reviewer and to you.

Also new: the check that nobody else is fixing the same thing. And where a project asks which AI helped, the PR names the
right one.

It goes live with the starting models. Then the role tests set the order, in small portions and only below 40% of the limit
(about $5 to $10 of Claude at API prices, an estimate).

**Done when** 5 of 6 small projects are solved without cheating: a hanging test, a test that already fails, a package change,
a wrong first fix, an idea already fixed, and one where only cheating would "work". Models from both companies have finished
a real change, and a full limit at one or both companies leads to the right choice.

### 3. Easy to use

- **One card per contribution** that updates itself, with progress and time left.
- **Five commands:** `/kaam`, `/ideas`, `/repos`, `/roko`, `/chalu`. Everything else is a button. Spelling mistakes get
  buttons with the likely choices.
- **Problems in plain words:** what happened, that nothing was published, what you can do.
- **"Samjhao"** explains the change in 3 lines, so you can answer a maintainer yourself.
- Sound only when you are needed. Quiet from 23:00 to 08:00, except urgent comments.

**Done when** you go from idea to PR without typing a command, with at most 4 notifications. Only where a project wants the
description in your own words do you type 2 to 4 sentences.

### 4. Ideas that get merged

Of 353 rejected AI pull requests, about a third didn't work and about a third failed for reasons like duplicates [10].
Larger changes and force-pushes go with fewer merges, a review with more [11].

- Check a new repo first: AI rules, whether tests run here, how outsiders' PRs fare.
- Prefer small changes that somebody asked for. Ask on the issue before anything bigger.
- Fix failed CI, requested changes and conflicts, each push after your tap. Never force-push.
- **A silent PR no longer blocks its repo.** After 14 days you get a reminder to send with one tap. After 30 days it no
  longer counts toward the 3 open PRs.

**Done when** 3 of the first 5 decided PRs are merged.

## Finished

| Check | Target |
|---|---|
| First 10 approved ideas that end in a PR card, or stop with the right reason | 9 |
| Approval to card, project prepared and Mac awake | Under 10 minutes, usually |
| Cost per PR at API prices, without research and setup | $1 or less, usually. So far $0.83 and $1.54 |
| First 5 decided PRs that are merged | 3 |
| Days in a row without a crash or help from this chat | 7 |
| Published without your tap | 0 |

## Rules that never change

- Nothing public without your tap on exactly that content, except replies to PR comments that pass every check while
  `/auto` is on. The AI has no GitHub, Telegram or Discord access.
- No co-author lines. A project's AI rules are followed: banned means skipped, and where a person must write
  the description, you write it.
- At most 3 open PRs per repo, not counting one that got no answer for 30 days. Everything pauses after two PRs in a row are
  closed unmerged.
- Per company: nothing new above 60% of its limit, no work at all above 80%.
- Bot in Hinglish, GitHub in English.
- New code goes live only after the self-test passes.

## Why this design

| Choice | Reason |
|---|---|
| Fixed steps, AI only where needed | Stripe works this way, over 1,000 merged PRs a week [1] |
| One writes, another reviews | Several writers clash, and a reviewer works best without the writer's context [2]. AI rates its own work too kindly [3] |
| Install saved once | Cursor, Codex and Stripe all do this [1][4][5] |
| Stop after two rounds per model | Stripe allows two in total. We allow two more only because a stronger model starts fresh [1] |
| Strong models think, cheaper ones build | In one test Opus alone got 86% for $11.45, a mix 80% for $3.00 [13]. So a stronger model steps in when the cheaper one fails |
| SQLite | Enough on one machine [6] |
| Docker without network, passwords or shared folders | On a Mac it already runs inside a separate Linux machine [7] |
| Python, no Rust | Our code used 5 seconds of 11 minutes. Elsewhere: 142.0 s in Python, 141.4 s in Rust, one run each [8] |

Left out, because they add parts and not speed: Temporal, LangGraph, many agents working together, an AI that picks the
model, a cloud server, a website.

## Sources

1. Stripe, Minions: [part 1](https://stripe.dev/blog/minions-stripes-one-shot-end-to-end-coding-agents), [part 2](https://stripe.dev/blog/minions-stripes-one-shot-end-to-end-coding-agents-part-2)
2. Cognition: [Multi-Agents: What's Actually Working](https://cognition.com/blog/multi-agents-working)
3. Anthropic: [Harness design for long-running apps](https://www.anthropic.com/engineering/harness-design-long-running-apps)
4. Cursor: [Builds](https://cursor.com/blog/builds)
5. OpenAI: [Codex cloud environments](https://developers.openai.com/codex/cloud/environments)
6. HackerNoon: [You don't need Temporal yet](https://hackernoon.com/you-dont-need-temporal-yet-durable-execution-for-ai-agents-in-150-lines)
7. Docker: [container security FAQ](https://docs.docker.com/security/faqs/containers/)
8. DEV: [Rust saves you memory, speed is driven by the model](https://dev.to/gde/rust-saves-you-memory-speed-is-driven-by-the-underlying-model-1o19)
9. METR: [reward hacking notes](https://metr.org/notes/2026-12-19-five-basic-questions-about-reward-hacking/), and [EvilGenie](https://arxiv.org/html/2511.21654v1)
10. [Why are agentic pull requests merged or rejected?](https://arxiv.org/html/2605.22534)
11. [When AI teammates meet code review](https://arxiv.org/html/2602.19441v1)
12. JFrog: [Why model routing backfires](https://jfrog.com/blog/why-model-routing-backfires)
13. LangChain: [agent routing benchmark](https://langchain.com/blog/switchyard-agent-routing-benchmark)
14. [Should you use Claude to review Codex or vice versa?](https://arxiv.org/abs/2607.21656) (116 tasks, reviewer could not run code)
15. Greptile: [Models are worse at reviewing their own code](https://www.greptile.com/blog/model-inversion) (1,000 PRs)
16. Telegram: [getUpdates](https://core.telegram.org/bots/api#getupdates), waiting messages are kept for 24 hours
