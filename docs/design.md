# Why remotree is this small

**Status: v0.2, 1 January 2027.** This note explains what `remotree` is for, why it has ten
commands and one file, and what was deliberately left out. Usage is in the [README](../README.md),
neighbours in [alternatives](alternatives.md), changes in the [CHANGELOG](../CHANGELOG.md).

## The real story

The laptop was at 97% disk (6–7 GiB free): a 232 MB `.git`, 45 worktrees (about 11 GB) and 148
dirty entries in the main tree. The machine with room was a shared Ubuntu 24.04 box with 74 GiB
free, six cores, 31 GiB RAM, other users' tmux sessions, no passwordless `sudo`, and a home
directory containing `@`. The goal was not "remote development" in general: move the
write/build/test loop to a box with disk, keep the laptop as the review surface, and let agents
keep working from one machine.

The first design (v0.1) moved the **workspace** itself: `open` a branch as a remote worktree,
run or enter there, `send`/`bring` commits. After using it, the owner clarified the workflow that
mattered more: the agent should keep editing a **local** worktree as usual — including
uncommitted work — and only the heavy part (build, test, lint) should execute remotely. One local
agent should be able to use several remote machines, edit locally while a remote test runs, and
sometimes run a command remotely while everything else stays local. v0.2 therefore adds one verb,
`exec`: a snapshot of the local working tree, a warm runner per branch on each machine, and
streamed remote execution. The v0.1 remote-workspace mode stays for agents that work entirely on
the box.

We first built a larger internal tool — about 7,600 lines of Python, 110 tests, GitHub push gates,
identity checks, toolchain installation and a task namespace — and ran it on that real box. Then
we looked at what the smoke actually used.

**Exercised on the real machine, through the predecessor CLI:** generated SSH aliases and
`ssh -G`; a remote bare repo with the base seeded directly from the laptop over SSH (no GitHub
key on the remote); a worktree from that base; local → remote push plus fast-forward; `run` with
explicit argv (Node and pnpm; it exposed a PATH bug that was fixed); non-TTY active-state entry
that created the tmux session and printed the attach command, with `--stop` killing only that
session; cleanup of a clean worktree that kept the bare repo; read-only inspection.

**Then `remotree` 0.1.0 itself was smoke-tested on the same box:** `setup --apply`; `open feat
--from main`; `run`; `enter --print` (tmux session created, attach command printed); `send`; a
remote commit followed by `bring`; `close --stop`; `cleanup -m <id> --apply --remove-repo`. The
remote home contained `@`; the remote had no GitHub key, Python or daemon. The shared box was
busy with another build (load about 25), so the 15-second auto-select probe failed and explicit
`-m <id>` was used; its global git hook also required setting the repository's allowed-email
config before a remote commit. Full record: [smoke.md](smoke.md).

**Then v0.2 `exec` was smoke-tested** on the same busy Ubuntu box: a dirty local tree (modified
tracked file, untracked files, an untracked secret-like file, ignored cache/secrets) was
snapshotted and ran in `~/.remotree/runners/<repo>/main`; uncommitted and untracked changes
arrived, ignored and untracked secret-like files did not, local `git status` was unchanged; a
second snapshot removed a deleted file while the runner's ignored cache survived; `--local`
propagated exit 0; `--all` against the single configured machine printed `[<id>]` + `summary:`
and exited 0; and `cleanup --remove-repo` removed the runner, its empty parent directories and
the bare hub without touching another project's tmux session. No real project build or test ran
(no remote toolchain or dependencies were set up) and only one machine was configured. Full
record: [smoke.md](smoke.md).

**A second short smoke** covered the later additions on the same box: output path rewriting
printed the local worktree path and content and no remote runner path; `--env` reached the
remote command while an unset variable stayed unset, and applied under `--local` too; and
`--fallback-local` on an invented unreachable machine warned, ran locally with exit 0, and took
about 5 seconds rather than hanging. Remaining gaps: path rewriting in fan-out, `--env` special
values, fallback on a push failure, nonzero fallback exit, multi-machine fan-out, busy-lock,
`--timeout`, a real build/test and auto-selection under load.

**Not verified on a real machine — unit-tested with fakes only:** an interactive TTY `enter` and
a real `enter --agent <cmd>` session; auto-selection on a loaded or slow host; a remote home with
spaces; macOS remotes; DSH Execution Host and remote skill discovery; GitHub push, identity
checks and agent forwarding (`-A`), none of which is in v0.2. A full project verify of the
predecessor never completed: the first run failed on a stale optional native binding and the
second was stopped to avoid overloading the shared box. "Tested on a real machine" in this
repository means the recorded list in [smoke.md](smoke.md), not the whole tool. For `exec`, not
exercised on a real machine: multi-machine parallel fan-out (more than one machine), busy-lock
refusal, `--timeout`, a nonzero remote command, a real build/test, submodules/LFS and
remote-generated files, path rewriting in fan-out, `--env` with special values, fallback on a
snapshot-push failure or no-reachable selection, and a nonzero local fallback; those remain
unit-tested or unsupported.

## Needed, not overbuilt

