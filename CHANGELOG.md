# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

Planned, not in 0.2.0: PyPI trusted-publishing release workflow, macOS remote verification,
tested DSH Execution Host / Claude remote flows, and answers to the open questions in
[docs/design.md](docs/design.md).

## [0.2.0] - 2027-01-01

Local-first remote execution. v0.1 moved the workspace itself to a remote worktree; after using
it, the owner clarified that the common loop is to keep editing the local worktree and run only
the heavy command remotely. `exec` adds that loop, reusing the same machines, aliases, managed
hub, guards and cleanup, and leaves the nine v0.1 verbs unchanged.

### Added

- `remotree exec [-m ID ...] [--all] [--local] [--timeout N] [--env KEY=VALUE ...] [--fallback-local] -- ARGV...`: snapshot the current
  local working tree (tracked changes and deletions, staged changes, untracked non-ignored files;
  uncommitted changes included; ignored and untracked secret-like paths excluded; files already
  in `HEAD` included), push it to the managed remote hub, update a warm runner, execute argv
  there and stream output. No commit is required;
  the local index, branch and `HEAD` are untouched. `--` and a non-empty argv are required; `-m`
  is repeatable (duplicates deduped), `--all` targets every configured machine in `.env` order,
  `--local` runs in the local repo top level (no `.env`, SSH or snapshot), `--timeout N` bounds
  each target (and the local command under `--local`), `--env KEY=VALUE` passes explicit
  command-only variables, and `--fallback-local` opts into a warned local run for a single
  target when it is unreachable or the snapshot push fails before the command starts; invalid
  or conflicting combinations (`-m`+`--all`, `--local`+either, missing `--`, empty argv,
  `--json`, malformed `--env`, `--fallback-local` with `--all`/more than one `-m`/`--local`)
  exit `2`.
- Snapshot: a temporary private `GIT_INDEX_FILE` in a fresh `remotree-index-<pid>-*` directory
  under the system temp directory (`$TMPDIR` where set), removed in
  `finally`; a root commit (no parent) so any machine can fetch it; message
  `remotree snapshot: branch <name> at <YYYY-MM-DDTHH:MM:SSZ>` (or
  `remotree snapshot: detached HEAD at <time>`), no local paths; local
  `user.name`/`user.email` required; an unborn `HEAD` is supported and a detached `HEAD` uses
  runner key `detached-<sha7>`; a unique tool-owned ref
  `refs/remotree/snapshots/<full-sha>` (no force, no user branch). Default untracked secret-like
  exclusions are a case-sensitive path-segment match: `.env`, `.env.*`, `.envrc`, `.netrc`,
  `.npmrc`, `*.pem`, `*.key`, `id_rsa*`, `*.p12`, `*.pfx`, and any segment `.ssh` or `.aws`.
  Matching untracked paths are filtered before hashing, stderr warns how many were skipped, and
  files already tracked in `HEAD` are included.
- Warm runners: a standalone clone per machine and runner key at
  `~/.remotree/runners/<repo>/<runner_key>` (branch name with `/` nesting, or `detached-<sha7>`),
  lazily cloned from the hub, `origin` verified, marked `.remotree-runner` (kept through
  `clean -fd` via `.git/info/exclude`), updated with `reset --hard FETCH_HEAD` and `clean -fd`
  (no `-x`), so ignored caches such as `target/` and `node_modules/` persist between runs.
  Foreign, unmanaged or symlinked runner paths are refused.
- Per-runner locks: `~/.remotree/locks/<repo>/<runner_key>.lock` created atomically with `mkdir`,
  covering runner update and command run and trap-released on `EXIT`/`INT`/`TERM`/`HUP`. A held
  lock fails that target as "runner busy" without force; a remote timeout may leave the remote
  process and its lock until that process exits.
- Command output rewriting: streamed stdout and stderr are processed line by line; every
  occurrence of the canonical remote runner absolute path is replaced with the realpath of the
  local worktree top level (single and fan-out; the `[<id>] ` prefix is added after rewriting),
  so `file:line` references point at local files. Own selection/snapshot/warning/summary lines
  are untouched, remote stderr shares the rewriter, other remote paths (including `/tmp`) are
  unchanged, `--local`/fallback output is not rewritten, and a final unterminated line keeps its
  bytes without an added newline.
