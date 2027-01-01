# remotree

**Local-first remote builds and git worktrees on any SSH box — no daemon, no containers, no
runtime.**

`remotree` runs heavy builds, tests and agents on remote machines you can already SSH into, so
the work happens where the disk and CPU are while your laptop stays the place you edit, review and
approve. It has two modes and is one Python file; nothing is installed on the remote beyond
`sshd`, `git` and `bash`.

**`exec` (default, local-first):** keep editing your local worktree — uncommitted changes
included — and run the heavy command on a warm remote runner. **Remote workspaces**
(`open`/`enter`/`send`/`bring`/`close`): give a branch a persistent worktree on the box for an
agent that works entirely there.

**Laptop needs only `python3`, `git` and `ssh`. Remote needs only `sshd`, `git` and `bash`;
`tmux` is optional and only for `enter`.**

[Design](docs/design.md) · [Alternatives](docs/alternatives.md) · [Changelog](CHANGELOG.md) ·
[Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Smoke record](docs/smoke.md)

## Two ways to work

| You want to… | Use | What happens |
| --- | --- | --- |
| Edit locally as usual and run heavy commands remotely | **`remotree exec`** (default, local-first) | A snapshot of your local working tree — uncommitted changes included, ignored files and untracked secret-like files excluded — goes to a warm runner on one or several machines. argv runs there; output (runner paths rewritten to local paths), exit code and optional `--env` values come back. No commit, no change to your local index/branch/`HEAD`; edit while it runs. `--fallback-local` opts into a warned local run for a single unreachable/failed-push target. |
| Let an agent work entirely on the remote, or keep a persistent remote worktree for a branch | **`open` / `enter` / `run` / `send` / `bring` / `close`** (remote workspaces) | Seed a remote worktree for a branch, start a shell or agent in tmux there, run commands in that worktree or move commits with `send`/`bring`, then `close`. |

Both modes share `.env` machines, generated `ssh <id>` aliases, the managed hub, root guards and
`cleanup`. `run` executes in the persistent remote worktree; `exec` snapshots the local one.

## Where it came from

The laptop was at 97% disk (6–7 GiB free): a 232 MB `.git`, 45 worktrees (about 11 GB), 148 dirty
entries in the main tree. The machine with room was a shared Ubuntu 24.04 box — 74 GiB free, six
cores, 31 GiB RAM, other users' tmux sessions, no passwordless `sudo`, a home directory containing
`@`. The aim was not "remote development" in general: move the write/build/test loop to a
disk-rich box, keep the laptop for review, and let agents keep working from one machine.

For a Rust side project we first built a larger internal tool (~7,600 lines, 110 tests, GitHub
push gates, identity checks, toolchain installs), ran it on that box and looked at what the smoke
used.

**Exercised on the real machine** (predecessor CLI): SSH aliases; a remote bare repo seeded over
SSH from the laptop (no GitHub key there) and a worktree from it; push + fast-forward; `run` (Node
and pnpm; it exposed a PATH bug); non-TTY tmux entry printing the attach command, with `--stop`
killing only that session; cleanup of a clean worktree keeping the bare repo; read-only checks.

**Then `remotree` itself was smoke-tested** on the same Ubuntu box: `setup --apply`, `open feat
--from main`, `run`, `enter --print` (created the tmux session and printed the attach command),
`send`, a remote commit followed by `bring`, `close --stop`, and `cleanup -m <id> --apply
--remove-repo`. The remote home contained `@`; no GitHub key, Python or daemon was on the box.
Two host facts worth knowing: the box was busy with another build (load about 25), so the
15-second auto-select probe timed out and `-m <id>` was used; and its global git hook rejected a
new commit until the repository's allowed-email config was set. The full record is
[docs/smoke.md](docs/smoke.md).

**Then the owner clarified the more common workflow:** keep editing the **local** worktree as
usual — including uncommitted changes — snapshot just the working tree to the remote, and run
the heavy command there. One local agent should be able to use several remote machines, edit
locally while a remote test runs, and sometimes run only the remote command while everything else
stays local. v0.2 adds `exec` for that (it reuses the same machines, aliases, hub, guards and
cleanup); the v0.1 remote-workspace mode stays for agents that work entirely on the box.

**Then `exec` itself was smoke-tested** on the same busy Ubuntu box: a dirty local tree was
snapshotted and ran in `~/.remotree/runners/<repo>/main`; uncommitted, untracked and deleted
changes arrived, ignored and untracked secret-like files did not; a second snapshot removed a
deleted file while the runner's ignored cache survived; `--local` and `--all` (one configured
machine) worked; and `cleanup --remove-repo` removed the runner and hub without touching another
project's tmux session. No real build or test ran (the remote had no project toolchain set up)
and only one machine was configured. The full record is [docs/smoke.md](docs/smoke.md).

**A second short smoke** covered the later additions: output path rewriting printed the local
worktree path and content and no remote runner path; `--env` reached the remote command while an
unset variable stayed unset, and `--env` also applied under `--local`; and `--fallback-local` on
an invented unreachable machine warned, ran locally with exit 0, and took about 5 seconds rather
than hanging. Remaining gaps are listed below and in [docs/smoke.md](docs/smoke.md).

**Not verified on a real machine — unit-tested with fakes only:** an interactive TTY `enter` and a
real `enter --agent <cmd>` session; auto-selection on a loaded or slow host; a remote home path
with spaces; macOS remotes; DSH Execution Host and remote skill discovery; GitHub push and
forwarding, neither in v0.2; for `exec`, multi-machine parallel fan-out (more than one configured
machine), busy-lock refusal, `--timeout`, a nonzero remote command in a real run, a real project
build/test, submodules/LFS and remote-generated files (not supported), path rewriting in
fan-out, `--env` with special values, fallback on a snapshot-push failure and a nonzero local
fallback. A full `cargo xtask verify` of the predecessor never completed: the first run failed on a stale native binding, the
second was stopped to spare the box. "Tested on a real machine" means the recorded list in
[docs/smoke.md](docs/smoke.md), not every verb or mode.

So this is the **extracted 20%**: machines plus aliases, a bare repo plus worktrees, direct
git-over-SSH seed/`send`/`bring`, `run`, the active-workspace lifecycle, `cleanup`, read-only
`status` — plus, in v0.2, local-first `exec` with a snapshot and a warm runner, built from the
same pieces. [docs/design.md](docs/design.md) records the cut; the other 80% was one project's
policy.

## What it does

- **Local-first `exec` (the default loop).** Edit your local worktree as usual. `remotree exec
  -- <argv>` takes a snapshot of the working tree — tracked modifications and deletions, staged
  changes, untracked non-ignored files, uncommitted changes included; ignored files and untracked
  secret-like paths excluded — pushes it over SSH to the managed hub, updates a warm runner for
  the current branch, runs the command there and streams output and the exit code.
  No commit is needed and your local index, branch and `HEAD` are untouched. You can keep editing
  while the remote command runs. `-m <id>` picks machines (repeatable), `--all` fans out to every
  machine, `--timeout N` bounds each target, `--local` runs the same argv locally instead.
  Command output streams with the remote runner path rewritten to your local worktree path, so
  `file:line` references open local files. `--env KEY=VALUE` (repeatable) passes explicit
  variables to the command only; local environment variables are not forwarded automatically.
  `--fallback-local` (single remote target) runs argv locally once, with a warning, if the
  machine is unreachable or the snapshot push fails before the command starts; fan-out never
  falls back.
