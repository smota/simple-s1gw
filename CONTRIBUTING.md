# Contributing

- Open an issue first for anything beyond a small fix.
- Branch from `main`, name it `work/<topic>`, open a pull request. Squash merge.
- Keep the runtime stdlib-only. Dev tools (pytest) go in the `dev` dependency group.
- Run `uv run pytest -q` before you push. Add a test for each behavior change.
- Commits use Conventional Commits, subject 72 characters or fewer.
- Never commit keys, env files or decision logs.