The honest ratio: the 20% that mattered in v0.1 was machines plus aliases, a bare repo plus
worktrees, direct git-over-SSH seed/send/bring, `run`, the active-state lifecycle, `cleanup` and
read-only `status`; the other 80% was one project's GitHub, approval, toolchain and agent policy.
v0.2 adds one verb, not a second system: `exec` reuses the same hub, machines, aliases, root
guards and cleanup, and adds a private-index snapshot, a warm runner and per-runner locks. It
does not install toolchains, forward environment variables or provision dependencies.

| Capability | The internal tool | `remotree` v0.2 |
| --- | --- | --- |
| Machines | `.env` list, default, active, explicit, first reachable | Kept; six config keys, no registry or CRUD |
| SSH aliases | Managed file, `Include`, backup, `ssh -G` conflict check | Kept |
| Remote layout | Bare repo plus worktree root | `~/.remotree/<repo>.git`, `worktrees/<repo>/<branch>`; v0.2 adds `runners/<repo>/<runner_key>` and `locks/<repo>/<runner_key>.lock` |
| Sync | GitHub and direct, `fetch`/`push`/`pull`/`send`/`bring`, forwarding | Direct only: seed in `open`, `send`, refs-only `bring`; v0.2 adds root snapshot refs pushed by `exec` |
| Local-first exec | Not built — the agent worked in the remote worktree | v0.2 `exec`: snapshot the local tree (uncommitted included), warm per-branch runner, one or several machines, `--local`, `--timeout` |
| Lifecycle | `activate`/`deactivate` with a task namespace | `open`/`close` by branch; repo-scoped active state; `exec` does not change it |
| Run | Explicit argv, bounded output, timeout, detach, PATH pinning | Explicit argv, streamed output, optional timeout; `exec` runs locally or on remote runners |
| Cleanup | Repo-scoped, preview, dirty gates, `--remove-repo` | Kept, with an explicit/active machine only; v0.2 also removes disposable runners, refusing while a runner is locked |
| Bootstrap | Repo, toolchains (Rust/Node/pnpm), keys | Cut; `open` lazily ensures the bare repo; `exec` lazily clones the runner; you own toolchains and dependencies |
| GitHub | Remote `origin`, push gates, identity check, forwarding | Cut; your own git and GitHub from the laptop |
| Agents | `start`/`attach`/`list`/`logs`, templates, logs | `enter` runs a shell or `REMOTREE_AGENT`/`--agent` in tmux; a local agent calls `exec`/`run` |

## Why snapshot exec fits "edit local, test remote"

Three ways to put local edits on a remote box, and why the default loop is a snapshot:

| Approach | What travels | Cost for an agent editing locally | Use it when |
| --- | --- | --- | --- |
| Mirror-only (`hermes-setu`) | committed state; a persistent remote tree | every remote test needs a commit/push first; uncommitted work does not travel; the mirror has to be reconciled | the agent works in the remote tree and commits flow both ways; you want backup/merge/submodule semantics |
| Remote worktree (`open`/`send`/`run`, v0.1) | committed refs into a persistent per-branch worktree | commit + `send` before a remote command; uncommitted edits stay local; one worktree per branch/machine; remote dirtiness blocks `send` and cleanup | the agent works entirely on the box, or a branch needs a durable remote checkout |
| Snapshot exec (`exec`, v0.2) | the working tree as a root snapshot (uncommitted included; ignored and untracked secret-like paths excluded) | a tree snapshot and object push per run; first run clones the hub; the runner is disposable and keeps ignored caches; no merge or history | the agent edits locally and only wants the heavy command to run remotely, on one or several machines |

The snapshot is deliberately **not** a sync protocol. It is a one-way copy of the current tree into
a disposable runner: no branch, no remote authoritative state, no merge, and nothing to bring
back. That is what lets the agent skip committing intermediate work, keep editing while a command
runs (the command keeps its immutable snapshot), and fan one snapshot out to several machines.

Tradeoffs, stated plainly:

- **Nothing comes back.** Changes made on the runner (including generated files) are discarded by
  the next snapshot unless ignored; only the local worktree is authoritative. Work that should
  live on the remote belongs in remote-workspace mode.
- **Snapshots are whole trees, not incremental bundles.** Objects are reused by the hub, but the
  first run on a machine+branch clones the hub, there is no size guard, and old snapshot refs
  accumulate until `--remove-repo`.
- **Ignored remote state is a cache.** `target/`, `node_modules/` and a runner `.env` persist for
  warmth and speed, but are not refreshed by a snapshot; a changed lockfile needs a manual
  install and `cleanup` deletes the cache with the runner.
- **Secret filtering is a default, not a scanner.** Untracked secret-like paths are excluded
  before hashing; files already in `HEAD` are included; any other untracked non-ignored file
  travels. Environment variables never travel. The owner provisions runner state.
- **No per-run isolation.** The lock is per runner on one machine: the same branch can run on two
  machines at once, concurrent runs on one machine share filesystem and CPUs, and a timed-out
  remote command may keep its lock until it exits.