- **Remote workspaces (the second mode).** When an agent should work *entirely* on the remote
  or keep a persistent branch worktree there, `open` selects a branch, `enter` starts a shell or
  agent in tmux, `run` executes argv in that worktree, `send`/`bring` move commits, and `close`
  leaves. `run` is not `exec`: `run` executes in the active remote worktree, while `exec`
  snapshots your local tree and runs on a disposable runner.
- **One control machine; the venv idea without shell activation.** Your laptop holds the repo,
  `.env` and active state; `open` selects a workspace and writes repo-scoped state that every shell
  and agent session uses without flags, and `close` leaves it. Nothing in your shell or `PATH`
  changes; in remote-workspace mode the remote owns the working copy and the build, while `exec`
  keeps the local worktree authoritative and uses the remote only to run the command.
- **A machine** is a short ID plus `user@host` in the repo's untracked `.env`; addresses live only
  there. `setup` generates `Host <id>` aliases so `ssh <id>` works for you and for agent tooling
  that discovers concrete SSH aliases.
- **A workspace is a branch:** `~/.remotree/worktrees/<repo>/<branch>`. No task namespace; one
  writer per branch; remote branches are ordinary git branch names. An `exec` runner is keyed by
  the current local branch (or `detached-<sha7>`) and is not a workspace: `exec` never changes the
  active workspace, base refs or existing worktrees.
- **Git is the only road.** Direct git over SSH both ways; the remote needs no GitHub account or
  key, and your laptop's `origin`/PR workflow is untouched. No remote runtime: no Python, daemon,
  container, rsync, sshfs or service on the box. `exec` adds no service either: the runner is a
  plain clone run by `bash` over SSH.

Remote layout (root `~/.remotree`, overridable with `REMOTREE_ROOT`):

```text
~/.remotree/<repo>.git/                     # managed bare hub: worktree branches + snapshot refs
~/.remotree/worktrees/<repo>/<branch>/      # remote-workspace worktree (open/run/enter)
~/.remotree/runners/<repo>/<runner_key>/    # warm exec runner (standalone clone, disposable)
~/.remotree/locks/<repo>/<runner_key>.lock/ # per-runner lock directory held while exec runs
```

`<runner_key>` is the current local branch name (a branch containing `/` nests directories) or
`detached-<sha7>` when `HEAD` is detached. Snapshot commits are pushed to the hub under
`refs/remotree/snapshots/<full-sha>`; they are never user branches and never fetched into your
local clone.

Local state: `.env` (untracked), `.git/remotree/active.json`, `~/.config/remotree/ssh_config` and
a top-level `Include` in `~/.ssh/config` added by `setup --apply`. `exec` uses a temporary private
git index in a fresh `remotree-index-<pid>-*` directory under the system temp directory (`$TMPDIR`
where set), removed when the snapshot is made, and leaves the local repository otherwise alone.

## Install

Python 3.9+, `git` and `ssh` on the laptop; nothing else, no third-party packages.

**Single file (recommended)** — put it on your `PATH`:

```sh
curl -fsSL https://raw.githubusercontent.com/minhlucvan/remotree/main/remotree.py \
  -o ~/.local/bin/remotree
chmod +x ~/.local/bin/remotree
```

**Clone and run:** `git clone https://github.com/minhlucvan/remotree && cd remotree && ./remotree.py --help`.

**PyPI:** planned; nothing was published for 0.1.0 or 0.2.0. `pyproject.toml` is ready for a
future `uv tool install remotree` / `pipx install remotree`.

## Quickstart: local-first remote execution (`exec`)

Put your machine list in `.env` at the repo root. It is gitignored; only `REMOTREE_*` keys are
read, so other app keys can share it and are never printed, used or synced. Values are invented.

```dotenv
# .env — never commit
REMOTREE_MACHINES=dev-1=owner@dev-1.example.invalid,dev-2=owner@dev-2.example.invalid
REMOTREE_DEFAULT=dev-1
```

Optional keys: `REMOTREE_AGENT` (command `enter` runs; unset = login shell), `REMOTREE_ROOT`,
`REMOTREE_REPO_NAME`, `REMOTREE_MIN_FREE_GB` — see [.env.example](.env.example). Then, from your
local worktree:

```sh
remotree setup --apply                     # once: generate ssh <id> aliases
remotree status                            # read-only: machines, disk, ssh
remotree exec -m dev-1 -- cargo test       # snapshot local tree; run on dev-1; stream output
remotree exec --all -- pnpm test           # one snapshot, every configured machine
remotree exec --timeout 900 -- pnpm build  # bound each target
remotree exec --local -- cargo test        # run the same argv locally instead
remotree exec --env CI=1 -- pnpm test      # pass a variable to the command only
remotree exec --fallback-local -m dev-1 -- cargo test   # if dev-1 is unreachable/push fails: run locally once
```

The `--` before argv is required; without it, or with an empty argv, `exec` is a usage error
(exit `2`). For `remotree exec`, `--local` needs no `.env`, SSH or snapshot: it runs the argv in
the local repository's top level and propagates its exact exit code. (`remotree setup` is still
needed once for the remote verbs and for aliases.) Local environment variables are not forwarded
to a remote command; pass what it needs with repeatable `--env KEY=VALUE` (validated name; values
are never echoed; also applied to `--local` and a fallback run). `--fallback-local` is explicit
and only for a single remote target: if the machine is unreachable or the snapshot push fails
before the command starts, `exec` warns and runs argv locally once with the command's exact exit
code; it does not trigger for a busy runner, a remote setup error, a timeout, a nonzero remote
exit or fan-out.

Edit files as usual; there is no commit step. The snapshot is built through a private index, so
your local index, branch and `HEAD` are untouched — `git status` and a staged diff stay exactly
as you left them. Keep editing while a remote command runs; that command sees the snapshot it
was given and the next `exec` picks up newer edits. Command output streams with the remote
runner path rewritten to your local worktree path (line-buffered), so `src/main.rs:7: error`
points at the local file.

The first `exec` on a (machine, branch) clones the hub into a warm runner and installs nothing.
Dependencies and toolchains belong to the remote; install them once **in the runner**. Ignored
paths such as `target/`, `node_modules/` and caches persist between runs, while the runner's
tracked and untracked non-ignored files are reset to each snapshot:

```sh
remotree exec -m dev-1 -- bash -lc 'pnpm install'   # once per machine+branch; keeps node_modules
remotree exec -m dev-1 -- bash -lc 'pnpm test'      # later runs reuse the warm runner
```

