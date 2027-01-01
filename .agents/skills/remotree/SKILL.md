---
name: remotree
description: Use when heavy builds, tests or an agent should run on a remote SSH machine instead of this laptop. Default local-first loop — edit the local worktree, run commands remotely with `remotree exec` (uncommitted changes included, one or several machines, warm runners, no daemon). Also covers persistent remote worktrees for an agent that works entirely on the box: `open`, `enter`, `run`, `send`, `bring`, `close`, `cleanup`. Agent-agnostic (Claude Code, DSH, Codex, human shell); requires the `remotree` CLI on the control machine.
---

# Remote builds and worktrees with remotree

`remotree` runs commands on any SSH box and keeps the laptop as the control and review machine.
It has two modes; pick by where the agent should edit:

- **Local-first `exec` (default).** Keep editing the local worktree as usual. `remotree exec`
  snapshots the working tree — uncommitted changes included — to a warm per-branch runner,
  executes argv there and streams output and exit code. No commit needed; local index, branch and
  `HEAD` are untouched. One snapshot can fan out to several machines.
- **Remote workspace (`open`/`enter`/`run`/`send`/`bring`/`close`).** Use only when the agent
  should work *entirely* on the remote or keep a persistent branch worktree there.

Remote needs only `sshd`, `git` and `bash` (`tmux` only for `enter`); laptop needs only `python3`,
`git` and `ssh`. Run `remotree --help`: the installed CLI is the authority if it disagrees with
this skill.

## Hard rules

- Run `remotree` from the control machine (the clone with `.env`), not from the remote.
- **One writer per branch** in remote-workspace mode. Do not let two sessions or agents write the
  same remote worktree at once. In `exec`, the local worktree is authoritative; concurrent
  commands on the same machine and runner fail as busy, so wait or use another machine.
- Never force-push, delete branches, `git clean -fdx`, `git reset --hard`, or force-remove a
  worktree. `remotree` refuses these; do not work around a refusal.
- `.env` is local only: never commit it, print addresses, or sync it. Use invented `.invalid`
  examples in anything that may be committed.
- **Ask the owner before `cleanup --discard-dirty` or `cleanup ... --remove-repo`.** Either can
  destroy remote commits, uncommitted work or runner caches that never came back; run `bring`
  first when in doubt. `cleanup` also removes disposable `exec` runners (not gated on caches).
- Do not delete a runner, lock directory or `.remotree-runner` marker yourself, and never remove
  a lock to make a busy runner run. `cleanup` refuses held/orphan locks, foreign runners and
  symlinks for a reason; a timed-out remote command may still hold its lock until it exits.
- No agent-specific flags: `REMOTREE_AGENT` or `--agent <cmd>` is just the command to run.
  Credentials, environment variables and permissions on the remote belong to the owner and are
  never synced or forwarded by the tool.
- Use only flags shown by `remotree --help`. There is no GitHub push, toolchain/dependency
  install or remote Python/daemon to ask for.
- On a non-TTY, `enter` does not attach: it ensures the tmux session and prints the attach
  command (always using `ssh -t <id>`; if the alias is not ready it says to run `setup --apply`).
  Report that command; never claim you are attached when you are not.
- Auto-selection probes each machine briefly. On a busy or slow host the probe can time out;
  pass `-m <id>` (from the `.env` list) instead of guessing or retrying in a loop.

## Default loop: local-first `exec`