- `--env KEY=VALUE` (repeatable): validated name, later duplicate wins, command-only (not SSH/git
  setup), values never echoed and not written into the snapshot or runner; also applied to
  `--local` (which otherwise inherits the local environment) and a fallback run. Environment
  variables are not forwarded by default.
- `--fallback-local`: single remote target only (not `--all`, more than one `-m`, or `--local`).
  On an unreachable target, no reachable selection, or a snapshot-push failure before the command
  starts, prints `remotree: warning: fallback-local: <reason>; running the command locally in
  the worktree instead` and runs argv locally once with `--env`/`--timeout`, exiting with its
  exact code. It never fires for an active machine removed from `.env`, an unknown machine, a
  snapshot failure, a busy runner, a remote setup error, a nonzero remote exit or a timeout;
  fan-out never falls back.
- Output and fan-out: a single target streams the command's stdout/stderr unprefixed (selection
  and snapshot lines go to stderr) and propagates the command's exact exit code; a remote nonzero
  command also reports `remotree: error: [exec] command on machine '<id>' exited with code N` on
  stderr.
  `--all` or more than one unique `-m` runs targets in parallel, prefixes per-target output and
  errors (stdout and stderr merged) with `[<id>] ` on stdout, then prints `summary:`
  with `  <id>: exit <N>`, `  <id>: timeout (<Ns>)` or `  <id>: error (<reason>)`; fan-out exits
  `0` only if every target exits `0` and `1` otherwise. Timeout, setup, snapshot and runner
  failures are always `1`; an unreachable target/no reachable selection and a snapshot-push
  failure before the command starts are `1` too unless `--fallback-local` runs locally instead.
  `--timeout N` is a
  per-target budget from target start (hub ensure + snapshot push + runner update + command);
  a fallback local run gets a fresh full timeout. `--local` passes the exact exit code through
  (a signal is `128+sig`, a timeout `1`). There is no automatic fallback to local; usage is
  `2`; Ctrl-C exits `130`.
- `status` reports runners: human output shows `runners: none` or each path marked `(locked)`,
  and `status --json` adds `remote.runners` (runner objects with `path`, `key` and `locked`); existing
  fields are unchanged.
- `cleanup` covers this repo's disposable `exec` runners: plain `cleanup` removes every verified
  runner regardless of ignored caches (preview `remove runner <path> (disposable cache; ignored
  build caches are lost)`, apply `removed runner: <path> (disposable cache; ignored build caches
  were lost)`), prunes empty runner/lock parents, and refuses (exit `1`, nothing removed) on
  held/orphan locks, unowned/symlinked runner paths or unsafe lock trees; `cleanup [branch]`
  removes that branch's workspace and runner; lock directories are never force-deleted (only
  those cleanup acquires itself); `--remove-repo` requires all worktrees and runners gone, no
  foreign entries under `runners/<repo>` and no held/orphan locks (plain cleanup leaves
  non-runner entries under `runners/<repo>` alone), then removes the hub with its snapshot refs.
  Worktree dirty/ignored gates are unchanged.
- Unit tests (fake SSH backend, real local git) for snapshot contents and exclusions, local
  index/branch invariance, runner reset and ignored-cache persistence, unmanaged hub and foreign
  runner refusal, busy and orphan locks, fan-out prefix/summary/exit codes and unreachable
  targets, single-target exact-code passthrough, `--local` (exact code, signal mapping, no
  `.env` needed), `--timeout`, `--env` validation/passing/redaction, `--fallback-local`
  (unreachable, no reachable selection, push failure, no fallback for busy/timeout/nonzero/
  fan-out), output path rewriting (stdout/stderr, bytes and final unterminated line, fan-out),
  flag mutual exclusion, active-machine-removed selection,
  `status` runner reporting, and cleanup of
  runners, locks and `--remove-repo`. 47 tests in total (27 existing + 20 in
  `tests/test_exec.py`); the fake SSH backend scrubs the remote environment to mimic `sshd`.
- Docs: README "two ways to work", `exec` quickstart, commands, safety and limits; design note
  on the snapshot/runner architecture and tradeoffs; alternatives refreshed for `hermes-setu`
  and `srawlin/offload`; skill and contributing checklist updated; first and second real-machine
  `exec` smokes recorded in [docs/smoke.md](docs/smoke.md).

### Changed