- **Output rewriting is a convenience, not a path mapper.** Only the canonical remote runner path
  is replaced with the local worktree realpath; other remote paths (for example `/tmp` or
  dependency paths) stay remote. Output is processed line by line; own
  selection/snapshot/warning/summary lines are not rewritten, remote stderr shares the rewriter,
  and `--local`/fallback output is not rewritten.
- **Fallback is opt-in and narrow; environment is explicit.** `--fallback-local` only covers one
  remote target on an unreachable machine or a snapshot-push failure before the command starts;
  it warns and runs locally once, never for busy runners, timeouts, nonzero remote commands or
  fan-out. `--env KEY=VALUE` is the only environment that travels, and only to the command.
- **The remote OS is the test OS.** Linux on the validated box, not macOS; use `--local` for
  Xcode/simulator/GUI checks. Submodule content, Git LFS objects and remote-generated files are
  not synced.

## Shape and invariants

- **One file.** `remotree.py`, Python 3.9+, standard library only, no runtime dependency on
  either side; install is curling one file or cloning the repo.
- **Two loops, one hub.** Local-first `exec` and remote workspaces share the same managed
  `~/.remotree/<repo>.git`, machines, aliases, root guards and `cleanup`; `exec` adds snapshot
  refs, runners and locks, and does not change active state, base refs or user worktrees.
- **One control machine.** The repo, `.env` and active state live on one laptop and are shared by
  every agent and human session there. In remote-workspace mode the remote owns the working copy
  and the build; in `exec` mode the local worktree stays authoritative and a remote runner only
  executes commands.
- **Laptop needs `python3`, `git`, `ssh`. Remote needs `sshd`, `git`, `bash`; `tmux` only for
  `enter`.** No remote Python, daemon, container, rsync, sshfs or service.
- **A workspace is a branch.** `open` selects it; no task/ticket namespace. One writer per branch
  at a time in remote-workspace mode; remote branches are ordinary git branch names. In `exec`
  mode the runner key is the local branch name; the local index, branch and `HEAD` are untouched.
- **Git is the only road.** Direct git over SSH in both directions; the remote needs no GitHub
  account or key. The laptop's `origin`/PR workflow is untouched.
- **Runners are disposable.** An `exec` runner is a tool-owned cache, not a source of truth.
  `exec` resets its tracked and untracked non-ignored state to the snapshot and keeps ignored
  files (build caches, installed dependencies, a runner-local `.env`); `cleanup` removes it.

## Decisions

1. **`open`/`close`, not `activate`/`deactivate`.** The venv-like part is the active workspace,
   but the tool never changes the shell or `PATH`, so "activate" would overpromise. `open` fuses
   "prepare the remote, create or attach the worktree, select it"; `close` clears the selection.
   No separate `bootstrap`, `activate`, `deactivate`, `machines`, `worktree`, `pull`, `fetch`,
   `agent` or `push` verbs exist.
2. **Preview only for `setup` and `cleanup`.** Those two write `~/.ssh/config` and remove remote
   state, so they print a plan unless `--apply` is given. Everyday verbs are idempotent,
   non-destructive and act directly; `--apply` on every line was pure friction in the smoke. A
   global `--dry-run` is a cheap later addition if real use wants it.
3. **Direct git only; no GitHub mode.** No remote `origin`, clone from GitHub, `push`, identity
   check (`Hi <login>!`), `--reason` approval gate, `--allow-dirty` or forwarding flag; those
   gates were one project's workflow. Freedom from GitHub credentials on the remote is the
   niche, and the laptop remains where you push and open pull requests.
