<p align=center><img src=assets/logo-banner.jpg alt=Opensourcery width=720></p>

<p
   align="center">
  <img
    src="assets/logo.jpg"
    alt="Opensourcery-logo"
    width="160"/>
    </p>
    
  <h1 align=center>Opensourcery</h1>

<p align=center>AI tool to find, build and look after open source contributions</p>

A semi-autonomous pipeline for open-source contributions, run from your phone. It finds useful changes for a project,
writes and tests them with Claude (and optionally Codex), has a second model review them, opens the pull request under
your name and looks after it. Nothing public happens without your tap in Telegram, unless you turn on `/auto` for replies to PR comments.

**Runs on macOS only** (launchd, Keychain, Docker Desktop). Python standard library only, nothing to `pip install`.

```
idea [tap] > ask on the issue [tap] > maintainer answers [tap] > code, tests, review
  > open PR [tap] > you paste the Discord message > comments and CI > reply or fix [tap] > merged > lessons [tap]
```

A listener is always on: it answers your taps in seconds, publishes what you approved and watches GitHub. Two
workers do the slow parts (AI and tests). The Mac doesn't sleep while it is on power. Every project is installed once
and saved as a Docker image, so later changes start from it.

The pinned Telegram message shows progress without notifying you. If it says "Chalu hai" with a time more than 10
minutes old, your Mac is asleep or something broke. When an AI limit runs low, work keeps its place and continues after
the reset.

Anything bigger than a small fix is asked about on the issue first.

## What you need