- Version 0.2.0 (`remotree --version`, `pyproject.toml`).
- README, `docs/design.md` and `.agents/skills/remotree/SKILL.md` now present local-first `exec`
  as the default loop and remote workspaces as the second mode for agents working entirely on
  the box.
- Ten verbs: `run` remains the remote-workspace command verb; `exec` is the local-worktree
  snapshot verb.
- [docs/alternatives.md](docs/alternatives.md) states plainly that snapshot-and-run-remotely is
  not new: `srawlin/offload` does it with a warm node and agent hooks, while `remotree exec`
  does it over plain SSH with no node service, token or TLS, and fans out to several machines.
- `status` and `cleanup` now cover runners: read-only status lists runner paths and their lock
  state, and cleanup previews/removes disposable runners alongside worktrees and sessions.

### Known limitations

- `exec`'s first real-machine smoke in [docs/smoke.md](docs/smoke.md) covered:
  snapshot and exclusions, ignored-cache persistence, `--local`, one-machine `--all` formatting
  and cleanup, using small `sh -c` probes (no real project build/test). Multi-machine parallel
  fan-out, busy-lock refusal, `--timeout`, a nonzero remote command, a real build/test,
  submodules/LFS and auto-selection under load were unit-tested or not exercised. A second short
  real-machine smoke covered single-target output path rewriting, `--env` with simple values
  (remote and `--local`) and `--fallback-local` on an invented unreachable machine; path
  rewriting in fan-out, `--env` special values, fallback on a push failure/no-reachable
  selection and a nonzero local fallback remain unit-tested only.
- The snapshot is the whole local working tree minus ignored files and the default untracked
  secret-like set; that list is a default, not a scanner, there is no option to change it in
  0.2, and files already tracked in `HEAD` are included even if they match. Environment
  variables are not forwarded by default (only explicit `--env KEY=VALUE`, whose values are
  readable by the command), an untracked/ignored `.env` is not synced, and a runner's own
  ignored files (caches, dependencies, `.env`) persist and can go stale; `cleanup` removes them
  with the runner. Output rewriting covers only the canonical runner path (other remote paths,
  including `/tmp` and toolchains, stay remote), is line-buffered, and does not rewrite
  remotree's own lines. `--fallback-local` never fires for busy runners, timeouts, nonzero
  commands, setup errors or fan-out; a failed push can leave a newly initialized hub behind.
- `exec` installs no toolchains or dependencies. Remote-only commands run in the remote OS
  (Linux on the validated box), not macOS; use `--local` for Xcode, simulators, GUI or local
  fixtures. It runs argv under a non-login bash (use `bash -lc '...'` or absolute paths for a
  login-only PATH). Submodule content, Git LFS objects and files generated on the remote are not
  synced.
- Plain `cleanup` keeps the hub, so old snapshot refs accumulate until `--remove-repo`; there is
  no snapshot garbage collection or size guard, the remote low-disk check is a warning only, and
  the first run on a machine+branch clones the hub and sends the full snapshot.
- A remote timeout or Ctrl-C may leave the remote command running and its runner lock held; a
  later `exec` on that runner may report it busy until the process exits.
- No per-run isolation; the runner lock is per machine, so the same branch may run on two
  machines at once while concurrent runs on one machine share its filesystem and CPUs. There is
  no automatic fallback to local after a failed remote target (only explicit, warned
  `--fallback-local` for one target).
- PyPI metadata exists, but no PyPI release was published with 0.1.0 or 0.2.0.

## [0.1.0] - 2027-01-01

First public release. Extracted from a larger internal tool: the small core that the real
remote-machine smoke actually used, plus refs-only `bring`.

### Added

- `remotree.py`, a single-file, stdlib-only Python 3.9+ CLI with no runtime dependencies on
  either side.
- Nine commands: `setup`, `status`, `open`, `enter`, `run`, `send`, `bring`, `close`,
  `cleanup`.
- Machine list in the repo's untracked `.env` (`REMOTREE_MACHINES=id=user@host,...`), with
  explicit `-m`, active-workspace, default and first-reachable selection.
- `setup`: preview by default; `--apply` writes `~/.config/remotree/ssh_config` with one
  `Host <id>` block per machine and a one-time-backed-up, top-level `Include` in
  `~/.ssh/config`; removes stale aliases; stops on `ssh -G` conflicts.