1. `remotree status` — read-only: machines, active workspace, remote readiness and disk.
2. Edit the local worktree normally; there is no commit or staging step.
3. Run heavy commands remotely:
   `remotree exec [-m <id> ...] [--all] [--timeout N] [--env KEY=VALUE ...] [--fallback-local] -- <argv...>`.
   Output streams. A **single target** (no `-m`, or exactly one unique `-m`) propagates the
   remote command's exact exit code, so `remotree exec -m <id> -- <tests>` works as a pass/fail
   gate; a nonzero code also prints `remotree: error: [exec] command on machine '<id>' exited
   with code N` and a next step on stderr. **Fan-out** (`--all` or more than one unique `-m`)
   exits `0` only if every target exits `0`, else `1`; the summary shows each target's exact
   `exit N`. Timeout, setup, snapshot and runner failures are always `1`; an unreachable
   target/no reachable selection or a snapshot-push failure before the command starts is `1`
   unless `--fallback-local` runs locally (step 8); usage is `2`; Ctrl-C is `130`.
   `--` and a non-empty argv are required (missing `--`, empty argv, `-m` with `--all`, `--local`
   with either, or `--json` exit `2`). argv is an explicit array, not a shell string, and runs
   under a non-login bash — use `bash -lc '...'` or absolute paths for a login shell's `PATH`.
   Command output has the remote runner path rewritten to your local worktree path
   (line-buffered; `file:line` then points at the local file; own machine/snapshot/warning/
   summary lines are not rewritten, remote stderr shares the rewriter, other remote paths stay
   remote, and `--local`/fallback output is not rewritten).
4. First time on a machine and branch: install dependencies **in the runner** once, e.g.
   `remotree exec -m <id> -- bash -lc 'pnpm install'`. Ignored paths (`target/`, `node_modules/`,
   caches) persist between runs; tracked and untracked non-ignored files are reset to each
   snapshot. The runner's own env file is not synced from local. Local environment variables are
   not forwarded; pass only what the command needs with repeatable `--env KEY=VALUE` (validated
   name, later duplicate wins, values never echoed; applies to `--local` and a fallback run too).
5. Use `--local` when the check must run on the laptop (macOS/Xcode/simulators/GUI, local
   fixtures); it runs in the local repo top level, needs no `.env`/SSH/snapshot, passes the
   command's exact code through (signal `128+sig`, timeout `1`), and cannot be combined with
   `-m`/`--all`. Bump `--timeout N` for long commands; it bounds each target and the local
   command under `--local`.
6. Use `-m <id>` when the active/default machine is loaded or unreachable; `--all` fans one
   snapshot out to every configured machine in `.env` order (duplicate `-m` values are deduped).
   One target streams unprefixed; several prefix per-target output/errors with `[<id>] ` and end
   with `summary:` and per-machine `exit`/`timeout`/`error` lines (`--all` uses fan-out format
   even when only one machine is configured). There is no automatic fallback
   to local; a busy, timed-out or failed target is reported. Ctrl-C exits `130`; a timeout or
   Ctrl-C may leave the remote command running and its runner lock held, so a later `exec` on
   that runner may report it busy until the process exits.
7. You can keep editing while a remote command runs; that command sees the snapshot it started
   with, and the next `exec` sends newer edits.
8. `--fallback-local` is the only fallback and is opt-in: one remote target only (not `--all`,
   more than one `-m`, or `--local`). If the machine is unreachable, no selection is reachable,
   or the snapshot push fails before the command starts, it warns
   (`fallback-local: ... running the command locally in the worktree instead`) and runs argv
   locally once with the local command's exact exit code. It never fires for a busy runner,
   remote setup error, timeout, nonzero remote exit or fan-out. Do not rely on fallback when a
   remote-only environment/toolchain is required; use `--local` explicitly when you mean local.

What `exec` does **not** send: ignored files, untracked secret-like paths, environment variables
(unless passed explicitly with `--env KEY=VALUE`, which reaches the command only), submodule
content, Git LFS objects. The secret-like match is a case-sensitive path-segment list:
`.env`, `.env.*`, `.envrc`, `.netrc`, `.npmrc`, `*.pem`, `*.key`, `id_rsa*`, `*.p12`, `*.pfx`, and
any segment `.ssh` or `.aws`; matching untracked paths are filtered before hashing and stderr
warns how many were skipped. Files already tracked in `HEAD` are included even if they look
secret-like, there is no option to change the list in 0.2, and it is not a scanner — never rely
on it to hide a secret. The snapshot is a root commit (no branch history) and works on an unborn
or detached `HEAD` (`detached-<sha7>` runner key). A low-disk check is a warning only. Runners
are disposable caches; never edit them as a source of truth. `--env` values are visible to the
command and its children (never echoed by remotree); do not pass secrets unless the command
needs them, and do not assume they are hidden from the remote process table.

