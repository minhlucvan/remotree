# remotree

**Git worktrees on any SSH box — no daemon, no containers, no runtime.**

`remotree` moves worktrees to a remote machine you can already SSH into, so builds, tests and
agents run where the disk and CPU are while your laptop stays the place you choose, review and
approve. It is one Python file; nothing is installed on the remote beyond `sshd`, `git` and `bash`.

**Laptop needs only `python3`, `git` and `ssh`. Remote needs only `sshd`, `git` and `bash`;
`tmux` is optional and only for `enter`.**

[Design](docs/design.md) · [Alternatives](docs/alternatives.md) · [Changelog](CHANGELOG.md) ·
[Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)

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

**Not verified on a real machine — unit-tested with fakes only:** an interactive TTY `enter` and a
real `enter --agent <cmd>` session; auto-selection on a loaded or slow host; a remote home path
with spaces; macOS remotes; DSH Execution Host and remote skill discovery; GitHub push and
forwarding, neither in v0.1. A full `cargo xtask verify` of the predecessor never completed: the
first run failed on a stale native binding, the second was stopped to spare the box. "Tested on a
real machine" means the list above, not every verb.

So this is the **extracted 20%**: machines plus aliases, a bare repo plus worktrees, direct
git-over-SSH seed/`send`/`bring`, `run`, the active-workspace lifecycle, `cleanup`, read-only
`status`. [docs/design.md](docs/design.md) records the cut; the other 80% was one project's policy.

## What it does

- **One control machine; the venv idea without shell activation.** Your laptop holds the repo,
  `.env` and active state; `open` selects a workspace and writes repo-scoped state that every shell
  and agent session uses without flags, and `close` leaves it. Nothing in your shell or `PATH`
  changes; the remote owns the working copy and the build.
- **A machine** is a short ID plus `user@host` in the repo's untracked `.env`; addresses live only
  there. `setup` generates `Host <id>` aliases so `ssh <id>` works for you and for agent tooling
  that discovers concrete SSH aliases.
- **A workspace is a branch:** `~/.remotree/worktrees/<repo>/<branch>`. No task namespace; one
  writer per branch; remote branches are ordinary git branch names.
- **Git is the only road.** Direct git over SSH both ways; the remote needs no GitHub account or
  key, and your laptop's `origin`/PR workflow is untouched. No remote runtime: no Python, daemon,
  container, rsync, sshfs or service on the box.

Remote layout (root `~/.remotree`, overridable with `REMOTREE_ROOT`):

```text
~/.remotree/<repo>.git/                 # bare object store shared by every worktree
~/.remotree/worktrees/<repo>/<branch>/  # linked worktree checked out on <branch>
```

Local state: `.env` (untracked), `.git/remotree/active.json`, `~/.config/remotree/ssh_config` and
a top-level `Include` in `~/.ssh/config` added by `setup --apply`.

## Install

Python 3.9+, `git` and `ssh` on the laptop; nothing else, no third-party packages.

**Single file (recommended)** — put it on your `PATH`:

```sh
curl -fsSL https://raw.githubusercontent.com/minhlucvan/remotree/main/remotree.py \
  -o ~/.local/bin/remotree
chmod +x ~/.local/bin/remotree
```

**Clone and run:** `git clone https://github.com/minhlucvan/remotree && cd remotree && ./remotree.py --help`.

**PyPI:** planned; nothing was published for 0.1.0. `pyproject.toml` is ready for a future
`uv tool install remotree` / `pipx install remotree`.

## Quickstart: a branch on a remote box

Put your machine list in `.env` at the repo root. It is gitignored; only `REMOTREE_*` keys are
read, so other app keys can share it and are never printed, used or synced. Values are invented.

```dotenv
# .env — never commit
REMOTREE_MACHINES=dev-1=owner@dev-1.example.invalid,dev-2=owner@dev-2.example.invalid
REMOTREE_DEFAULT=dev-1
```

Optional keys: `REMOTREE_AGENT` (command `enter` runs; unset = login shell), `REMOTREE_ROOT`,
`REMOTREE_REPO_NAME`, `REMOTREE_MIN_FREE_GB` — see [.env.example](.env.example). Then:

