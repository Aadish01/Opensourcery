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

The pinned Telegram message shows progress without notifying you. If it says "Alive" more than 10 minutes ago, your Mac
is asleep or something broke. When your Claude limit runs low, work keeps its place and continues after the reset.

Small fixes skip the "ask first" step unless the project wants an issue first.

## Commands in Telegram

| Command | What it does |
|---|---|
| `/add owner/repo` | Start watching a repo |
| `/remove owner/repo` | Stop working on a repo. An open PR is still looked after |
| `/run owner/repo` | Look for new ideas in one repo, or just `/run` for all |
| `/note owner/repo text` | Save a Discord message or hint |
| `/discord owner/repo channel_id` | Read a channel in your own Discord server |
| `/status`, `/log`, `/score` | What is going on, the last 15 steps, how well it is doing |
| `/code N` | The full text and code of a change, only when you ask |
| `/limits 60 80` | % of your Claude plan: nothing new above the first, pause above the second |
| `/retry N`, `/drop N` | For a task that stopped |
| `/stop`, `/resume` | Pause everything |

## On this Mac

```
/usr/bin/python3 pilot.py test        # self-test, no AI, takes seconds
/usr/bin/python3 selftest.py box      # real Docker without AI, about a minute
/usr/bin/python3 pilot.py install     # keep it running
/usr/bin/python3 pilot.py uninstall   # stop running
```

Needs Docker Desktop running, `gh` signed in, and `claude` signed in.
Tokens live in the macOS Keychain: `oss-pilot-telegram`, and optionally `oss-pilot-discord`.
Limits, models and your Telegram ID are at the top of `core.py`. Logs and state are in `data/`, with a copy of the
database for each of the last 7 days in `data/backups/`.

## Files

- `core.py`: storage, Telegram, GitHub, and the locked-down AI runner
- `ideas.py`: project rules, research, ideas
- `tasks.py`: coding, tests, review, PRs, replies, lessons
- `pilot.py`: the listener, the worker, commands and buttons
- `selftest.py`: full rehearsal against a fake GitHub
- `guard.py`: runs every minute, only puts code live that passed the self-test, keeps the listener running and alerts you if it breaks
