# Why remotree is this small

**Status: v0.1, 1 January 2027.** This note explains what `remotree` is for, why it has nine
commands and one file, and what was deliberately left out. Usage is in the [README](../README.md),
neighbours in [alternatives](alternatives.md), changes in the [CHANGELOG](../CHANGELOG.md).

## The real story

The laptop was at 97% disk (6–7 GiB free): a 232 MB `.git`, 45 worktrees (about 11 GB) and 148
dirty entries in the main tree. The machine with room was a shared Ubuntu 24.04 box with 74 GiB
free, six cores, 31 GiB RAM, other users' tmux sessions, no passwordless `sudo`, and a home
directory containing `@`. The goal was not "remote development" in general: move the
write/build/test loop to a box with disk, keep the laptop as the review surface, and let agents
keep working from one machine.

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

**Not verified on a real machine — unit-tested with fakes only:** an interactive TTY `enter` and
a real `enter --agent <cmd>` session; auto-selection on a loaded or slow host; a remote home with
spaces; macOS remotes; DSH Execution Host and remote skill discovery; GitHub push, identity
checks and agent forwarding (`-A`), none of which is in v0.1. A full project verify of the
predecessor never completed: the first run failed on a stale optional native binding and the
second was stopped to avoid overloading the shared box. "Tested on a real machine" in this
repository means that list, not the whole tool.

## Needed, not overbuilt

The honest ratio: the 20% that mattered was machines plus aliases, a bare repo plus worktrees,
direct git-over-SSH seed/send/bring, `run`, the active-state lifecycle, `cleanup` and read-only
`status`; the other 80% was one project's GitHub, approval, toolchain and agent policy.

| Capability | The internal tool | `remotree` v0.1 |
| --- | --- | --- |
| Machines | `.env` list, default, active, explicit, first reachable | Kept; six config keys, no registry or CRUD |
| SSH aliases | Managed file, `Include`, backup, `ssh -G` conflict check | Kept |
| Remote layout | Bare repo plus worktree root | `~/.remotree/<repo>.git` + `worktrees/<repo>/<branch>` |
| Sync | GitHub and direct, `fetch`/`push`/`pull`/`send`/`bring`, forwarding | Direct only: seed in `open`, `send`, refs-only `bring` |
| Lifecycle | `activate`/`deactivate` with a task namespace | `open`/`close` by branch; repo-scoped active state |
| Run | Explicit argv, bounded output, timeout, detach, PATH pinning | Explicit argv, streamed output, optional timeout |
| Cleanup | Repo-scoped, preview, dirty gates, `--remove-repo` | Kept, with an explicit/active machine only |
| Bootstrap | Repo, toolchains (Rust/Node/pnpm), keys | Cut; `open` lazily ensures the bare repo; you own toolchains |
| GitHub | Remote `origin`, push gates, identity check, forwarding | Cut; your own git and GitHub from the laptop |
| Agents | `start`/`attach`/`list`/`logs`, templates, logs | `enter` runs a shell or `REMOTREE_AGENT`/`--agent` in tmux |

## Shape and invariants

- **One file.** `remotree.py`, Python 3.9+, standard library only, no runtime dependency on
  either side; install is curling one file or cloning the repo.
- **One control machine.** The repo, `.env` and active state live on one laptop and are shared by
  every agent and human session there; the remote owns the working copy and the build.
- **Laptop needs `python3`, `git`, `ssh`. Remote needs `sshd`, `git`, `bash`; `tmux` only for
  `enter`.** No remote Python, daemon, container, rsync, sshfs or service.
- **A workspace is a branch.** `open` selects it; no task/ticket namespace. One writer per branch
  at a time; remote branches are ordinary git branch names.
- **Git is the only road.** Direct git over SSH in both directions; the remote needs no GitHub
  account or key. The laptop's `origin`/PR workflow is untouched.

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
   transport (`ssh`, git push/fetch, `run`, attach, close) uses `<id>` so those options apply;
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
   block) and this repo's tmux sessions, keeps branches, and removes the bare repo only with
   `--remove-repo --apply` and no `[branch]`. Paths stay under `REMOTREE_ROOT`; roots like `/`,
   `$HOME` or shallow, and symlinks are refused; remote home/root paths are canonicalized so a
   symlinked home does not break worktree identity. A bare repo is removed or adopted only if it
   carries `remotree.managed=true`, written when remotree initializes it.
