# Contributing

Thanks for wanting to make `remotree` better. It is deliberately small: one Python file, no
dependencies, and a short list of safety promises. Please keep it that way.

## Ground rules

- **One file, stdlib only.** All code lives in `remotree.py`. Use Python 3.9-compatible syntax
  and no third-party imports; keep name-bearing constants together at the top.
- **Tests first.** For a behaviour change, add a failing stdlib `unittest` test, then make it
  pass. Keep tests hermetic: no network, no real SSH, no real machine. Use invented hosts such
  as `dev-1` and `owner@dev-1.example.invalid`; never write real addresses, usernames, home
  paths, host keys or fingerprints in tests or docs. Do not commit `.env`.
- **Do not weaken a gate.** Fast-forward-or-stop, dirty and in-progress refusals, preview for
  `setup`/`cleanup`, cleanup root containment, alias conflict checks and `.env` privacy are the
  product. A change that relaxes one of them needs a design discussion (open an issue) before
  code, not a silent test edit. The reasoning is in [docs/design.md](docs/design.md).
- **Errors say what failed and the next step.** Exit codes are `0` success/no-op, `1` blocker
  or failure, `2` usage — except `run`, which passes the remote command's exit code through (a
  timeout is `1`). Build local commands as explicit argv lists; never use `shell=True` locally,
  and quote every value that reaches a remote `bash -s` script.
- **Keep the scope.** No new verbs, dependencies, daemons, containers, file sync, TUI, GitHub
  push/identity management or agent-specific flags without a real use and an owner decision.
  The cut list is in [docs/design.md](docs/design.md).
- **No CLA.** Contributions are accepted under the repository's MIT licence.

## Tests and checks

```sh
python3 -B -m unittest discover -s tests -v   # the whole suite; no network, no real SSH
python3 -B remotree.py --help                 # CLI still loads and prints usage
```

CI runs the same suite on Ubuntu and macOS with Python 3.9 and 3.12
(`.github/workflows/ci.yml`). Do not commit `__pycache__`, `.pyc` files or coverage output.

## Manual smoke for transport or lifecycle changes

The suite uses a fake SSH/tmux backend, so changes to quoting, remote scripts, `send`, `bring`,
`enter` or `cleanup` also deserve a run on a real box — ideally a throwaway one. Record what
you ran and what you did not:

1. `remotree setup --apply` on an invented `.env` entry; confirm `ssh <id>` and `ssh -G <id>`.
2. `remotree open feat-smoke --from main`; confirm the bare repo and worktree.
3. `remotree run -- <some build or test>`; confirm output and exit code.
4. `remotree enter --shell` from a TTY and from a non-TTY (it must print the attach command and
   return, not hang).
5. `remotree send`, then `remotree bring`; review the brought ref with `git log`/`git show`.
6. `remotree close --stop`, then `remotree cleanup -m <id> --apply --remove-repo` on the
   throwaway box, and confirm nothing outside `~/.remotree` was touched.

Do not claim a flow was "tested on a real machine" unless it was, and say which parts were not.
Never run a smoke against a shared machine without the owner's permission.

## Pull requests

- Keep one change per pull request, with the tests that prove it.
- Update [CHANGELOG.md](CHANGELOG.md) under `Unreleased` when behaviour changes.
- Update `README.md`, `docs/design.md` or `.agents/skills/remotree/SKILL.md` when a command,
  flag or promise changes, and keep relative links working.
- Versioning follows [Semantic Versioning](https://semver.org/); 0.x may still change flags.
- Report security problems privately as described in [SECURITY.md](SECURITY.md), not in an issue.