```sh
remotree setup --apply                 # once: generate ssh <id> aliases (preview without --apply)
remotree open feat-x --from main       # seed remote base, create worktree, select it
remotree enter --agent claude          # or: remotree enter --shell
remotree run -- pnpm test              # active workspace: no machine or branch flags
remotree send                          # local commits -> remote worktree
remotree bring                         # remote commits -> refs/remotes/remotree/dev-1/feat-x
remotree close --stop                  # leave; worktree and branch stay
remotree cleanup -m dev-1 --apply --remove-repo   # retire the box's copy of this repo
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

All transfers are **direct git over SSH**; the remote bare repo has no `origin`, and only committed
refs travel — uncommitted work stays where it was made (a dirty local tree is warned about).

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
  `base` command in v0.1.
- **Never automatic:** merge, rebase, stash, commit, clean, branch deletion, force push/fetch,
  `--force-with-lease`, `--delete`, `--tags`, `--all`, `--mirror`, `--prune`, `+`/`:` refspecs,
  rsync or file sync. The tool stops on divergence; you reconcile.

Your GitHub workflow stays your own: push from the laptop and open PRs there. On a full disk, use
`bring` + `git show` instead of a local checkout.

## Commands

Nine verbs. Exit codes: `0` success/no-op, `1` blocker/failure, `2` usage; `run` passes the remote
command's exit code through (a timeout is `1`). Errors name the failed gate and the next step.

| Command | Flags | What it does | Mutates |
| --- | --- | --- | --- |
| `setup` | `[--apply]` | Validate `.env`, show machines and alias state; with `--apply` write managed SSH aliases and the `Include` (one-time backup, conflict check; matching explicit user `Host <id>` blocks are kept). Local only, no remote call. | `~/.ssh/config`, `~/.config/remotree/ssh_config` |
| `status` | `[-m ID] [--json]` | Local machines and active workspace; remote readiness: ssh, disk, git, tmux, agent binary, bare repo, worktrees, sessions. Read-only. | nothing |
| `open` | `[branch] [-m ID] [--from REF] [--base NAME]` | Make a workspace current: ensure the bare repo (seed/update base), create or attach the worktree, write active state. Branch defaults to the current local branch; cannot be the base branch; idempotent; fast-forward only. | remote bare repo/worktree, local state |
| `enter` | `[branch] [-m ID] [--shell \| --agent CMD] [--print]` | Start or attach a tmux session in the workspace running a shell or `REMOTREE_AGENT`/`--agent`. TTY attaches; non-TTY or `--print` ensures the session and prints the exact `ssh -t <id> ...` attach command instead of hanging (if the alias is not ready it tells you to run `setup --apply`; no raw address is printed). | tmux session |
| `run` | `[branch] [-m ID] [--timeout N] -- ARGV...` | Run explicit argv in the workspace, stream combined output, propagate the exit code. No shell interpolation; no tmux needed. Enforces the same root/symlink/worktree/ownership guards as `enter`; Ctrl-C exits 130 and kills the local ssh group (the remote command may continue). | whatever the command does |
| `send` | `[--ref REF] [-m ID]` | Push a local ref to remote `refs/remotes/origin/<branch>`, then fast-forward the remote worktree. Refuses dirty/in-progress and fails closed on git errors; non-FF stops; never writes `refs/heads/<branch>`. | remote refs + worktree |
| `bring` | `[branch] [-m ID]` | Fetch remote `refs/heads/<branch>` to local `refs/remotes/remotree/<machine>/<branch>` (`--no-tags`). | local refs only |
| `close` | `[--stop]` | Clear the active workspace; `--stop` kills only the active workspace's tmux session. Offline-safe and idempotent; leaves worktree, branch and repo. | local state (+ tmux) |
| `cleanup` | `[branch] [-m ID] [--remove-repo] [--discard-dirty] [--apply]` | Remove tool-owned worktrees, tmux sessions and local active state for this repo on that machine (or one workspace with `[branch]`); preview by default. Dirty, ignored-file, broken or in-progress worktrees block unless `--discard-dirty --apply`; unmanaged repos are refused. Needs an explicit or active machine; never auto-selects. | remote tool-owned paths/tmux, local state |

- `-m`/`--machine ID` works on machine-contacting commands; with no active workspace, a workspace
  command without `[branch]` says to `open` first. `cleanup` never auto-probes.
- **Selection:** explicit `-m` always wins and never falls back; else the active workspace's
  machine (unreachable fails); else `REMOTREE_DEFAULT` (unreachable fails); else the first machine
  that answers. If the active machine was removed from `.env`, `open`/`send`/`bring`/`enter`/`run`
  refuse unless `-m` is given; only `status` warns and falls back. ID and source are printed;
  `status --json` carries them.
- **Active state:** `.git/remotree/active.json` in the main repo's git common dir (`0600`),
  `{machine, branch, worktree, base, opened_at}` — no address or secret; never tracked or synced;
  per clone; shared by linked worktrees; written by `open`, cleared by `close`/`cleanup --apply`.
- `--json` only on `status`; `--apply` only on `setup` and `cleanup`; no `--here` (the CLI runs on
  the control machine).

## Agents

Any agent, one protocol. The CLI only knows shell, SSH, git and tmux; the agent is a command.

- **`REMOTREE_AGENT`** (or `--agent <cmd>`) is what `enter` runs in the remote worktree: `claude`,
  `codex`, `dsh`, or a wrapper. `--shell` forces a login shell; with neither, `enter` gives one.
  No agent-specific flags; remote permissions and model credentials are your choice, never synced
  or forwarded.
- **Two ways to work:** run the agent locally on the control machine and let it call
  `remotree run -- <build/test>` as remote tool calls (the thinnest loop); or `remotree enter
  --agent <cmd>` to start it in tmux on the remote and attach with `ssh -t` or the printed command.
- **One control machine.** Active state is shared by every shell and agent session: whichever
  opens a workspace, the others' `run`/`send`/`bring`/`enter` default to it; `-m`/`[branch]`
  overrides; `close` resets.
- **Skill, not a plugin.** Copy [.agents/skills/remotree/SKILL.md](.agents/skills/remotree/SKILL.md)
  into your project (Claude Code also sees the `.claude/skills/remotree` symlink), or add this to
  `AGENTS.md`/`CLAUDE.md`:

```markdown
## Remote worktrees
Use `remotree` from the control machine (skill: `.agents/skills/remotree/SKILL.md`).
`status`; `open <branch> --from <ref>`; `run -- <argv>`; `enter --agent <cmd>`; `send`/`bring`; `close`.
One writer per branch. Never force, clean or commit `.env`. Ask the owner before
`cleanup --discard-dirty` or `cleanup --remove-repo`.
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
  and removes only its worktrees (pruning empty `worktrees/` dirs) and, with `--remove-repo`, its
  exact bare repo — checked to be under the root and not a symlink; roots like `/`, `$HOME` or
  shallow are refused. `setup` (touches `~/.ssh/config`) and `cleanup` preview unless `--apply`;
  `--discard-dirty`/`--remove-repo` need `--apply`. No `sudo`, `apt`, global git config or writes
  to other projects, caches or `/tmp`.