8. **`run` stays.** It was the remote tool call the agent loop actually used: a thin "exec argv
   in this workspace", with no shell interpolation — not a snapshot, bundle or remote-exec platform.
9. **No `--here`.** The CLI runs on the control machine; an agent already inside a remote worktree
   can use plain git, so the mode and its remote-config plumbing are gone.
10. **`--json` only on `status`.** One document is enough for callers; the state file and exit
    codes (`0` success/no-op, `1` blocker, `2` usage; `run` passes the remote command's code
    through) are already machine-readable. Mutations print short stable human lines with SHAs and paths.

## Sync protocol summary

All transfers are direct git over SSH; the remote bare repo has no `origin`. Only committed refs
travel; uncommitted work stays where it was made.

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
- **Base drift:** the base moves only through `open --from`/`--base`, fast-forward only. Existing
  worktrees are never moved or rebased; merge or rebase in the worktree yourself and `send`/
  `bring` as usual.
- **Never:** automatic merge, rebase, stash, commit, clean, branch deletion, force push/fetch,
  `--force-with-lease`, `--delete`, `--tags`, `--all`, `--mirror`, `--prune`, `+`/`:` refspecs,
  rsync or any second source of truth.

## Deliberately not built

Not a git mirror (no submodule sync, automatic merge/rebase, backup refs, commit rewriting,
foreign-commit policing, prune discovery or branch replacement). No toolchain installation or
detection; no GitHub mode, remote `origin`, identity check, PR creation or forwarding. No remote
daemon, Python, container, file sync or remote state/log directory. No TUI, dashboard, session
manager, scheduler, fleet inventory or reboot resilience. No agent templates, plugins or profile
automation. No `--here`, JSON registry/CRUD, policy tables, or dry-run/JSON on every command. No
secrets provisioning or `.env` syncing; no Windows remote, multi-user management or auto-cleanup.

## Open questions and risks

- **Validation gap.** Interactive TTY `enter`, a real `enter --agent` session, auto-selection on a
  loaded host, homes with spaces, macOS remotes and DSH/Claude remote integration still need a
  recorded real-machine smoke; see [smoke.md](smoke.md) and the checklist in
  [CONTRIBUTING](../CONTRIBUTING.md).
- **Direct git URL edge cases and slow hosts.** The scp-like `<address>:<git_dir>` form works with
  a home path containing `@`; non-standard ports and `ProxyJump` go in your own SSH config, not
  `.env`; homes with spaces are unit-tested only. Host keys must be known (`BatchMode=yes` accepts
  no new one). Auto-selection probes each machine with a 15-second budget; on a heavily loaded
  shared host that can time out — pass `-m <id>` or retry when it is quieter.
- **Repo key collisions and base drift.** Two repos with the same basename on one remote collide
  (`REMOTREE_REPO_NAME` overrides the key). The base moves only through `open --from`, so a daily
  workflow where local `main` moves far ahead may eventually want a `base` command.
- **Remote PATH.** `run` executes under a non-login bash (so nvm/`~/.local/bin` may be missing);
  use absolute paths or `enter` (a login shell). No PATH override is in v0.1.
- **Cleanup data loss.** `--remove-repo` destroys remote-only branches and commits;
  `--discard-dirty` loses uncommitted work. Previews and refusals reduce the risk, not to zero.
- **SSH config changes.** `setup` inserts an `Include` into `~/.ssh/config` (backed up once,
  never duplicated); some users may prefer only the managed file, and `ssh -G` behaviour can
  differ across OpenSSH versions and platforms.
- **Adoption.** The terminal/agent layer is crowded. The bet is that tiny size, no remote
  install, direct-VPS sync and one shared active workspace are enough for one real user; if
  people do not need active state or aliases, the niche is thin.
- **Release details.** MIT, single file; PyPI metadata exists but nothing was published at
  0.1.0. Name/package availability was checked on 1 January 2027; no trademark search was done.

## Validation

The suite is stdlib `unittest` with a fake SSH/tmux backend and real local git: no network, no
real SSH; CI runs it on Ubuntu and macOS with Python 3.9 and 3.12. A manual real-machine checklist
is in [CONTRIBUTING](../CONTRIBUTING.md); the recorded smoke is [smoke.md](smoke.md) and is the
only real-machine evidence.