A runner-local environment file is not synced (the snapshot excludes ignored files and untracked
secret-like files). Provision what the remote command needs on the runner itself, or pass it in
the argv; your untracked, ignored `.env` is never printed, forwarded or synced. Remote-only checks run in
the remote's OS and toolchain (Linux on the validated box), not macOS; use `--local` for checks
that need Xcode, simulators, a GUI or local fixtures. Submodule content, Git LFS objects and files
generated on the remote are not synced. Details in [Limits and not built](#limits-and-not-built).

## Quickstart: a branch on a remote box (remote workspaces)

Use the same `.env` from above. Use this mode when an agent should work *entirely* on the remote,
or when a branch should keep a persistent worktree there.

```sh
remotree setup --apply                 # once: generate ssh <id> aliases (preview without --apply)
remotree open feat-x --from main       # seed remote base, create worktree, select it
remotree enter --agent claude          # or: remotree enter --shell
remotree run -- pnpm test              # active workspace: no machine or branch flags
remotree send                          # local commits -> remote worktree
remotree bring                         # remote commits -> refs/remotes/remotree/dev-1/feat-x
remotree close --stop                  # leave; worktree and branch stay
remotree cleanup -m dev-1 --apply --remove-repo   # retire the box's copy of this repo (runners too)
```

After `open`, `run`, `send`, `bring`, `enter` and `close` need no flags; `-m <id>` or `[branch]`
overrides. `open` is idempotent: an existing worktree is reused, never reset.

### The hourly-VPS flow

An ephemeral VPS with only `sshd`, `git` and `bash` is the case this was built for: no GitHub key
on the box, no Python, no daemon, no agent install needed by remotree itself (your agent may need
its own). Add its address to `.env`, run `remotree setup --apply`, then:

```sh
remotree open feat-x --from main
remotree enter --agent claude     # work and commit in the remote worktree
remotree run -- pnpm test         # or non-interactively, from your laptop's agent
remotree bring                    # bring remote commits back for review
remotree cleanup -m dev-1 --apply --remove-repo   # preview first by omitting --apply
```

One SSH connection seeds the repo, with no GitHub key on the VPS; `cleanup` removes only this
repo's state there. The remote is not a backup until you `bring` commits back — then destroy it.

## How sync works

All transfers are **direct git over SSH**; the remote hub (`~/.remotree/<repo>.git`) has no
`origin`. Remote workspaces move committed refs only — uncommitted work stays where it was made
(a dirty local tree is warned about). `exec` never commits to your branch: it sends a root
snapshot of the local working tree, with ignored files and untracked secret-like files left
behind.

### `exec`: snapshot, hub, warm runner

- **Snapshot.** From the current local worktree (main or linked), `exec` stages the working tree
  into a temporary private index (`GIT_INDEX_FILE` in a unique `remotree-index-<pid>-*` directory
  under the system temp directory, `$TMPDIR` where set, removed in `finally`). Tracked modifications and
  deletions, staged changes and untracked non-ignored files are included; `.gitignore`d files are
  excluded. The result is a **root commit** (no parent; message
  `remotree snapshot: branch <name> at <YYYY-MM-DDTHH:MM:SSZ>`, or
  `remotree snapshot: detached HEAD at <time>`; no local paths), so any
  machine can fetch it without shared history. The local index, branch and `HEAD` are not touched
  and no branch is created. Local `user.name`/`user.email` are required; an unborn `HEAD` is
  supported (empty base plus working files), and a detached `HEAD` uses runner key
  `detached-<sha7>`. Untracked secret-like paths are filtered before hashing: `.env`, `.env.*`,
  `.envrc`, `.netrc`, `.npmrc`, `*.pem`, `*.key`, `id_rsa*`, `*.p12`, `*.pfx`, and any path
  segment `.ssh` or `.aws` (case-sensitive path-segment match). Files already tracked in `HEAD`
  are included even if they match. When paths are skipped, stderr says how many
  (`remotree: warning: excluded N untracked secret-like path(s) from the snapshot; tracked files
  are included`). There is no option to change the list in 0.2 and no size guard.
- **Push.** The snapshot is pushed over SSH to the managed hub as
  `refs/remotree/snapshots/<full-sha>` — unique per snapshot, no force, no user branch. A missing hub
  is initialized as a managed bare repo; an unmanaged, non-bare or symlinked path is refused.
  Objects already in the hub are reused; old snapshot refs accumulate until the hub is removed.
- **Warm runner.** For each selected machine the runner is
  `~/.remotree/runners/<repo>/<runner_key>` (a branch containing `/` nests directories). First
  use clones the hub (`--no-checkout`), fetches the snapshot ref, checks it out detached and
  marks the directory `.remotree-runner` (kept through `clean -fd` via `.git/info/exclude`);
  later runs fetch the snapshot ref, then `git reset --hard FETCH_HEAD` and `git clean -fd` (no
  `-x`). Tracked and untracked non-ignored files therefore match the snapshot, while ignored
  files — `target/`, `node_modules/`, caches, a runner `.env` — persist. The runner's `origin` is
  verified to be the hub; a pre-existing directory that is not a verified runner, or a symlink,
  is refused. The remote command runs under a non-login bash with the remote's own environment.
  Local environment variables are **not** forwarded; repeatable `--env KEY=VALUE` adds explicit
  variables to the command only (validated name; duplicate keys last wins; values never echoed
  and not written into the snapshot or runner; also applied to `--local`, which otherwise
  inherits the local environment). The name must match `[A-Za-z_][A-Za-z0-9_]*`; the value is
  everything after the first `=` (empty, spaces, `=`, quotes, `$` and newlines allowed); values
  are visible to the command and its children. In fan-out the same `--env` pairs apply to every
  target.
- **Lock.** Runner update and command run happen in one remote script under a lock directory
  created atomically with `mkdir` at `~/.remotree/locks/<repo>/<runner_key>.lock`, released on
  `EXIT`/`INT`/`TERM`/`HUP`. If it is held, that target fails with a "runner busy" next step;
  nothing is killed or forced. The lock is per machine, so the same branch may run on two
  machines at once. A remote timeout kills the local ssh group and reports it, but the remote
  process and its lock may remain until that process exits.
- **Output, paths and exit.** A single target (default selection or exactly one unique `-m`)
  streams the command's stdout and stderr unprefixed (selection and snapshot lines go to stderr)
  and propagates the command's **exact** exit code. On a nonzero code it also writes
  `remotree: error: [exec] command on machine '<id>' exited with code N` and a next step to
  stderr. Command output is processed line by line: every occurrence of the canonical remote
  runner absolute path is replaced with the realpath of your local worktree top level (stdout
  and stderr, single and fan-out; the `[<id>] ` prefix is added after rewriting), so `file:line`
  references point at local files. `remotree`'s own lines (`machine:`, `snapshot:`, warnings,
  local errors, summaries) are untouched; remote stderr passes through the same rewriter and
  only changes if it contains the canonical runner path; other remote paths are not rewritten;
  a final line without a newline keeps its bytes; `--local` and a fallback local run are not
  rewritten. `--all` or more than one unique `-m`
  runs targets in parallel, prefixes per-target output and errors (stdout and stderr merged)
  with `[<id>] ` on stdout, then prints `summary:` with `  <id>: exit <N>`,
  `  <id>: timeout (<Ns>)` or `  <id>: error (<reason>)`; the overall exit is `0` only if every
  target exits `0`, else `1` (`--all` uses this fan-out format even when only one machine is
  configured). Timeout, setup, snapshot and runner failures are always `1`; an unreachable
  target/no reachable selection and a snapshot-push failure before the command starts are `1`
  too unless `--fallback-local` runs locally instead. `--timeout N` is a per-target budget from
  target start, including hub ensure, snapshot push and runner update, so a very small timeout
  can expire before the command starts; with `--local` it bounds only the local process.
  `--local` propagates the command's exact
  code (a signal is `128+sig`; timeout `1`). `-m` may be repeated (duplicates are deduped) and
  `--all` uses `.env` order. `-m` and `--all` are mutually exclusive; `--local` cannot be
  combined with either; `--json` is not accepted; argv is never shell-interpolated. There is no
  automatic fallback; see `--fallback-local` below. Ctrl-C exits `130`.