- **Never destroy unbacked work; fast-forward or stop.** `cleanup` removes clean worktrees only.
  Dirty, ignored-file (`.env`, build caches), broken or in-progress ones block unless
  `--discard-dirty --apply` (which warns what is lost); locked worktrees always block. Branches
  stay unless `--remove-repo`, which needs no `[branch]` and runs only after worktrees are gone;
  removing a worktree never deletes its branch. `send`/`bring`/`open` never force, reset, clean or
  delete; divergence stops with a next step.
- **SSH, quoting, privacy.** `setup` backs up `~/.ssh/config` once, preserves content, never
  duplicates the `Include`, removes stale aliases and stops on `ssh -G` conflicts; a matching
  explicit user `Host <id>` block (e.g. with `Port`/`ProxyJump`/`ProxyCommand`) is kept and
  excluded from the managed file, and generic `Host *` defaults do not conflict. When the alias
  resolves to the expected host/user, every transport uses `<id>` so those options apply;
  otherwise it falls back to the `.env` address. No `IdentityFile`, no `-A`; `BatchMode=yes`
  means host keys must already be known. Local commands are explicit argv (`shell=True` never
  used); remote commands are one quoted `bash -s` script; `run` passes argv as a quoted array;
  IDs, branches (including rejecting `@{-1}`), repo keys, root and paths are validated; paths are
  canonicalized so a symlinked remote home does not break worktree identity, and symlinks below
  the root are refused. `.env` is never printed, synced or committed; only `REMOTREE_*` keys are
  read, and other keys never reach argv. `status` prints no addresses (`setup` shows yours);
  credentials are never provisioned or forwarded.
