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
  `setup`/`cleanup`, cleanup root containment, alias conflict checks, `exec` snapshot secret
  exclusions, runner ownership and locking, and `.env` privacy are the product. A change that
  relaxes one of them needs a design discussion (open an issue) before code, not a silent test
  edit. The reasoning is in [docs/design.md](docs/design.md).
- **Errors say what failed and the next step.** Exit codes are `0` success/no-op, `1` blocker
  or failure, `2` usage — except `run`, a single-target `exec`, and `exec --local`, which pass
  the command's exit code through (a `run` timeout is `1`; `exec --local` maps a signal to
  `128+sig` and a timeout to `1`; a single remote nonzero code also prints an error on stderr).
  Fan-out `exec` (`--all` or more than one unique `-m`) exits `0` only if every target exits `0`
  and `1` otherwise (the summary shows each target's `exit N`); timeout, setup, snapshot and
  runner failures are always `1`; an unreachable target/no reachable selection or a snapshot-push
  failure before the command starts is `1` unless `--fallback-local` runs locally, which replaces
  it with a warned local run and the local command's exact code (never for busy runners,
  timeouts, nonzero remote codes, setup/root-guard failures or fan-out); Ctrl-C is `130`. Build
  local commands as explicit argv lists; never use
  `shell=True` locally, and quote every value that reaches a remote `bash -s` script.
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

For `exec` changes, also exercise the snapshot and runners on a throwaway box:

1. From a local worktree with a staged change, an unstaged change, an untracked non-ignored
   file, an ignored file (e.g. `target/` or a cache) and an untracked secret-like file, run
   `remotree exec -m <id> -- <a command that reports the files it sees>`. Confirm the first
   three arrived, the last two did not, and local `git status`, the index and the branch are
   unchanged. Confirm stderr names how many secret-like paths were skipped; also check the
   snapshot message names the branch/time, not a local path, and that the snapshot is a root
   commit.
2. Run twice with an ignored cache created in the runner and a tracked/untracked non-ignored
   change made there; confirm the ignored cache survives (including the `.remotree-runner`
   marker) and the other changes reset. Confirm `remotree status` lists the runner (and
   `status --json` carries `remote.runners`), and that a second concurrent run on the same
   runner refuses as busy without removing the lock.
3. `remotree exec --all -- <argv>` with two machines: confirm prefixed output, the per-machine
   `[<id>] ` prefix, the `summary:` exit/timeout/error lines and the overall exit code (1 if
   any target failed); check `--local` (exact exit code, no `.env` needed, signal mapping if
   practical) and `--timeout` (including that a timed-out remote command may keep its lock).
   Check a single-target remote command exiting 5 makes `exec` exit 5 and print an error with
   code 5 on stderr; for the same failing command under `--all`, `exec` exits 1 while the
   summary shows `exit 5`.
4. `remotree cleanup -m <id>` previews this repo's runners (`remove runner ...`), `--apply`
   removes them (a held/orphan lock refuses, exit `1`, nothing removed), and `--remove-repo`
   works afterwards; confirm nothing outside `~/.remotree` was touched and lock directories were
   not force-deleted.
5. Output rewriting, `--env` and `--fallback-local`:
   - Run a command that prints `$PWD` and a `file:line`-shaped line on stdout and stderr:
     confirm the remote runner path appears as the local worktree path, `remotree`'s own
     `snapshot:` line is untouched, a final unterminated line gains no newline, and other
     remote paths (for example `/tmp`) are not rewritten.
   - `--env FOO=bar` reaches the command, a local-only variable does not, malformed names or
     missing `=` exit `2` without echoing the value, and `--env` also applies to `--local`.
   - With an unreachable single target, `--fallback-local` warns
     `fallback-local: ... running the command locally in the worktree instead`, runs locally
     once, exits with the local code and creates no runner; a busy runner, timeout, nonzero
     remote command or fan-out must **not** fall back.

Record the commands, what was exercised and what was not in `docs/smoke.md` through a pull
request that states the machine was a throwaway or that the owner approved it.

## Pull requests

- Keep one change per pull request, with the tests that prove it.
- Update [CHANGELOG.md](CHANGELOG.md) under `Unreleased` (or the version being cut) when
  behaviour changes.
- Update `README.md`, `docs/design.md` or `.agents/skills/remotree/SKILL.md` when a command,
  flag or promise changes, and keep relative links working.
- Versioning follows [Semantic Versioning](https://semver.org/); 0.x may still change flags.
- Report security problems privately as described in [SECURITY.md](SECURITY.md), not in an issue.
