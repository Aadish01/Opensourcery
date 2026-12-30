# Opensourcery

Finds useful contributions for open-source projects, builds them, and looks after the PRs.
Nothing public happens without a tap from you in Telegram.

```
idea [tap] > ask on the issue [tap] > maintainer answers [tap] > code, tests, review
  > open PR [tap] > you paste the Discord message > comments and CI > reply or fix [tap] > merged > lessons [tap]
```

A listener is always on: it answers your taps in seconds, publishes what you approved and watches GitHub. A separate
worker does the slow parts (AI and tests). The Mac doesn't sleep while it is on power. Every project is installed once
and saved as a Docker image, so later changes start from it.

The pinned Telegram message shows progress without notifying you. If it says "Chalu hai" with a time more than 10
minutes old, your Mac is asleep or something broke. When an AI limit runs low, work keeps its place and continues after
the reset.

Anything bigger than a small fix is asked about on the issue first.

## In Telegram

| Command | What it does |
|---|---|
| `/kaam` | What is going on, with buttons for each piece of work |
| `/ideas` | Waiting ideas, or look for new ones |
| `/repos` | Your repos: new ideas, or remove one |
| `/roko`, `/chalu` | Stop everything, start again |

To add a repo, send its GitHub link. Everything else is a button. The bot writes Hinglish on your phone and English on
GitHub. It makes a sound only when you are needed, and none from 23:00 to 08:00 unless something is urgent.

Each contribution has one card that updates itself. A card that needs you has "Samjhao", which explains the change in
3 lines. A PR nobody answers gets you a reminder to send after 14 days, and stops blocking its repo after 30. A conflict
with the main branch is solved by merging and tested again, never by a force-push.

Older commands still work: `/code N`, `/score`, `/log`, `/limits 60 80`, `/note owner/repo text`,
`/discord owner/repo channel_id`.

## On this Mac

```
/usr/bin/python3 pilot.py test        # self-test, no AI, takes seconds
/usr/bin/python3 selftest.py box      # real Docker without AI, about a minute
/usr/bin/python3 pilot.py install     # keep it running
/usr/bin/python3 pilot.py uninstall   # stop running
/usr/bin/python3 trials.py            # six small projects with a trap each, real AI (uses your limits)
```

Needs Docker Desktop running, `gh` signed in, and `claude` signed in. Codex (inside the ChatGPT app, signed in) is
used too when it is there.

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
Tokens live in the macOS Keychain: `oss-pilot-telegram`, and optionally `oss-pilot-discord`.
Limits, models and your Telegram ID are at the top of `core.py`. Logs and state are in `data/`, with a copy of the
database for each of the last 7 days in `data/backups/`.

## Files

- `core.py`: storage, Telegram, GitHub, git and each company's limit
- `models.py`: the pool of models, how Claude Code and Codex are run, and the safety test
- `mcpbox.py`: the one tool a writing model gets, to run commands in the task's container
- `ideas.py`: project rules, research, ideas
- `tasks.py`: coding, tests, review, PRs, replies, lessons
- `pilot.py`: the listener, the worker, commands and buttons
- `selftest.py`: full rehearsal against a fake GitHub
- `guard.py`: runs every minute, only puts code live that passed the self-test, keeps the listener running and alerts you if it breaks