- **Disk, shared box, exit codes.** `status` reports free space; `open`/`run` warn below
  `REMOTREE_MIN_FREE_GB` (default 2 GiB, warning only); nothing is auto-deleted. Sessions are
  prefixed `remotree-<repo>-<machine>-<branch>`; only one exact session is killed (no `pkill`); no
  daemon. Exit codes: `0` success/no-op, `1` blocker/failure, `2` usage — except `run`, which
  passes the remote code through (a timeout is `1`); no rollback promise, re-running is safe.

## Requirements

- **Laptop:** Python 3.9+ (stdlib only), `git`, `ssh`; macOS/Linux tested, Windows untested.
- **Remote and machines:** `sshd` with a known host key, `git`, `bash`; `tmux` only for `enter`;
  no Python, daemon, container or `sudo`; no toolchain install — `run` and `enter` see the
  remote's own. `REMOTREE_MACHINES=id=user@host,...` in `.env`; non-standard ports and `ProxyJump`
  go in your own SSH config, not `.env`. Linux remote validated; macOS untested; Windows out of scope.

## Limits and not built

- **Not a git mirror.** No submodule sync, auto merge/rebase, backup refs, commit rewriting,
  foreign-commit policing or prune discovery; `bring` writes one review ref you integrate yourself.
- **Not a GitHub tool.** No remote `origin`, clone from GitHub, push, identity check, PR creation
  or agent forwarding; use your own git and GitHub from the laptop.
- **Not a platform or environment manager.** No TUI, dashboard, web UI, session manager,
  scheduler, fleet inventory, auto cleanup or reboot resilience; no toolchain installation,
  containers, devcontainers, file sync, rsync/sshfs, cloud provisioning, secrets or `.env` sync.
- **Not agent-specific.** No agent templates, plugin, DSH profile automation or agent-specific
  flags; no `--here` — a remote agent inside its worktree uses plain git.
- **Small API; one control machine.** `--json` only on `status`; `--apply` only on `setup` and
  `cleanup`; no `machines`, `worktree`, `pull`, `fetch`, `bootstrap`, `activate`, `deactivate`,
  `agent` or `push` verbs. State is per clone; the base moves only by `open --from`/`--base`.
  `run` is a non-login bash (its PATH excludes nvm/`~/.local/bin` unless already set): use
  absolute paths, or `enter --shell` (a login shell), for tools installed there.
- **Unverified surfaces.** A real `enter --agent` session, interactive TTY attach, auto-selection
  on a loaded host, remote homes with spaces, macOS remotes, DSH Execution Host and remote skill
  discovery still need a recorded smoke; [docs/smoke.md](docs/smoke.md) lists what ran. An
  ordered (non-atomic) base push fallback for old git is implemented and reported but not
  exercised against an old remote; a worktree broken between `send`'s precheck and merge is not
  directly simulated.

## Why not X

| Tool | What it is | When to use it instead |
| --- | --- | --- |
| [hermes-setu](https://pypi.org/project/hermes-setu/) | Closest prior art: mirrors a local worktree to a remote tree with rich backup/merge semantics | You want a local worktree plus rich git mirroring; `remotree` starts from a branch (a full disk still works), syncs ff-only, and adds active state, aliases, entry and cleanup gates. |
| [abhi-arya1/wt](https://github.com/abhi-arya1/wt) | Bare mirror + worktrees + tmux on a remote, agent skill | You already use Bun and your box can reach your git remote (deploy key/forwarding); `remotree` has no runtime and seeds directly from the laptop. |
| [herdr](https://github.com/herdrdev/herdr), [kwt](https://github.com/kenn-io/kwt), [canopy](https://github.com/avinashjoshi/canopy) | Terminal/session runtimes and TUIs with worktrees across machines | You want a TUI/dashboard, session restore and status; `remotree` is not a terminal and runs inside them via `ssh <id>`. |
| [Emdash](https://github.com/generalaction/emdash) | Desktop workbench for parallel agents in worktrees, local or over SSH/SFTP | You want a polished GUI with diff/PR/CI; `remotree` is a small agent-first CLI/skill. |
| [session-forge](https://pypi.org/project/session-forge/), [offload](https://github.com/srawlin/offload), [branchbox](https://github.com/branchbox/branchbox), [offbox](https://github.com/o-avdieiev/offbox) | Multi-repo features; command offload; container stacks; cloud-VM Docker + Mutagen sync | You need fan-out, a command proxy, isolation or provisioning — each solves a different problem; use them for that problem. |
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
changes in [CHANGELOG.md](CHANGELOG.md).

## License

[MIT](LICENSE) © 2027 minhlucvan. No CLA.