- **`--fallback-local`.** Explicit opt-in for a single remote target (not `--all`, more than one
  `-m`, or `--local`). If the target is unreachable, selection finds no reachable machine, or
  the snapshot push fails before the command starts, `exec` warns
  `remotree: warning: fallback-local: <reason>; running the command locally in the worktree
  instead` and runs argv once in the local worktree (with `--env` and `--timeout`), exiting with
  the local command's exact code. The local run gets a fresh full timeout and runs once, with no
  retry. It does **not** fall back when the active machine was removed from `.env`, for an
  unknown machine, a config/root-guard error, an unmanaged/non-bare/symlinked hub, a snapshot or
  local-identity failure, a busy runner, a remote setup error, a remote nonzero exit or a
  timeout; fan-out never falls back. A fallback creates no runner (a failed push may leave a
  newly initialized hub behind). For an explicitly chosen unreachable target, `machine:` and
  `snapshot:` lines were printed before the warning; a selection failure prints neither and
  creates no snapshot.
- **Cleanup.** Runners are disposable tool-owned caches. `cleanup` (no `[branch]`) removes every
  verified runner for this repo regardless of ignored caches; preview shows `remove runner
  <path> (disposable cache; ignored build caches are lost)`, apply prints `removed runner:
  <path> (disposable cache; ignored build caches were lost)`, then prunes empty runner/lock
  parent directories. It refuses (exit `1`, nothing removed) when a lock is held or orphaned, a
  symlink or unsafe path appears in a runner or lock tree, or a runner fails the marker, hub
  `origin` or readable-git checks. Entries under `runners/<repo>` that are not runners are left
  alone with a note during plain cleanup (a symlink among them blocks), and block
  `--remove-repo`; `cleanup [branch]` removes that branch's workspace and runner if present and
  ignores foreign entries for other branches (a symlink at the matching runner blocks).
  Unrelated branches' locks do not block it. Lock directories are never force-deleted: cleanup
  removes only lock directories it acquires itself during `--apply`. `--remove-repo` requires no
  `[branch]`, all worktrees and runners gone, no foreign entries under `runners/<repo>` and no
  held/orphan locks; it removes the hub (and its snapshot refs). Plain `cleanup` keeps the hub,
  so old snapshot refs and `.git` objects remain until `--remove-repo`.

### Remote workspaces: `open`, `send`, `bring`

- **`open`** seeds or updates `<base>` from `--from` (first use: current local branch; later:
  local `<base>` unless overridden), pushing `refs/heads/<base>` and `refs/remotes/origin/<base>`
  in one non-force push, then creates the worktree from `origin/<base>` with `--no-track` or
  attaches an existing branch. Base updates are fast-forward only and pushed with `--atomic` (an
  ordered fallback reports partial state on old git); a base checked out in a worktree is refused;
  a workspace cannot be the base branch (`open main` is refused unless `--base` names another
  base); existing worktrees are never moved or rebased. The bare repo is marked
  `remotree.managed=true`; an unmanaged bare repo at the path is never adopted or removed.
- **`send`** pushes your local ref to remote `refs/remotes/origin/<branch>`, then `git merge
  --ff-only` in the remote worktree. Dirty or in-progress trees are refused; non-FF stops with a
  hint to `bring`, reconcile yourself and send again. It never writes `refs/heads/<branch>`.
  Git failures fail closed (a broken worktree is named before any divergence message), and a
  remote hook rejection is reported as a remote rejection, not as a non-fast-forward.
- **`bring`** fetches remote `refs/heads/<branch>` into local
  `refs/remotes/remotree/<machine>/<branch>` (`--no-tags`) and reports old and new SHA; it never
  merges, resets, checks out or deletes a local branch. Review with `git show`/`git log`, then
  integrate yourself.
- **Base drift is yours:** merge or rebase in the remote worktree and `send`/`bring` as usual; no
  `base` command in v0.2.
- **Never automatic:** merge, rebase, stash, commit on your branch, cleaning your local tree,
  branch deletion, force push/fetch, `--force-with-lease`, `--delete`, git's `--tags`/`--all`/
  `--mirror`/`--prune`, `+`/`:` refspecs, rsync or file sync. The tool stops on divergence; you
  reconcile. The only `reset --hard`/`clean -fd` run inside the tool-owned `exec` runner, against
  the pushed snapshot, and never delete ignored files.

Your GitHub workflow stays your own: push from the laptop and open PRs there. On a full disk, use
`bring` + `git show` instead of a local checkout.

## Commands

Ten verbs. Exit codes: `0` success/no-op, `1` blocker/failure, `2` usage. `run` passes the remote
command's exit code through (a timeout is `1`). `exec` with a single target (default selection or
one unique `-m`) and `exec --local` propagate the command's exact exit code (a signal is
`128+sig`; timeout, setup, snapshot or runner failure is `1`; an unreachable target or
snapshot-push failure is `1` too unless `--fallback-local` replaces it); `exec` fan-out (`--all` or more than
one unique `-m`) exits `0` only if every target exits `0` and `1` otherwise, while the summary
still shows each exact `exit N`. A single remote nonzero command also prints
`remotree: error: [exec] command on machine '<id>' exited with code N` on stderr. When
`--fallback-local` fires, the local command's exact code is the result. Ctrl-C exits `130`.
Errors name the failed gate and the next step.

