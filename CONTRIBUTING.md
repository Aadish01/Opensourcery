# Contributing to Opensourcery

Thanks for your interest in contributing to Opensourcery. Opensourcery finds, builds and looks after open-source contributions with AI, and nothing public happens without the owner's tap in Telegram. It runs on macOS only, is written in Python using the standard library only, and works with Docker Desktop, the GitHub CLI, Claude Code and a Telegram bot.

Contributions of all sizes are welcome, from fixing a typo to improving the guard checks. This guide explains how to propose a change so it can be reviewed and merged smoothly.

## Ways to contribute

- Report a bug or an unexpected behaviour.
- Suggest a feature or an improvement to the workflow.
- Improve the documentation, including `README.md` and this guide.
- Fix a bug, add a test, or tidy up existing code.
- Review an open pull request and share constructive feedback.

## Before you start

- Check the existing [issues](https://github.com/Aadish01/Opensourcery/issues) and open pull requests first, so work is not duplicated.
- For a small fix, such as a typo or a clear bug, feel free to open a pull request directly.
- For a bigger change — a new feature, a change to the approval flow, or anything that alters how Opensourcery behaves in public — open an issue first and discuss the approach before writing code. This saves everyone time if the idea needs reshaping.

## Development setup

You will need a Mac with Docker Desktop, the GitHub CLI (`gh`), Claude Code and a Telegram bot, as described in the [README](README.md). The Python code uses the standard library only, so there is nothing to install with `pip`.

Clone the repository:

```bash
git clone https://github.com/Aadish01/Opensourcery.git
cd Opensourcery
```

Run the test suite to check your setup before making changes:

```bash
python3 pilot.py test
```

If you want to run Opensourcery itself, follow the install steps in the README:

```bash
python3 pilot.py install
```

## Making changes

1. Fork the repository and create a branch from `main` with a short, descriptive name, for example `fix/guard-timeout` or `docs/setup-notes`.
2. Keep each change small and focused: one fix or one feature per pull request.
3. Use the Python standard library only. Do not add `pip` dependencies or vendor third-party packages.
4. Match the style of the surrounding code: plain, readable Python, clear names, and comments only where the reason for the code is not obvious.
5. Add or update tests in `selftest.py` for any behaviour you change, and make sure the full suite passes:

   ```bash
   python3 pilot.py test
   ```

6. Update the documentation (`README.md` or this guide) when your change affects setup, commands or behaviour.

## Safety rules

Opensourcery acts in public on the owner's behalf, so safety comes first. Please treat these rules as non-negotiable:

- Nothing public happens without the owner's tap in Telegram. Do not add code paths that post, push, comment or open anything publicly without that approval.
- Never commit tokens or secrets. That includes the Telegram bot token, GitHub tokens, API keys, personal IDs, chat IDs and any local configuration files. If a secret is ever committed by mistake, say so in the issue or pull request straight away so it can be rotated.
- Do not weaken the guard checks, the approval flow, or the second-model review. Changes that touch these areas need an issue discussion first and extra care in review, even if the change looks small.
- Keep personal data out of issues, pull requests, tests and fixtures. Use made-up examples instead.

## Pull request checklist

Before opening your pull request, please check that:

- [ ] The change is small, focused and based on the latest `main`.
- [ ] `python3 pilot.py test` passes.
- [ ] New or changed behaviour is covered by tests in `selftest.py`.
- [ ] No new `pip` dependencies have been added; the code uses the Python standard library only.
- [ ] No tokens, secrets or personal IDs are included anywhere in the change.
- [ ] The guard checks, approval flow and second-model review have not been weakened.
- [ ] Documentation is updated if setup, commands or behaviour changed.
- [ ] The pull request description explains what changed, why, and how it was tested, and links any related issue.

## Reporting bugs

Open an [issue](https://github.com/Aadish01/Opensourcery/issues) and include:

- What you expected to happen and what actually happened.
- Steps to reproduce the problem, if you can.
- Your macOS and Python versions, and whether Docker Desktop, `gh` and Claude Code were running.
- Any relevant log output, with tokens, secrets and personal IDs removed.

Please do not include your Telegram bot token, GitHub tokens or other secrets in a bug report.

## Feature requests

Open an [issue](https://github.com/Aadish01/Opensourcery/issues) describing the problem you want to solve, the behaviour you would like, and how it fits with Opensourcery's approval-first approach. Bigger ideas are best discussed in an issue before any code is written.

## Code of conduct

Be respectful and constructive. Assume good faith, give feedback on the work rather than the person, and keep discussions welcoming for newcomers. Harassment, abuse or discrimination of any kind will not be tolerated, and maintainers may edit, hide or remove contributions that break these expectations.

## Licence

By contributing, you agree that your contributions will be licensed under the same licence as the project. See the [LICENSE](LICENSE) file for details.