- A Mac that stays awake (on power, lid open)
- `python3` at `/usr/bin/python3`, 3.9 or later: `xcode-select --install`
- [Docker Desktop](https://www.docker.com/products/docker-desktop/), running, with plenty of free disk: a big project's
  image can take 10 GB, and 20 GB is always kept free
- [GitHub CLI](https://cli.github.com), signed in (`gh auth login`), and an SSH key on your GitHub account: branches
  are pushed over SSH
- [Claude Code](https://claude.com/claude-code) on a paid plan, signed in (tested with 2.1.352)
- Optional: Codex, from the ChatGPT app or as `codex` on your PATH, signed in
- A Telegram account

## Setup

1. In Telegram, create a bot with [@BotFather](https://t.me/BotFather). Store its token in the Keychain. The command asks
   for it, so it stays out of your shell history. Never paste it in a chat.

   ```
   security add-generic-password -U -a "$USER" -s oss-pilot-telegram -w
   ```

2. Send your new bot any message. Then read your own Telegram user ID, the number after `"from":{"id":`, and store it.
   The bot obeys only this ID.

   ```
   curl -s "https://api.telegram.org/bot$(security find-generic-password -s oss-pilot-telegram -w)/getUpdates"
   security add-generic-password -U -a "$USER" -s oss-pilot-owner -w YOUR_ID
   ```

3. Clone the repo, test it and start it.

   ```
   git clone https://github.com/Aadish01/Opensourcery.git
   cd Opensourcery
   /usr/bin/python3 pilot.py test
   /usr/bin/python3 pilot.py install
   ```

4. Send your bot the GitHub link of a project.

## Replies without a tap

With `/auto on`, a fix and its reply to a PR comment go out by themselves when all of this holds: the tests pass, the
commenter belongs to the project, only files already in the PR changed, no test was weakened, the writing model has nothing
for you to check, and a second model agrees. At most 3 times per PR. Anything else, and every merge conflict, still waits
for your tap. You get a message saying what went out.

## Before you use it

- The pull requests carry your name, so they are your responsibility. Read the card before you tap.
- It reads each project's AI rules and skips projects that ban AI contributions. It never adds co-author lines.
- It runs other people's code, inside Docker containers without your passwords or folders.
- It uses your own AI subscriptions and their limits.
- It is young. Several paths, such as the reminder after 14 days, have only run against fakes.

## In Telegram

| Command | What it does |
|---|---|
| `/kaam` | What is going on, with buttons for each piece of work |
| `/ideas` | Waiting ideas, or look for new ones |
| `/repos` | Your repos: new ideas, or remove one |
| `/roko`, `/chalu` | Stop everything, start again |
| `/auto` | Switch: answer PR comments without a tap (off by default) |

To add a repo, send its GitHub link. Everything else is a button. The bot writes Hinglish on your phone and English on
GitHub. It makes a sound only when you are needed, and none from 23:00 to 08:00 unless something is urgent.

Each contribution has one card that updates itself. A card that needs you has "Samjhao", which explains the change in
3 lines. A PR nobody answers gets you a reminder to send after 14 days, and stops counting as open after 30. A conflict
with the main branch is solved by merging and tested again, never by a force-push. Commits a maintainer adds to your branch
are kept: the next change is built on top of them. Remarks from review bots on a line of code are looked at too, and those
answers always wait for your tap.

If a project wants the PR description from a person, "Description likho" takes your words exactly as you send them. When a
maintainer asks something on an issue, "Jawab likho" turns what you say, in any language, into a comment you see before it is
posted.

## When something is in the way

- Up to 3 PRs can be open per repo, so waiting for a maintainer doesn't hold up the next idea.
- Two workers run side by side: one builds and tests a change in Docker, the other looks for ideas and writes questions.
- A maintainer's comment goes before a change that is being built. That change steps aside at its next step and continues after.
- No internet, or Docker closed: it starts Docker, and tries again after 2, 4, 8... minutes. After two hours it asks you.
- A question on an issue that nobody answers for 7 days comes back to you: start without an answer, or drop it.
- A step that hasn't moved for 2 hours is stopped and continued from its saved place.

At 60% of your AI limit no new work starts, but open PRs are still answered. At 80% everything waits for the reset.

Older commands still work: `/code N`, `/score`, `/log`, `/limits 60 80`, `/note owner/repo text`,
`/discord owner/repo channel_id`.

## Commands on the Mac

```
/usr/bin/python3 pilot.py test        # self-test, no AI, takes seconds
/usr/bin/python3 selftest.py box      # real Docker without AI, about a minute
/usr/bin/python3 pilot.py install     # keep it running
/usr/bin/python3 pilot.py uninstall   # stop running
/usr/bin/python3 trials.py            # six small projects with a trap each, real AI (uses your limits)
```

## Who does what

| Role | Work | Order of models |
|---|---|---|
| Think | Ideas, a project's AI rules, weekly review, what the Engineer couldn't do | Claude Opus, GPT-6.3 Astra |
| Engineer | Code, tests, texts for people | Claude Sonnet, GPT-6.2 Sol, Opus, Astra |
| Review | Judging the finished change, another model than the writer | Opus, Astra |
| Small | Sorting comments | Claude Haiku, GPT-6 Luna |

The first model whose company is under its limit gets the work. Before a company is used, and after every update of its
tool, it has to show that it cannot read or write outside its folder. A task stops after two failed rounds with the
Engineer and two with the Think model, or at 45 minutes or $4.
Secrets live in the macOS Keychain: `oss-pilot-telegram`, `oss-pilot-owner` and optionally `oss-pilot-discord`. Limits
are at the top of `core.py`, the models in `models.py`. Logs and state are in `data/`, which git ignores, with a copy of
the database for each of the last 7 days in `data/backups/`.

## Files

- `core.py`: storage, Telegram, GitHub, git and each company's limit
- `models.py`: the pool of models, how Claude Code and Codex are run, and the safety test
- `mcpbox.py`: the one tool a writing model gets, to run commands in the task's container
- `ideas.py`: project rules, research, ideas
- `tasks.py`: coding, tests, review, PRs, replies, lessons
- `pilot.py`: the listener, the worker, commands and buttons
- `selftest.py`: full rehearsal against a fake GitHub
- `guard.py`: runs every minute, only puts code live that passed the self-test, keeps the listener running and alerts you if it breaks

[PLAN.md](PLAN.md) explains why it is built this way.

## License

[MIT](LICENSE)

## Contributing

Contributions are welcome. Please read the [contribution guidelines](CONTRIBUTING.md) before opening an issue or a pull request.