| Command | Flags | What it does | Mutates |
| --- | --- | --- | --- |
| `setup` | `[--apply]` | Validate `.env`, show machines and alias state; with `--apply` write managed SSH aliases and the `Include` (one-time backup, conflict check; matching explicit user `Host <id>` blocks are kept). Local only, no remote call. | `~/.ssh/config`, `~/.config/remotree/ssh_config` |
| `status` | `[-m ID] [--json]` | Local machines and active workspace; remote readiness: ssh, disk, git, tmux, agent binary, bare repo, worktrees, runners (path, key and locked flag; JSON `remote.runners`), sessions. Read-only. | nothing |
| `open` | `[branch] [-m ID] [--from REF] [--base NAME]` | Make a workspace current: ensure the bare repo (seed/update base), create or attach the worktree, write active state. Branch defaults to the current local branch; cannot be the base branch; idempotent; fast-forward only. | remote bare repo/worktree, local state |
| `enter` | `[branch] [-m ID] [--shell \| --agent CMD] [--print]` | Start or attach a tmux session in the workspace running a shell or `REMOTREE_AGENT`/`--agent`. TTY attaches; non-TTY or `--print` ensures the session and prints the exact `ssh -t <id> ...` attach command instead of hanging (if the alias is not ready it tells you to run `setup --apply`; no raw address is printed). | tmux session |
| `run` | `[branch] [-m ID] [--timeout N] -- ARGV...` | Run explicit argv in the workspace, stream combined output, propagate the exit code. No shell interpolation; no tmux needed. Enforces the same root/symlink/worktree/ownership guards as `enter`; Ctrl-C exits 130 and kills the local ssh group (the remote command may continue). | whatever the command does |
| `send` | `[--ref REF] [-m ID]` | Push a local ref to remote `refs/remotes/origin/<branch>`, then fast-forward the remote worktree. Refuses dirty/in-progress and fails closed on git errors; non-FF stops; never writes `refs/heads/<branch>`. | remote refs + worktree |
| `bring` | `[branch] [-m ID]` | Fetch remote `refs/heads/<branch>` to local `refs/remotes/remotree/<machine>/<branch>` (`--no-tags`). | local refs only |
| `close` | `[--stop]` | Clear the active workspace; `--stop` kills only the active workspace's tmux session. Offline-safe and idempotent; leaves worktree, branch and repo. | local state (+ tmux) |
| `cleanup` | `[branch] [-m ID] [--remove-repo] [--discard-dirty] [--apply]` | Remove tool-owned worktrees, tmux sessions, local active state and disposable `exec` runners for this repo on that machine (or one workspace and its runner with `[branch]`); preview by default. Dirty, ignored-file, broken or in-progress worktrees block unless `--discard-dirty --apply`; runners are caches and are not dirtiness-gated, but held/orphan locks, unowned/symlinked runner paths and unsafe lock trees refuse (exit `1`, nothing removed); unmanaged repos are refused. Needs an explicit or active machine; never auto-selects. | remote tool-owned paths/tmux/runners, local state |
| `exec` | `[-m ID ...] [--all] [--local] [--timeout N] [--env KEY=VALUE ...] [--fallback-local] -- ARGV...` | Local-first remote execution: snapshot the local working tree (tracked changes and deletions, staged changes, untracked non-ignored files; uncommitted included; ignored and untracked secret-like paths excluded; files already in `HEAD` included), push it to the managed hub, update the warm per-branch runner and run argv there, streaming output (the remote runner path is rewritten to your local worktree path, line-buffered). `-m` picks machines (repeatable, deduplicated), `--all` fans out to every configured machine in `.env` order, `--local` runs argv in the local repo top level with no `.env`/SSH/snapshot, `--timeout` bounds each target (and the local command with `--local`), `--env` passes explicit command-only variables, and `--fallback-local` (single target) runs locally once with a warning if the machine is unreachable or the snapshot push fails before the command starts. `--` and non-empty argv are required. Never commits to your branch or touches the local index, `HEAD`, active state, base refs or worktrees. | remote hub snapshot refs/runner/locks; local temp index only |

- `-m`/`--machine ID` works on machine-contacting commands; with no active workspace, a workspace
  command without `[branch]` says to `open` first. `cleanup` never auto-probes. For `exec`, `-m`
  is repeatable (duplicates are deduped), `--all` targets every configured machine in `.env`
  order, and `exec` does not require an active workspace. `exec` also requires `--` and a
  non-empty argv: a missing `--`, empty argv, `-m` with `--all`, `--local` with `-m`/`--all`, or
  `--json` are usage errors (exit `2`); so are an `--env` without `=` or with an invalid variable
  name (the value is never echoed) and `--fallback-local` with `--all`, more than one `-m`, or
  `--local`. `--timeout` takes a positive number of seconds (a float is accepted); with `--local`
  it bounds the local command as well.
- **`run` vs `exec`.** `run` executes argv in the active **remote workspace** worktree (the
  counterpart of `enter`; committed history plus whatever you sent or committed there). `exec`
  snapshots your **local** working tree, uncommitted changes included, and executes argv on a
  disposable warm runner for the current branch; it never reads the remote worktree. Use `run`
  when the agent works on the remote; use `exec` when the agent edits locally and only wants the
  command to run remotely.
- **`exec` target rules:** with no `-m`/`--all`/`--local`, normal single-machine selection
  applies (see Selection below; pass `-m` if the active machine was removed from `.env`). A
  single target (no flags, or exactly one unique `-m`) streams the command's stdout and stderr
  unprefixed, with selection and snapshot lines on stderr, and propagates the command's exact
  exit code; on a nonzero code it also prints
  `remotree: error: [exec] command on machine '<id>' exited with code N` and a next step on
  stderr. `--all` or more than one unique `-m` runs targets in parallel, prefixes per-target
  output and errors (stdout and stderr merged) with `[<id>] ` on stdout, then prints `summary:`
  and `  <id>: exit <N>`, `  <id>: timeout (<Ns>)` or `  <id>: error (<reason>)`; the overall
  exit is `0` only if every target exits `0`, else `1`. `--all` is fan-out format even when
  only one machine is configured. Timeout, setup, snapshot and runner failures are always `1`;
  an unreachable target/no reachable selection or a snapshot-push failure before the command
  starts is `1` too unless `--fallback-local` runs locally. `--local` runs argv in the local repo top level (no `.env`, SSH or
  snapshot) and propagates the exact code (signal `128+sig`; timeout `1`). There is no automatic
  fallback to local. argv is explicit and never shell-interpolated; the remote command runs
  under a non-login bash, so use `bash -lc '...'` or absolute paths when you need a login
  shell's `PATH`. `--timeout N` is a per-target budget from target start (hub ensure + snapshot
  push + runner update + command), so a very small timeout can expire before the command
  starts; a timeout kills the local ssh group and reports it, but the remote process and its
  runner lock may remain until it exits. With `--local` it bounds only the local process.
  Ctrl-C exits `130`.