- `open`: idempotent workspace selection for a branch; ensures the remote bare repo
  `~/.remotree/<repo>.git`, seeds or updates the base with direct git over SSH (no GitHub
  credentials on the remote), creates or attaches the worktree
  `~/.remotree/worktrees/<repo>/<branch>`, writes the active state.
- `enter`: tmux session in the workspace running a shell or `REMOTREE_AGENT`/`--agent`;
  attaches on a TTY; on a non-TTY or with `--print` ensures the session and prints the attach
  command instead of hanging.
- `run`: explicit argv in the workspace over SSH, combined streamed output, propagated exit
  code, optional `--timeout`.
- `send`: push a local ref to remote `refs/remotes/origin/<branch>`, then fast-forward the
  remote worktree; refuses dirty or in-progress worktrees; never force-pushes.
- `bring`: fetch remote `refs/heads/<branch>` into local
  `refs/remotes/remotree/<machine>/<branch>`; never merges, resets, checks out or deletes a local
  branch.
- `close`: clear the active workspace, optionally `--stop` the exact tmux session; offline-safe
  and idempotent.
- `cleanup`: preview by default; requires an explicit or active machine; removes only
  tool-owned paths and sessions for this repo; refuses dirty or in-progress worktrees unless
  `--discard-dirty --apply`, and always blocks on locked worktrees; `--remove-repo --apply`
  retires the exact bare repo (leaving the empty root directory).
- `status` (read-only, human and `--json`) showing machines, active workspace and remote
  readiness.
- Agent-agnostic integration: `REMOTREE_AGENT`, a portable skill at
  `.agents/skills/remotree/SKILL.md`, a `.claude/skills/remotree` symlink, and an `AGENTS.md`
  snippet in the README. No agent-specific flags.
- Stdlib `unittest` suite with a fake SSH/tmux backend and real local git; CI matrix on
  Ubuntu and macOS with Python 3.9 and 3.12.
- Docs: [README](README.md), [design](docs/design.md), [alternatives](docs/alternatives.md),
  [contributing](CONTRIBUTING.md), [security](SECURITY.md).

### Hardening

- Remote root/home paths are canonicalized; `run` enforces the same root, symlink, worktree and
  ownership guards as `enter`; a broken worktree fails closed instead of being misreported as
  divergence.
- `open` refuses a workspace on the base branch, pushes both base refs atomically (with an
  ordered fallback that reports partial state), and marks its bare repo `remotree.managed=true`;
  unmanaged bare repos are never adopted or removed.
- `cleanup` counts ignored entries (`.env`, build caches) as unbacked work and blocks unless
  `--discard-dirty --apply`; it prunes empty nested branch directories.
- Transport prefers the generated `Host <id>` alias when it resolves to the expected host/user,
  so `Port`, `ProxyJump` and `ProxyCommand` in a matching user block apply; generic `Host *`
  defaults no longer cause setup conflicts. `setup` accepts `Keyword=value` syntax.
- `bring` uses `--no-tags`; `--from refs/heads/foo/bar` records base `foo/bar`; remote hook
  rejections are reported as rejections rather than non-fast-forwards; SSH timeouts are no
  longer reported as a missing `ssh`; Ctrl-C during `run` kills the local ssh group (exit 130).

### Known limitations

- Not a git mirror: no merge, rebase, stash, backup refs, submodule sync or automatic cleanup.
- No GitHub mode, toolchain installation, remote daemon, container, file sync or TUI.
- A real-machine smoke recorded `setup`, `open`, `run`, non-TTY `enter --print`, `send`, `bring`,
  `close --stop` and `cleanup` on an Ubuntu box with `@` in the home path; see
  [docs/smoke.md](docs/smoke.md). Still unverified: an interactive TTY `enter`, a real
  `enter --agent <cmd>` session, auto-selection on a loaded host (the probe timed out under load
  and `-m <id>` was used), homes with spaces, macOS remotes, and DSH/Claude discovery. GitHub
  push and agent forwarding are not part of v0.1.
- `--json` is available on `status` only; `--apply` is required only by `setup` and `cleanup`.
- PyPI packaging metadata is present, but no PyPI release was published with this version.

[Unreleased]: https://github.com/minhlucvan/remotree/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/minhlucvan/remotree/releases/tag/v0.2.0
[0.1.0]: https://github.com/minhlucvan/remotree/releases/tag/v0.1.0