4. **Active state under `.git`, not a shell change.** `.git/remotree/active.json` in the main
   repository's git common dir (`0600`, dir `0700`) holds `{machine, branch, worktree, base,
   opened_at}`: no address and no secret. It is shared by every linked worktree and shell/agent
   session in the clone, never tracked or synced, and per clone — a copy elsewhere has its own.
5. **Generated aliases are a compatibility surface.** `setup --apply` renders
   `~/.config/remotree/ssh_config` with one `Host <id>` block per machine and ensures a top-level
   `Include` in `~/.ssh/config`, so `ssh <id>` works for humans and for tools that discover
   concrete SSH aliases (DSH Execution Host derives `ssh-<id>` handles). Blocks set `HostName`,
   `User` and keepalive only: no `IdentityFile`, no `-A`.
   A matching explicit user `Host <id>` block (for example with `Port`, `ProxyJump` or
   `ProxyCommand`) is kept and excluded from the managed file, and generic `Host *` defaults do
   not count as conflicts. When the alias resolves to the expected hostname and user, all
   transport (`ssh`, git push/fetch for `exec` and remote workspaces, `run`, attach, close) uses `<id>` so those options apply;
   otherwise it falls back to the address in `.env`.
6. **`send` folds in the remote fast-forward; `bring` is refs-only.** `send` pushes a local ref
   to remote `refs/remotes/origin/<branch>` and then `git merge --ff-only` in the worktree. It
   never writes `refs/heads/<branch>`, so it cannot move a checked-out branch under the
   worktree. `bring` fetches remote `refs/heads/<branch>` into local
   `refs/remotes/remotree/<machine>/<branch>` and does nothing else: no merge, reset, checkout or
   branch deletion. That boundary is why this is not a git mirror.
7. **Cleanup gates.** `cleanup` requires an explicit `-m` or an active workspace and never
   auto-probes a machine for teardown. It previews without `--apply`, removes only tool-owned
   worktrees (dirty, ignored-file, broken or in-progress need `--discard-dirty`; locked always
   block), this repo's tmux sessions and disposable `exec` runners, keeps branches, and removes
   the bare repo only with `--remove-repo --apply` and no `[branch]`, after worktrees and runners
   are gone with no foreign entries under `runners/<repo>` and no held/orphan locks. Paths stay
   under `REMOTREE_ROOT`; roots like `/`, `$HOME` or shallow, and symlinks are refused; remote
   home/root paths are canonicalized so a symlinked home does not break worktree identity. A bare
   repo is removed or adopted only if it carries `remotree.managed=true`, written when remotree
   initializes it. Runner paths are verified by `.remotree-runner` marker and hub `origin`; lock
   directories are never force-deleted, and cleanup removes only lock directories it acquires
   itself during `--apply`.
8. **`run` and `exec` are different tools.** `run` executes argv in the active remote workspace
   and is the counterpart of `enter` for an agent that works on the box. `exec` is local-first:
   it snapshots the local worktree and runs argv on a warm runner. Neither interpolates a shell;
   both stream output; `run`, a single-target `exec` and `exec --local` pass the command's exact
   code through, while fan-out `exec` (`--all` or more than one unique `-m`) is `0` only if
   every target exits `0` and `1` otherwise. `run` stays because it is what the
   remote-workspace loop uses, and `exec` adds the local-first loop.
9. **No `--here`.** The CLI runs on the control machine; an agent already inside a remote worktree
   can use plain git, so the mode and its remote-config plumbing are gone.
10. **`--json` only on `status`.** One document is enough for callers; the state file and exit
    codes (`0` success/no-op, `1` blocker, `2` usage; `run`, a single-target `exec` and
    `exec --local` pass the command's exact code through — a single remote nonzero also prints
    `remotree: error: [exec] command on machine '<id>' exited with code N` on stderr; fan-out
    `exec` is `0` only if every target exits `0` and `1` otherwise; timeout, setup, snapshot and
    runner failures are `1`; an unreachable target or snapshot-push failure is `1` unless
    `--fallback-local` runs locally; Ctrl-C is `130`) are already machine-readable. Mutations print
    short stable human lines with SHAs and paths.
11. **`exec` is a snapshot, not a mirror or a remote checkout.** The agent stays on its local
    worktree. `exec` builds a commit of the current working tree through a private temporary
    index (`GIT_INDEX_FILE` in a fresh `remotree-index-<pid>-*` directory under the system temp
    directory, `$TMPDIR` where set, removed in
    `finally`), so the local index, branch and `HEAD` are untouched. Tracked modifications and
    deletions, staged changes and untracked non-ignored files are included; `.gitignore`d files
    and untracked secret-like paths are excluded. The snapshot is a **root commit** (no parent;
    message `remotree snapshot: branch <name> at <YYYY-MM-DDTHH:MM:SSZ>`, or
    `remotree snapshot: detached HEAD at <time>`; no local
    paths), so any machine can fetch it without shared history; only working-tree state, never
    local branch history, travels. An unborn `HEAD` is supported (empty base plus working files);
    a detached `HEAD` uses runner key `detached-<sha7>`. No merge, rebase, stash, commit on your
    branch or remote branch is created, and no `--force` is ever pushed.
12. **A warm runner is a standalone clone, not a worktree.** On first use for a (machine,
    runner_key), `exec` pushes the snapshot to the hub under
    `refs/remotree/snapshots/<full-sha>` and clones the hub into
    `~/.remotree/runners/<repo>/<runner_key>` (`--no-checkout`), where `runner_key` is the local
    branch name (`feat/nested` nests directories) or `detached-<sha7>`. It fetches the snapshot
    ref, checks it out detached, and writes `.remotree-runner` in the runner (kept through
    `clean -fd` via `.git/info/exclude`); the runner's `origin` is verified to be the hub. Later
    runs fetch the snapshot ref, then `git reset --hard FETCH_HEAD` and `git clean -fd` (no
    `-x`): tracked and untracked non-ignored content matches the snapshot exactly, while ignored
    files — `target/`, `node_modules/`, caches, a runner-local `.env` — stay warm. The runner is
    tool-owned and disposable; the local worktree is authoritative. The owner installs
    dependencies and toolchains once on the runner; `exec` never installs them or forwards
    environment variables.
13. **Secret-like untracked paths are excluded before hashing; this is not a guarantee.** The
    snapshot omits ignored files (`.gitignore`) and untracked paths matching the default
    secret-like set, a case-sensitive path-segment match: `.env`, `.env.*`, `.envrc`, `.netrc`,
    `.npmrc`, `*.pem`, `*.key`, `id_rsa*`, `*.p12`, `*.pfx`, and any segment `.ssh` or `.aws`.
    Matching untracked paths are filtered before `git add`, so they are not hashed into the local
    object database; stderr warns how many were skipped. Files already tracked in `HEAD` are
    included even when their names look secret-like (committed test fixtures are common). Other
    untracked non-ignored files are sent, so a secret with an unusual name can still travel; the
    list is a default, not a scanner, and there is no option to change it in 0.2. Provision the
    runner's environment separately if it needs one; environment variables are not forwarded by
    default (decision 19's `--env` is explicit).
14. **One snapshot, many targets; explicit `--local`.** `exec` takes the snapshot once and fans
    it out to every selected machine in parallel; each target pushes and runs independently and
    reports its own output and exit code. A single target (default selection or exactly one
    unique `-m`) streams stdout and stderr unprefixed, with selection and snapshot lines on
    stderr, and propagates the command's **exact** exit code; a nonzero code also prints
    `remotree: error: [exec] command on machine '<id>' exited with code N` and a next step on
    stderr. `--all` (all configured machines, `.env` order) or more than one unique `-m` (dupes
    deduped) prefixes per-target output and errors (stdout and stderr merged) with `[<id>] ` on
    stdout, then prints `summary:` with `  <id>: exit <N>`, `  <id>: timeout (<Ns>)` or
    `  <id>: error (<reason>)`; the overall exit is `0` only if all targets exit `0` and `1`
    otherwise. Timeout, setup, snapshot and runner failures are always `1`; an unreachable
    target/no reachable selection and a snapshot-push failure before the command starts are `1`
    too unless `--fallback-local` runs locally instead (decision 20). `--local` runs argv
    in the local repository top level, needs no `.env`, SSH or snapshot, passes the exact code
    through (signal `128+sig`, timeout `1`), and cannot be combined with `-m`/`--all`.
    `--timeout` takes a positive number of seconds (float accepted), bounds each target and the
    local command under `--local`. `--` and a non-empty argv are required; missing `--`, empty
    argv, `-m` with `--all`, or `--json` are usage errors (exit `2`). There is no automatic
    fallback from a failed remote run to local: `--local` is explicit and `--fallback-local`
    (decision 20) is a warned opt-in. Ctrl-C exits `130`. (The remote
    setup sentinel `97` is internal and is reported as exit `1`.)
15. **Per-runner locks.** On the remote, a lock directory created atomically with `mkdir` under
    `~/.remotree/locks/<repo>/<runner_key>.lock` covers both the runner update and the command,
    and is released by a trap on `EXIT`/`INT`/`TERM`/`HUP`. If another process holds it, that
    target fails with a "runner busy" message and a next step; nothing is killed or forced. The
    lock is per machine and runner, so the same branch can run on two machines at once, while two
    commands on the same runner fail as busy rather than queueing. A remote timeout kills the
    local ssh group, but the remote process and its lock may remain held until that process
    exits; a later `exec` on that runner may report it busy.
16. **Cleanup owns runners as caches.** Runners live under `REMOTREE_ROOT`, are verified by
    `.remotree-runner` marker, hub `origin` and path, and are removed by `cleanup` for this repo.
    Unlike worktrees, a runner's ignored build caches and installed dependencies are not treated
    as unbacked work — they are disposable by design. Plain `cleanup` (no branch) removes every
    verified runner for the repo regardless of caches and keeps the hub; `cleanup [branch]`
    removes that branch's workspace and its runner if present, unaffected by other branches'
    locks. Held/orphan locks, unowned/symlinked runner paths and unsafe lock trees make cleanup
    refuse (exit `1`, nothing removed); plain cleanup leaves non-runner entries under
    `runners/<repo>` alone (a symlink among them blocks). Lock directories are never force-deleted; cleanup
    removes only lock directories it acquires itself during `--apply`. Empty runner and lock
    parent directories are pruned. `--remove-repo` requires no `[branch]`, all worktrees and
    runners gone, no foreign entries under `runners/<repo>` and no held/orphan locks; it removes
    the hub and its snapshot refs. Plain `cleanup` keeps snapshot refs until then.
17. **Remote environment and platform are the owner's.** `exec` runs on the remote OS and
    toolchain (Linux on the validated box), not macOS; tests that need the laptop (Xcode,
    simulators, GUI, local fixtures) run with `--local`. Submodule content, Git LFS objects and
    files generated on the remote are not synced: the snapshot carries a gitlink, not submodule
    files, and LFS objects are not fetched. A snapshot overwrites tracked and untracked
    non-ignored remote-generated files; ignored generated files persist. One runner per
    branch+machine means worktree-local state (a branch-specific `.env`, installed dependencies)
    belongs to that runner. `exec` emits the same low-disk warning as `open`/`run` when the
    remote is below `REMOTREE_MIN_FREE_GB`; it has no huge-snapshot guard and never deletes to
    make room.
18. **`status` reports runners.** Existing fields stay; `status --json` adds `remote.runners`, a
    list of runner objects with `path`, `key` and `locked` (empty when there are none), and human output
    shows `runners: none` or each runner path marked `(locked)` when held. This is read-only
    visibility into where `exec` keeps its disposable clones.
19. **`--env` is explicit; nothing is forwarded implicitly.** `--env KEY=VALUE` is repeatable;
    the name must match `[A-Za-z_][A-Za-z0-9_]*`, a later duplicate wins, and the value is never
    echoed by remotree or written into the snapshot or runner. It adds variables to the command
    only (not to `exec`'s own SSH/git/runner setup), applies to every target in fan-out, and
    applies to `--local` and a `--fallback-local` run as well; the value is everything after the
    first `=` (empty, spaces, `=`, quotes, `$` and newlines allowed); `--local` otherwise
    inherits the local environment, and a
    remote command otherwise sees the remote's own. A malformed `--env` is a usage error (exit
    `2`) and must not echo the value or contact a machine. Values are visible to the command and
    anything it runs, like any process environment.
20. **`--fallback-local` is explicit, warned and narrow.** It applies to one remote target only
    (not `--all`, more than one `-m`, or `--local`). It fires when the target is unreachable,
    selection finds no reachable machine, or the snapshot push fails before the command starts;
    it prints `remotree: warning: fallback-local: <reason>; running the command locally in the
    worktree instead` and runs argv once in the local worktree with `--env`/`--timeout`, exiting
    with the local command's exact code; the local run gets a fresh full timeout and no retry.
    It never fires for an active machine removed from `.env`, an unknown machine, a config or
    root-guard error, an unmanaged/non-bare/symlinked hub, a snapshot or local-identity failure,
    a busy runner, a remote setup error, a remote nonzero exit or a timeout; fan-out never
    falls back. A fallback creates no runner (a failed push may leave a newly initialized hub);
    an explicitly chosen unreachable target has already printed `machine:`/`snapshot:` lines,
    while a selection failure prints neither. There is no automatic fallback without the flag.
21. **Command output rewrites the runner path to the local worktree.** Streamed stdout and stderr
    are processed line by line; every occurrence of the canonical remote runner absolute path is
    replaced with `realpath` of the local worktree top level, so `file:line` references point at
    local files. This applies in single and fan-out mode (the `[<id>] ` prefix is added after
    rewriting). `remotree`'s own selection/snapshot/warning/summary lines are untouched; remote
    stderr shares the rewriter and only changes if it contains the canonical runner path; other
    remote paths are not rewritten; `--local` and a fallback local run are not rewritten; a
    final line without a newline is preserved without an added newline (fan-out decodes lines
    with replacement to add the prefix).

## Sync protocol summary

All transfers are direct git over SSH; the remote bare repo has no `origin`. Remote-workspace
verbs move committed refs only; `exec` moves a root snapshot of the local working tree (ignored
files and untracked secret-like files excluded), never local branch history.

- **`open`** ensures `~/.remotree/<repo>.git` (bare init, local `user.name`/`user.email` copied
  in, require local identity, `remotree.managed=true`), seeds or updates `<base>` with `--from`
  (first use: current local branch; later: local `<base>` unless overridden) by pushing
  `refs/heads/<base>` and `refs/remotes/origin/<base>` with `--atomic` (ordered fallback with a
  partial-state report), then creates `worktrees/<repo>/<branch>` from `origin/<base>` with
  `--no-track` or attaches an existing branch. A workspace cannot be the base branch; `open main`
  is refused unless `--base` differs. It reuses a registered worktree for the same branch
  (idempotent), never resets/forces/prunes/removes, and refuses a checked-out base, an
  unregistered existing path, or an unmanaged bare repo.
- **`send`** requires the remote worktree to be registered, on `<branch>`, clean and with no
  merge/rebase/cherry-pick/revert/bisect in progress. It pushes `<ref>` (default: current local
  branch) to `refs/remotes/origin/<branch>` with an explicit refspec, no force, delete, tags or
  prune, then fast-forwards the worktree from that ref. A non-fast-forward stops with a hint to
  `bring`, reconcile yourself and send again; if the push worked and the ff-only merge failed,
  only the remote-tracking ref moved (reported, harmless).
- **`bring`** fetches `refs/heads/<branch>` into
  `refs/remotes/remotree/<machine>/<branch>` and reports old and new SHA. A non-fast-forward
  update of that local ref stops with a hint; it never forces. Review with `git log`/`git show`,
  then integrate yourself. `remotree` is a reserved remote name.
- **`exec`** snapshots the local working tree into a root commit through a private temporary
  index in a fresh `remotree-index-<pid>-*` directory under the system temp directory (local
  index, branch and `HEAD` untouched; unborn and
  detached `HEAD` handled). Untracked secret-like paths are filtered before hashing; ignored
  paths are excluded; tracked-in-`HEAD` files are included. The snapshot is pushed to the managed
  hub as `refs/remotree/snapshots/<full-sha>` (unique ref, no force, no user branch), then
  fetched into the runner for `runner_key` (local branch name or `detached-<sha7>`), which is
  cloned from the hub on first use and reset with `reset --hard FETCH_HEAD` + `clean -fd`
  (without `-x`). A new hub is initialized as managed (`remotree.managed=true`); an unmanaged,
  non-bare or symlinked hub is refused. The runner must carry `.remotree-runner` and a hub
  `origin`; a foreign directory or symlink is refused. A lock directory at
  `~/.remotree/locks/<repo>/<runner_key>.lock` (atomic `mkdir`, trap-released on
  `EXIT`/`INT`/`TERM`/`HUP`) covers update and run; a held lock fails that target as busy. It
  does not move base refs, worktrees, active state or any branch; it never removes ignored files
  in the runner. Command output is line-buffered and rewrites the runner path to the local
  worktree realpath; `--env KEY=VALUE` adds command-only variables; `--fallback-local` may
  replace an unreachable single target or push failure with a warned local run. Plain `cleanup`
  removes the repo's runners but keeps the hub, so snapshot refs
  accumulate until `--remove-repo`; they are never fetched into your local clone.
- **Base drift:** the base moves only through `open --from`/`--base`, fast-forward only. Existing
  worktrees are never moved or rebased; merge or rebase in the worktree yourself and `send`/
  `bring` as usual.
- **Never:** automatic merge, rebase, stash, commit on your branch, clean of the local tree,
  branch deletion, force push/fetch, `--force-with-lease`, `--delete`, git's `--tags`/`--all`/
  `--mirror`/`--prune`, `+`/`:` refspecs, rsync or any second source of truth. The only reset and
  clean happen inside the tool-owned runner, against the pushed snapshot.

## Deliberately not built

Not a git mirror (no submodule sync, automatic merge/rebase, backup refs, commit rewriting,
foreign-commit policing, prune discovery or branch replacement). No toolchain installation,
dependency provisioning, environment-variable forwarding or `.env` syncing; no GitHub mode,
remote `origin`, identity check, PR creation or forwarding. No remote daemon, Python, container,
file sync or remote state/log directory. No per-run isolation, service orchestration, scheduler
or queue: a busy runner refuses instead. No automatic snapshot garbage collection beyond removing
the hub with `--remove-repo`; no configurable snapshot exclusion list or size guard. No TUI,
dashboard, session manager, fleet inventory or reboot resilience. No agent templates, plugins or
profile automation. No `--here`, JSON registry/CRUD, policy tables, or dry-run/JSON on every
command. No Windows remote, multi-user management or auto-cleanup.

## Open questions and risks

- **Validation gap.** Interactive TTY `enter`, a real `enter --agent` session, auto-selection on a
  loaded host, homes with spaces, macOS remotes and DSH/Claude remote integration still need a
  recorded real-machine smoke; see [smoke.md](smoke.md) and the checklist in
  [CONTRIBUTING](../CONTRIBUTING.md). `exec` has a single-machine real-machine smoke (snapshot,
  exclusions, ignored-cache persistence, `--local`, one-machine `--all`, cleanup); multi-machine
  fan-out, busy-lock refusal, `--timeout`, nonzero remote exit, a real build/test and
  auto-selection under load are unit-tested or not exercised; a second short smoke covered
  single-target path rewriting, `--env` with simple values and `--fallback-local` on an
  unreachable machine, while path rewriting in fan-out, `--env` special values, fallback on a
  push failure/no-reachable selection and a nonzero local fallback remain unit-tested only —
  [smoke.md](smoke.md) is the list.
- **Direct git URL edge cases and slow hosts.** The scp-like `<address>:<git_dir>` form works with
  a home path containing `@`; non-standard ports and `ProxyJump` go in your own SSH config, not
  `.env`; homes with spaces are unit-tested only. Host keys must be known (`BatchMode=yes` accepts
  no new one). Auto-selection probes each machine with a 15-second budget; on a heavily loaded
  shared host that can time out — pass `-m <id>` or retry when it is quieter.
- **Repo key collisions and base drift.** Two repos with the same basename on one remote collide
  (`REMOTREE_REPO_NAME` overrides the key). The base moves only through `open --from`, so a daily
  workflow where local `main` moves far ahead may eventually want a `base` command.
- **Remote PATH.** `run` executes under a non-login bash (so nvm/`~/.local/bin` may be missing);
  `exec` runs its argv the same way; use absolute paths, `enter` (a login shell), or
  `bash -lc '...'` in the argv. No PATH override is in v0.2; environment variables are not
  forwarded by default (only explicit `--env KEY=VALUE`, decision 19); argv is passed as an
  explicit array.
- **`exec` snapshot size, secrets and freshness.** The snapshot is the whole local working tree
  minus ignored files and the default untracked secret-like set (case-sensitive path-segment
  match; no option to change it in 0.2). Large untracked non-ignored files travel; a secret whose
  name does not match that set travels too; files already in `HEAD` are included because they
  are already in the repository. Matching untracked paths are filtered before hashing and stderr
  warns how many were skipped. Runner-local ignored state — build caches, installed
  dependencies, a runner `.env` — persists across runs and is not refreshed by a snapshot; if a
  lockfile changes you must reinstall in the runner yourself, and `cleanup` removes those caches
  with the runner. The first run on a machine+branch clones the hub and pushes the full
  snapshot; later runs reuse objects, but there is no size guard, the remote low-disk check is a
  warning only, and there is no snapshot garbage collection beyond removing the hub. Plain
  `cleanup` keeps the hub and its snapshot refs; `--remove-repo` removes them.
- **`exec` is not a sync engine.** Submodules travel as gitlinks without their content; Git LFS
  objects are not fetched; files generated on the remote are overwritten by the next reset if
  they are not ignored (ignored generated files persist). Remote-only tests run in the remote
  Linux environment, not on macOS; use `--local` for checks that need the laptop, Xcode,
  simulators or local fixtures. Commands run against
  one immutable snapshot, so local edits made while a remote command is running are not seen
  until the next `exec`.
- **`exec` output rewriting, fallback and environment.** Only the canonical remote runner path
  is rewritten to the local worktree realpath; other remote paths (`/tmp`, toolchains, dependency
  paths) stay remote, and a path-like string in binary output is not protected from matching.
  Rewriting is line-buffered, so output is delivered per line rather than as raw chunks; a final
  unterminated line is preserved, and fan-out decodes lines with replacement to add its prefix.
  `--fallback-local` fires only for one remote target on an unreachable machine/no reachable
  selection or a snapshot-push failure before the command starts; it warns, runs locally once
  with the local environment plus `--env`, and never fires for a busy runner, setup error,
  timeout, nonzero remote exit or fan-out. A failed push may leave a newly initialized hub
  behind (no runner is created); the local fallback does not clean it. `--env` values are not
  echoed by remotree but are readable by the remote command and its children. The second
  real-machine smoke exercised single-target path rewriting, simple `--env` values and an
  unreachable `--fallback-local` target; fan-out rewriting, special `--env` values and fallback
  on a push failure remain unit-tested only.
- **`exec` concurrency and cleanup.** The lock is per runner on one machine: the same branch can
  run on two machines at once, while a second command on the same machine and runner fails as
  busy. A remote timeout or Ctrl-C can leave the remote command and its lock running, so a later
  `exec` on that runner may still be refused as busy. `cleanup` removes runners as disposable
  caches without a dirtiness gate; held/orphan locks, unowned/symlinked runner paths and unsafe
  lock trees refuse; plain cleanup leaves non-runner entries under `runners/<repo>` alone, and
  `--remove-repo` additionally refuses foreign entries there. Lock directories are never
  force-deleted (cleanup removes only lock dirs it acquires itself). `--remove-repo` also removes
  snapshot refs, so remote-only state that only exists in a runner is gone with it. There is no
  per-run isolation: concurrently run commands on one machine share its filesystem and CPUs.
- **Cleanup data loss.** `--remove-repo` destroys remote-only branches and commits;
  `--discard-dirty` loses uncommitted work; removing a runner loses its ignored caches and any
  runner-local files. Previews and refusals reduce the risk, not to zero.
- **SSH config changes.** `setup` inserts an `Include` into `~/.ssh/config` (backed up once,
  never duplicated); some users may prefer only the managed file, and `ssh -G` behaviour can
  differ across OpenSSH versions and platforms.
- **Adoption.** The terminal/agent layer is crowded. The bet is that tiny size, no remote
  install, direct-VPS sync, one shared active workspace and SSH-only local-first `exec` are
  enough for one real user; if people do not need active state or aliases, the niche is thin.
- **Release details.** MIT, single file; PyPI metadata exists but nothing was published at
  0.1.0 or 0.2.0. Name/package availability was checked on 1 January 2027; no trademark search
  was done.

## Validation

The suite has 47 tests (27 for the v0.1 verbs, 20 for `exec` in `tests/test_exec.py`) and is
stdlib `unittest` with a fake SSH/tmux backend and real local git: no network, no real SSH; CI
runs it on Ubuntu and macOS with Python 3.9 and 3.12. The fake SSH backend scrubs the remote
environment to mimic `sshd`, so "not forwarded by default" is tested. It covers the `exec` snapshot
(tracked, staged, untracked, deleted, ignored and secret-like paths; local index and branch
untouched; root commit; no absolute local paths in the message), runner reset and ignored-cache
persistence, unmanaged-hub and foreign-runner refusal, busy and orphan locks, fan-out with
`-m`/`--all` (prefix, summary, exit codes, unreachable target), `--local` (including exact exit
code and no `.env` needed), `--timeout`, `--env` validation/passing/redaction, `--fallback-local`
(unreachable, no reachable selection, push failure, no fallback for busy/timeout/nonzero/fan-out),
output path rewriting (stdout/stderr, bytes and final unterminated line, fan-out), flag mutual
exclusion, active-machine-removed selection, `status` runner reporting, and cleanup of runners,
locks and `--remove-repo`. A manual
real-machine checklist is in
[CONTRIBUTING](../CONTRIBUTING.md); the recorded smokes in [smoke.md](smoke.md) (v0.1 remote
workspaces, v0.2 first `exec` smoke, and the second v0.2 smoke for path rewriting, `--env` and
`--fallback-local`) are the only real-machine evidence.