- **`exec` extras:** command output is line-buffered and rewrites the canonical remote runner
  path to your local worktree realpath in stdout and stderr (single and fan-out; own
  selection/snapshot/warning/summary lines untouched, remote stderr shares the rewriter;
  `--local` and a fallback local run are not rewritten; other remote paths unchanged).
  `--env KEY=VALUE` may be repeated (a later duplicate wins), passes variables to the command
  only, never echoes the value, and applies to every fan-out target, `--local` and a
  `--fallback-local` run; nothing is forwarded by default and values are not written into the
  snapshot or runner. `--fallback-local` only fires for a single target on an unreachable
  machine/no reachable selection or a snapshot-push failure before the command starts: it warns
  and runs argv locally once with the command's exact code, a fresh full timeout and the
  `--env` values; it never fires for a busy runner, setup/snapshot/root-guard/unmanaged-hub
  failure, timeout, nonzero remote exit or fan-out. See [How sync works](#how-sync-works).
- **Selection:** explicit `-m` always wins and never falls back; else the active workspace's
  machine (unreachable fails); else `REMOTREE_DEFAULT` (unreachable fails); else the first machine
  that answers. If the active machine was removed from `.env`,
  `open`/`send`/`bring`/`enter`/`run`/`exec` refuse unless `-m` is given; only `status` warns and
  falls back. ID and source are printed (`machine: <id> (source: <source>)` on stderr for
  `exec`); `status --json` carries them. `exec` uses the active workspace's machine when one is
  selected and no `-m`/`--all`/`--local` is given; it never writes active state.
- **`status --json`** keeps its existing fields and adds `remote.runners`: a list of runner
  objects with `path`, `key` and `locked` (empty when there are none). Human output shows
  `runners: none` or lists each runner path, marking `(locked)` when its lock is held.
- **Active state:** `.git/remotree/active.json` in the main repo's git common dir (`0600`),
  `{machine, branch, worktree, base, opened_at}` — no address or secret; never tracked or synced;
  per clone; shared by linked worktrees; written by `open`, cleared by `close`/`cleanup --apply`.
- `--json` only on `status`; `--apply` only on `setup` and `cleanup`; `exec` does not accept
  `--json`; no `--here` (the CLI runs on the control machine).

## Agents

Any agent, one protocol. The CLI only knows shell, SSH, git and tmux; the agent is a command.

- **`REMOTREE_AGENT`** (or `--agent <cmd>`) is what `enter` runs in the remote worktree: `claude`,
  `codex`, `dsh`, or a wrapper. `--shell` forces a login shell; with neither, `enter` gives one.
  No agent-specific flags; remote permissions and model credentials are your choice, never synced
  or forwarded.
- **Default: local-first.** Run the agent locally on the control machine; it edits the local
  worktree and sends heavy commands through `remotree exec [-m <id>|--all] -- <argv>`. Use
  `--local` for checks that should run on the laptop, `-m`/`--all` to pick machines, and keep
  editing while a remote command runs. It is a plain CLI call, so any agent can do it.
- **Second mode: remote workspace.** When the agent should work *entirely* on the remote, run
  `remotree open <branch> --from <ref>` and start the agent with `remotree enter --agent <cmd>`
  (a tmux session on the remote; attach with `ssh -t` or the printed command). A local agent that
  wants a persistent remote worktree calls `remotree run -- <argv>` against the active workspace;
  `send`/`bring` move commits. This is the v0.1 loop and stays for persistent branch worktrees.
- **One control machine.** Active state is shared by every shell and agent session: whichever
  opens a workspace, the others' `run`/`send`/`bring`/`enter` default to it; `-m`/`[branch]`
  overrides; `close` resets. `exec` reads the active workspace only for default machine selection
  and never changes it.
- **Skill, not a plugin.** Copy [.agents/skills/remotree/SKILL.md](.agents/skills/remotree/SKILL.md)
  into your project (Claude Code also sees the `.claude/skills/remotree` symlink), or add this to
  `AGENTS.md`/`CLAUDE.md`:

```markdown
## Remote builds and worktrees
Use `remotree` from the control machine (skill: `.agents/skills/remotree/SKILL.md`).
Local-first: edit locally; run heavy commands with `remotree exec [-m <id>|--all] -- <argv>`
(`--local` for local-only). To work entirely on the remote: `open <branch> --from <ref>`;
`enter --agent <cmd>`; `run -- <argv>`; `send`/`bring`; `close`.
One writer per branch. Never commit `.env`, force, or clean. Runners are disposable caches.
Ask the owner before `cleanup --discard-dirty` or `cleanup --remove-repo`.
```

- **Generated aliases are the bridge.** `setup --apply` makes `ssh <id>` work; tools that discover
  concrete local `Host` aliases (DSH Execution Host derives `ssh-<id>` handles) see the same
  machine and can open the remote worktree folder as a workspace. Honest caveat: we did **not**
  exercise DSH Execution Host or remote skill discovery; aliases are a compatibility surface, not
  a tested promise. A remote agent setup may need its own runtime; remotree needs none.
- **Non-TTY safety.** `enter` on a non-TTY never attaches or hangs: it ensures the detached tmux
  session and prints the exact attach command (exit `0`). On a TTY it attaches with `ssh -t`.

## Safety

- **Own root only; preview what matters.** Remote writes and removes stay under `REMOTREE_ROOT`
  (default `~/.remotree`) for this repo. `cleanup` kills only sessions named for this repo/machine
  and removes only its worktrees (pruning empty `worktrees/` dirs), its disposable `exec` runners
  (pruning empty runner/lock parents) and, with `--remove-repo`, its exact bare repo — all checked
  to be under the root and not symlinks; roots like `/`, `$HOME` or shallow are refused. Runner
  paths must carry the tool marker and a hub `origin`; `exec` refuses a foreign directory, a
  symlink or a marker/origin mismatch rather than reusing it, and cleanup refuses to remove a
  runner that fails those checks (marker, hub `origin`, readable git). Lock directories are never force-deleted: held or orphaned
  locks, symlinked runner/lock trees and unsafe paths block cleanup (exit `1`, nothing removed);
  plain cleanup leaves non-runner entries under `runners/<repo>` alone, and `--remove-repo`
  refuses while any remain (a symlink among them blocks). Cleanup removes only lock directories it acquires itself during
  `--apply`. `setup` (touches `~/.ssh/config`) and `cleanup` preview unless
  `--apply`; `--discard-dirty`/`--remove-repo` need `--apply`. No `sudo`, `apt`, global git config
  or writes to other projects, caches or `/tmp`.
- **Never destroy unbacked work; fast-forward or stop.** `cleanup` removes clean worktrees only.
  Dirty, ignored-file (`.env`, build caches), broken or in-progress ones block unless
  `--discard-dirty --apply` (which warns what is lost); locked worktrees always block. Branches
  stay unless `--remove-repo`, which needs no `[branch]` and runs only after worktrees and
  runners are gone (with no foreign entries under `runners/<repo>` and no held/orphan locks);
  removing a worktree never deletes its branch. `send`/`bring`/`open` never force, reset, clean or
  delete; divergence stops with a next step. `exec` never resets or cleans your local tree or
  remote worktrees — only the tool-owned runner, against the pushed snapshot, keeping ignored
  files. A runner is a disposable cache: `cleanup` removes it without a dirtiness gate, but a
  held/orphan lock, foreign runner or symlink refuses; preview and apply name the ignored build
  caches that are lost. Plain `cleanup` keeps the hub and its snapshot refs; `--remove-repo`
  removes them with the bare repo.
- **`exec` sends a filtered snapshot, not secrets.** It snapshots the local working tree through
  a temporary private index (a `remotree-index-<pid>-*` directory under the system temp directory,
  removed afterwards), so your local
  index, branch and `HEAD` are untouched. Ignored files and untracked secret-like paths are
  filtered before hashing; the default list is a case-sensitive path-segment match: `.env`,
  `.env.*`, `.envrc`, `.netrc`, `.npmrc`, `*.pem`, `*.key`, `id_rsa*`, `*.p12`, `*.pfx`, and any
  segment `.ssh` or `.aws`. Files already tracked in `HEAD` are included even if they match. The
  list is a default, not a scanner: any other untracked, non-ignored file travels; environment
  variables are not forwarded by default (`--env KEY=VALUE` passes explicit variables to the
  command only, and the command can read or print them); an untracked, ignored `.env` is never printed, forwarded or
  synced, and `.env` must never be committed (a tracked `.env` would be included because it is
  already in `HEAD`); there is no option to change the list in 0.2. When paths are skipped,
  stderr warns how many. The snapshot is a root
  commit carrying working-tree state, not your branch history, pushed without force to a unique
  tool-owned ref (`refs/remotree/snapshots/<full-sha>`). A failed or unreachable target is
  reported; there is no automatic fallback to local (`--local` is explicit; `--fallback-local`
  is a separate, warned opt-in).
- **`--fallback-local` and output rewriting are explicit and narrow.** `--fallback-local` never
  runs locally silently: it prints `remotree: warning: fallback-local: ...` and only for a single
  target whose machine is unreachable (or no selection is reachable) or whose snapshot push
  fails before the command starts. It does not fire for an active machine removed from `.env`,
  an unknown machine, a snapshot failure, a busy runner, a remote setup error, a nonzero remote
  exit, a timeout or any fan-out. Command output is rewritten only for the canonical remote
  runner path → your local worktree realpath; `remotree`'s own selection/snapshot/warning/summary
  lines are untouched, remote stderr shares the rewriter, and other remote paths are not rewritten.
- **SSH, quoting, privacy.** `setup` backs up `~/.ssh/config` once, preserves content, never
  duplicates the `Include`, removes stale aliases and stops on `ssh -G` conflicts; a matching
  explicit user `Host <id>` block (e.g. with `Port`/`ProxyJump`/`ProxyCommand`) is kept and
  excluded from the managed file, and generic `Host *` defaults do not conflict. When the alias
  resolves to the expected host/user, every transport uses `<id>` so those options apply;
  otherwise it falls back to the `.env` address. No `IdentityFile`, no `-A`; `BatchMode=yes`
  means host keys must already be known. Local commands are explicit argv (`shell=True` never
  used); remote commands are one quoted `bash -s` script; `run` and `exec` pass argv as a quoted
  array, and `exec --local` runs explicit argv directly;
  IDs, branches (including rejecting `@{-1}`), repo keys, root and paths are validated; paths are
  canonicalized so a symlinked remote home does not break worktree identity, and symlinks below
  the root are refused. `.env` is never printed, synced or committed; only `REMOTREE_*` keys are
  read, and other keys never reach argv. `status` prints no addresses (`setup` shows yours);
  credentials are never provisioned or forwarded.
- **Disk, shared box, exit codes.** `status` reports free space; `open`/`run`/`exec` warn below
  `REMOTREE_MIN_FREE_GB` (default 2 GiB, warning only; nothing is auto-deleted; `exec` checks the
  remote's free space). Sessions are prefixed `remotree-<repo>-<machine>-<branch>`; only one exact
  session is killed (no `pkill`); no daemon. Exit codes: `0` success/no-op, `1` blocker/failure,
  `2` usage — except `run` passes the remote command's code through (timeout `1`); `exec` with a
  single target and `exec --local` propagate the command's exact code (signal `128+sig`;
  timeout, setup, snapshot or runner failure `1`; an unreachable target or snapshot-push failure
  is `1` unless `--fallback-local` runs locally with its exact code); `exec` fan-out (`--all` or more than one unique
  `-m`) exits `0` only if every target exits `0` and `1` otherwise (the summary shows each
  target's exact `exit N`); a single remote nonzero code is also reported on stderr; Ctrl-C
  exits `130`. No rollback promise; re-running is safe. `exec` locks are per machine and runner:
  a busy runner refuses rather than queueing or killing, a timed-out remote command may keep
  its lock until it exits, and concurrent commands on one machine share its filesystem and CPUs.

## Requirements

- **Laptop:** Python 3.9+ (stdlib only), `git`, `ssh`; macOS/Linux tested, Windows untested.
- **Remote and machines:** `sshd` with a known host key, `git`, `bash`; `tmux` only for `enter`;
  no Python, daemon, container or `sudo`; `exec` needs only `git`, `bash` and ordinary coreutils
  (`mkdir`, `rm`, `trap`, ...) on the box. `REMOTREE_MACHINES=id=user@host,...` in `.env`;
  non-standard ports and `ProxyJump` go in your own SSH config, not `.env`. No new `.env` keys
  were added in 0.2.
- **Remote environment is yours.** `remotree` installs no toolchains or dependencies and forwards
  no environment variables by default (`--env KEY=VALUE` passes explicit ones to the command
  only; `--local` inherits the local environment). `run`, `enter` and `exec` see the remote's own; `exec` runners keep
  ignored caches and installed dependencies between runs, so install a project's dependencies
  once in the runner (see the quickstart). Remote-only checks run on the remote OS (Linux on the
  validated box), not macOS. Linux remote and `exec` real-machine coverage: [docs/smoke.md](docs/smoke.md);
  macOS remotes untested; Windows out of scope. `exec` warns when the remote is below
  `REMOTREE_MIN_FREE_GB`; it never deletes to make room.

## Limits and not built

- **Not a git mirror.** No submodule sync, auto merge/rebase, backup refs, commit rewriting,
  foreign-commit policing or prune discovery; `bring` writes one review ref you integrate
  yourself. `exec` is not a mirror either: it sends one root snapshot of the working tree, not
  your branch history; plain `cleanup` keeps the hub, so old snapshot refs stay there until
  `--remove-repo` removes the bare repo (and its snapshot refs).
- **Not a GitHub tool.** No remote `origin`, clone from GitHub, push, identity check, PR creation
  or agent forwarding; use your own git and GitHub from the laptop.
- **Not a platform or environment manager.** No TUI, dashboard, web UI, session manager,
  scheduler, fleet inventory, auto cleanup or reboot resilience; no toolchain installation,
  dependency provisioning, default environment forwarding, containers, devcontainers, file sync,
  rsync/sshfs, cloud provisioning, secrets or `.env` sync; no per-run isolation, runner pool,
  queue or snapshot garbage collection.
- **Local-first `exec` limits.** The untracked secret-like exclusion list is a default, not a
  scanner (case-sensitive path-segment match); there is no option to change it in 0.2, files
  already in `HEAD` are included even if they match, and any other untracked non-ignored file
  travels. Untracked secret-like files are skipped before hashing and stderr says how many.
  Runner ignored state (caches, installed dependencies, a runner `.env`) persists and is not
  refreshed by a snapshot — reinstall dependencies or remove the runner yourself when a lockfile
  changes. Submodules travel as gitlinks without content; Git LFS objects are not fetched; files
  generated on the remote are overwritten by the next reset unless ignored (ignored generated
  files persist). Commands need the laptop's local `user.name`/`user.email`; an unborn `HEAD` is
  supported and a detached `HEAD` uses runner key `detached-<sha7>`. The first run on a
  machine+branch clones the hub and sends the full snapshot (later runs reuse objects); there is
  no size guard and a low-disk check is a warning only. `cleanup` removes runners and their
  caches without a dirtiness gate; held/orphan locks, symlinked runner/lock trees and unowned
  runner paths refuse, and `--remove-repo` additionally refuses foreign entries under
  `runners/<repo>`. The
  lock is per machine: the same branch may run on two machines at once, while concurrent runs on
  one machine share its filesystem and CPUs. A remote command sees the snapshot it started with,
  so local edits made while it runs are picked up by the next `exec`. A remote timeout or Ctrl-C
  may leave the remote command and its runner lock running; a later `exec` on that runner may
  then report it busy until the process exits. `exec` runs argv under a non-login bash: tools on
  a login-only PATH need `bash -lc '...'` or absolute paths. `exec --local` ignores `.env` and
  SSH, runs in the local repo top level, and is the explicit local choice. `--fallback-local`
  only fires for one remote target on an unreachable machine/no reachable selection or a
  snapshot-push failure before the command starts; it warns and runs locally once, never for a
  busy runner, timeout, nonzero remote exit, remote setup error or fan-out. Command-output
  rewriting covers only the canonical runner path (not arbitrary remote paths such as `/tmp`);
  it is line-buffered, own selection/snapshot/warning/summary lines are untouched (remote stderr
  shares the rewriter), and a final partial line is preserved.
  `--env` values are not echoed by remotree but are visible to the remote command and whatever
  it runs; they are not stored in the snapshot or runner. The second real-machine smoke covered
  single-target path rewriting, `--env` with simple values (remote and `--local`) and
  `--fallback-local` on an unreachable machine; path rewriting in fan-out, `--env` special
  values, fallback on a push failure and a nonzero local fallback are unit-tested only.
- **Not agent-specific.** No agent templates, plugin, DSH profile automation or agent-specific
  flags; no `--here` — a remote agent inside its worktree uses plain git.
- **Small API; one control machine.** `--json` only on `status`; `--apply` only on `setup` and
  `cleanup`; `exec` rejects `--json`; no `machines`, `worktree`, `pull`, `fetch`, `bootstrap`,
  `activate`, `deactivate`, `agent` or `push` verbs. State is per clone; the base moves only by
  `open --from`/`--base`. `exec` requires `--` and a non-empty argv; `-m` and `--all` conflict, as
  do `--local` and either of them; `--fallback-local` rejects `--all`, more than one `-m` and
  `--local`, and malformed `--env` is a usage error whose value is never echoed.
  `run` is a non-login bash (its PATH excludes nvm/`~/.local/bin` unless already set): use
  absolute paths, or `enter --shell` (a login shell), for tools installed there. `exec` passes
  argv directly in the runner; use `bash -lc '...'` for a login shell's PATH or absolute paths.
- **Unverified surfaces.** A real `enter --agent` session, interactive TTY attach, auto-selection
  on a loaded host, remote homes with spaces, macOS remotes, DSH Execution Host and remote skill
  discovery still need a recorded smoke; [docs/smoke.md](docs/smoke.md) lists what ran. For
  `exec`, the real-machine record covers one machine and small `sh -c` probes: multi-machine
  fan-out, busy-lock refusal, `--timeout`, nonzero remote commands, a real build/test and
  auto-selection under load were unit-tested or not exercised; a second short smoke covered
  single-target path rewriting, `--env` with simple values and `--fallback-local` on an
  unreachable machine, while path rewriting in fan-out, `--env` special values and fallback on
  a push failure remain unit-tested only. An ordered (non-atomic) base push
  fallback for old git is implemented and reported but not exercised against an old remote; a
  worktree broken between `send`'s precheck and merge is not directly simulated.

## Why not X

| Tool | What it is | When to use it instead |
| --- | --- | --- |
| [hermes-setu](https://pypi.org/project/hermes-setu/) | Mirrors **committed** state of a local worktree to a remote tree with backups, submodules and merge on `pull`; no remote command execution | You want an agent working in a remote tree with rich two-way commit mirroring; `remotree exec` runs the uncommitted local tree on warm runners, and remote workspaces start from a branch (a full disk still works), sync ff-only and write one review ref on `bring`. |
| [srawlin/offload](https://github.com/srawlin/offload) | Local-first snapshot + remote exec to a warm Linux node over HTTPS with token/TLS; single node, Linux nodes only, Claude `PreToolUse` hook rewriting, automatic local fallback, remote-path rewriting and `--env` | You want transparent hook-based offload with automatic fallback and accept a long-lived node service; `remotree exec` covers the same loop over plain SSH to several machines (`-m`, `--all`), with no service, token or TLS, no hook rewriting, explicit `--env`/`--fallback-local`/runner-path rewriting, and a remote-workspace mode as well. |
| [abhi-arya1/wt](https://github.com/abhi-arya1/wt) | Bare mirror + worktrees + tmux on a remote, agent skill | You already use Bun and your box can reach your git remote (deploy key/forwarding); `remotree` has no runtime and seeds directly from the laptop. |
| [herdr](https://github.com/herdrdev/herdr), [kwt](https://github.com/kenn-io/kwt), [canopy](https://github.com/avinashjoshi/canopy) | Terminal/session runtimes and TUIs with worktrees across machines | You want a TUI/dashboard, session restore and status; `remotree` is not a terminal and runs inside them via `ssh <id>`. |
| [Emdash](https://github.com/generalaction/emdash) | Desktop workbench for parallel agents in worktrees, local or over SSH/SFTP | You want a polished GUI with diff/PR/CI; `remotree` is a small agent-first CLI/skill. |
| [session-forge](https://pypi.org/project/session-forge/), [branchbox](https://github.com/branchbox/branchbox), [offbox](https://github.com/o-avdieiev/offbox) | Multi-repo features; container stacks; cloud-VM Docker + Mutagen sync | You need multi-repo feature fan-out, environment isolation or provisioning — each solves a different problem; use them for that problem. |
| [Claude Desktop SSH](https://code.claude.com/docs/en/desktop-ssh), [DSH Execution Host](https://github.com/deepseek-ai/deepseek-harness/tree/master/packages/experimental/exec-host) | First-party remote agent execution | You use one of those agents only and the repo is already on the box; `remotree` adds branch handoff, aliases, active state and cleanup for any agent. |

Fuller comparison, links and caveats: [docs/alternatives.md](docs/alternatives.md).

## Development

```sh
python3 -B -m unittest discover -s tests -v   # no network, no real SSH
python3 -B remotree.py --help
```

Stdlib `unittest` with a fake SSH/tmux backend that runs remote scripts locally against temp home
dirs and real local bare repos. CI runs it on Ubuntu and macOS with Python 3.9 and 3.12
([.github/workflows/ci.yml](.github/workflows/ci.yml)); manual smoke checklist in
[CONTRIBUTING.md](CONTRIBUTING.md); the real-machine record in [docs/smoke.md](docs/smoke.md);
changes in [CHANGELOG.md](CHANGELOG.md). The `exec` coverage includes snapshot contents and
exclusions, local index/branch invariance, runner reset and ignored-cache persistence, busy
locks, fan-out, `--local`, `--timeout`, `--env` validation/passing, `--fallback-local`, output
path rewriting and runner cleanup; see [design](docs/design.md).

## License

[MIT](LICENSE) © 2027 minhlucvan. No CLA.