## Second mode: remote workspace (`open`/`enter`/`run`/`send`/`bring`/`close`)

Use when the agent should work on the remote itself, or the branch should keep a persistent
worktree there.

- A workspace is a branch: remote worktree `~/.remotree/worktrees/<repo>/<branch>` by default.
  `open` selects one and writes repo-scoped active state shared by every shell and agent session
  in this clone. With an active workspace, omit machine and branch for `run`, `send`, `bring`,
  `enter` and `close`.
- Explicit `-m <id>` or `[branch]` overrides; with no active workspace, workspace commands need a
  branch (the error says to `open` first). `cleanup` uses `-m` or the active machine, never auto-probes.
- If the active machine was removed from `.env`, `open`/`send`/`bring`/`enter`/`run`/`exec` refuse
  unless you pass `-m <id>`; do not assume an automatic fallback. Only `status` warns and falls back.
- `run` is not `exec`: `run` executes in the active remote worktree; `exec` snapshots your local
  tree and runs on a runner.

Daily loop:

1. `remotree open <branch> --from <ref>` — select the branch; seeds or updates the base with
   `--from` (first use: current local branch; later: local `<base>` unless overridden), then
   creates or attaches the worktree. Idempotent; never resets an existing worktree. A workspace
   cannot be the base branch: `open main` is refused unless `--base` names another base.
2. `remotree enter --agent <cmd>` or `--shell` — shell or agent in tmux; `--print` forces the
   non-hanging print form. `remotree run -- <argv...>` executes non-interactively in the worktree
   with the same guards (`run` is a non-login bash: tools on a login-only PATH need absolute
   paths or `enter`; Ctrl-C exits 130 and may leave the remote command running).
3. `remotree send [--ref <ref>]` — local commits to the remote worktree. Fast-forward only;
   refuses a dirty or in-progress remote tree; never writes the remote branch ref directly.
4. `remotree bring [branch]` — remote branch to local `refs/remotes/remotree/<machine>/<branch>`.
   Uses `--no-tags` and never merges or checks out; review with `git log`/`git show`, then
   integrate yourself.
5. `remotree close --stop` — leave the workspace; worktree and branch stay on the remote.

## Setup and teardown

- One-time, local only: `remotree setup --apply` writes `~/.config/remotree/ssh_config` plus a
  top-level `Include` in `~/.ssh/config`, so `ssh <id>` works for humans and tools that discover
  concrete `Host` aliases. Preview without `--apply`; that integration is not verified end to end here.
- `remotree status` shows runners (`runners: none` or each path, `(locked)` when held);
  `status --json` carries them as `remote.runners` with `path`, `key` and `locked`. Read it before
  cleanup or when a runner reports busy.
- Retire a temporary machine only on the owner's word, after bringing back anything worth
  keeping: `remotree cleanup -m <id> --apply --remove-repo`. Preview first without `--apply`;
  dirty, ignored-file (`.env`, caches) or broken worktrees need `--discard-dirty --apply`; locked
  worktrees, held/orphan locks, symlinked runner/lock trees and unowned runner paths block
  (exit `1`, nothing removed); `--remove-repo` additionally refuses foreign entries under
  `runners/<repo>`. Plain `cleanup` removes every
  disposable `exec` runner for this repo regardless of ignored caches and keeps the hub;
  `cleanup [branch]` removes that branch's workspace and its runner. Lock directories are never
  force-deleted (cleanup removes only ones it acquires itself). `--remove-repo` takes no branch
  and only runs after worktrees and runners are gone; it removes the hub and its snapshot refs.
  Unmanaged bare repos are never adopted or removed.
- When anything is unclear, stop and report: machine, branch, what ran, exit codes, SHAs, and
  what you did not do.
