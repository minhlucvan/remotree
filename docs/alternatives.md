# Alternatives: where remotree fits, and when to use something else

`remotree` is a small answer to a narrow question: *how do I hand a branch — or just the current
local working tree — to any SSH box, run builds/tests and agents there, and keep my laptop as the
one control and review machine, without a daemon, a container, a remote runtime, or GitHub
credentials on the box?*

It has two modes. **`exec`** is local-first: the agent edits the local worktree as usual, the
working tree (uncommitted changes included) is snapshotted and run on a warm per-branch runner,
on one or several machines. **Remote workspaces** (`open`/`enter`/`send`/`bring`/`close`) keep a
persistent branch worktree on one machine for an agent that works entirely there.

This page compares it honestly with the neighbours. The research behind it was done on
1 January 2027 from each project's README, docs and package metadata. **No competitor was
installed or benchmarked**, and stars/activity move; treat them as context, not quality scores.
Remotree itself has a small, honest validation record — see the [design note](design.md).

## The short version

The space is crowded at the terminal/agent layer and thin at the branch-handoff layer.
Worktree-per-agent isolation, terminal multiplexing, desktop workbenches, containers and
first-party agent remote sessions all exist and are better at their jobs than a 1,000-line CLI
will ever be. What no shipped tool in this survey combined was all of:

1. one stdlib Python file, no daemon/TUI/container/runtime on either side;
2. direct git over SSH, seeding a bare repo on the remote **without GitHub credentials there**;
3. a local-first `exec` that snapshots the current worktree (uncommitted included, ignored and
   untracked secret-like files excluded) to a warm per-branch runner and streams the command's
   output — over plain SSH, to one machine or several at once, with no node service;
4. a generated `ssh <id>` alias for every machine, usable by humans and agent tooling;
5. one repo-scoped *active workspace* shared by every agent and shell session on the laptop;
6. refs-only `bring`, fast-forward-or-stop `send`, and cleanup that previews, refuses dirty
   trees, removes only its own state (including disposable `exec` runners) and can retire the
   exact repo with `--remove-repo`;
7. an agent-agnostic skill instead of a plugin or a specific agent's flags.

If your problem is one of the rows below rather than all seven, use that tool. `remotree` can sit
beside most of them: generated `ssh <id>` aliases make a remote worktree reachable from any of
these tools, and `remotree` does not own your terminal or your GitHub workflow.

## Closest neighbours: branch/tree handoff

| Tool | What it is | Use it instead when… | How `remotree` differs |
| --- | --- | --- | --- |
| [hermes-setu](https://pypi.org/project/hermes-setu/) (PyPI, Apache-2.0) | Python ≥3.11 CLI that mirrors **committed** state of a local worktree to a remote tree and syncs commits back; backup refs, submodules, merge on `pull`; no remote command execution (only an interactive `shell`) | You want an agent to work in a remote tree and commits to flow both ways, with submodule handling and backup/merge semantics | `remotree exec` sends the **uncommitted** local tree to a disposable warm runner and runs commands there, with no remote worktree to reconcile; `open`/`send`/`bring` starts from a branch (a full disk still works), syncs fast-forward-or-stop only, and writes one review ref on `bring`; no submodule sync or backup refs |
| [abhi-arya1/wt](https://github.com/abhi-arya1/wt) (Bun, MIT) | Small sandbox manager: bare mirror + worktrees on a remote, tmux sessions, agent `SKILL.md` | You already use Bun, your remote can reach your git remote (deploy key or agent forwarding), and you want sandboxes plus tmux in one tool | No Bun/Node required; the remote needs no git-host access — the laptop pushes the branch over SSH; `remotree` adds active workspace, generated aliases, preview cleanup and dirty/root gates |
| [kenn-io/kwt](https://github.com/kenn-io/kwt) (Go, Apache-2.0) | Workspace engine: worktrees and plain dirs, tmux/Herdr Core, agent hooks/status, session restore, JSON CLI, local daemon; `kwt ssh`/`kwt exec --on HOST` | You want a TUI/JSON workspace platform with session restore, hooks and advisory multi-machine inventory | `remotree` is not a terminal, has no daemon, and puts the binary on neither the remote nor the laptop; multi-machine sync there is advisory, whereas `send`/`bring` actually move refs |
| [avinashjoshi/canopy](https://github.com/avinashjoshi/canopy) (Rust, MIT) | Thin client over a server that owns state and tmux; remote mode copies a binary; agent panes, PR/issue pickers | You want paired panes, a TUI and agent hooks; you do not need git handoff between machines | No server or binary on the remote and no TUI; `remotree` transports branch refs, not terminals, and can be launched from inside canopy/herdr |
| [session-forge](https://pypi.org/project/session-forge/) (Python, Apache-2.0) | Host/repo/feature registry; `sf sync` fans out feature branches and worktrees across hosts; HAPI mobile handoff; typer/rich/PyYAML/pydantic | You need multi-repo "features" synced across hosts, or HAPI/mobile control | Single repo, single file, zero dependencies; `remotree` has aliases and repo-scoped active state but no feature fan-out, registry, mobile handoff or multi-repo orchestration |
| [srawlin/offload](https://github.com/srawlin/offload) (Go + node service, Apache-2.0) | Local-first **snapshot + remote exec** to a warm Linux node over HTTPS with token/TLS; private-index snapshot (uncommitted included, ignored and untracked secret-like excluded), incremental git bundles, warm workspaces, `--local` and automatic local fallback, remote-path rewriting, `--env`, Claude `PreToolUse` hook; single node, Linux nodes only | You want transparent command offload with automatic local fallback, a hook that rewrites agent commands, and a long-lived node service is acceptable | `remotree exec` covers the same local-first loop but over plain SSH with no node service, token or TLS, fans one snapshot out to several machines (`-m` repeated / `--all`), and is agent-agnostic (CLI + skill, no hook rewriting); its fallback is an explicit single-target `--fallback-local`, and it also offers remote-workspace mode for agents that work entirely on the box |

## Agent runtimes, desktops and first-party remote sessions

| Tool | What it is | Use it instead when… | How `remotree` differs |
| --- | --- | --- | --- |
| [herdrdev/herdr](https://github.com/herdrdev/herdr) (Rust, Apache-2.0) | "The runtime your coding agents live on": saved SSH machines, per-machine server, terminals, worktrees as workspaces, agent state badges, socket API | You want a persistent, multi-machine terminal/agent runtime with a TUI | `remotree` owns no terminals and no agent state, installs no server; it is not a git handoff tool's competitor — it is the branch/ref transport you can pair with herdr via `ssh <id>` |
| [generalaction/emdash](https://github.com/generalaction/emdash) (desktop app, Apache-2.0) | Polished desktop workbench: parallel agents in worktrees, local or remote over SSH/SFTP, diff/PR/CI/merge, OS keychain | You want a GUI and integrated review/PR workflow for agents on remote machines | `remotree` is a CLI plus skill, agent-agnostic, with direct no-GitHub-key seed and repo-scoped active state; remote projects over SFTP assume the code is already there |
| [dongho-jung/paw](https://github.com/dongho-jung/paw) (Go TUI, MIT) | Kanban-style parallel workers on a remote server via SSH/mosh, worktree per task, automatic commit/push/PR | You want a TUI Kanban on the remote host and automated finish/PR steps | `remotree` runs on the laptop, never auto-commits/pushes/opens PRs, and needs only sshd/git/bash on the box; no TUI or task board |
| [Claude Desktop SSH sessions](https://code.claude.com/docs/en/desktop-ssh) + [Claude Code worktrees](https://code.claude.com/docs/en/worktrees) (first-party, proprietary) | Desktop runs Claude Code on a remote machine over SSH; worktrees configurable; code must already exist there; no source sync | You use only Claude and already have the repo on the remote (or clone it yourself); you want the polished Desktop experience | Not Claude-only, no Desktop dependency; `remotree` seeds the repo directly from the laptop, generates aliases, keeps active state across agents, and works from a plain shell — it can prepare the folder Claude Desktop then opens |
| [DSH Execution Host](https://github.com/deepseek-ai/deepseek-harness/tree/master/packages/experimental/exec-host) (experimental DSH packages) | DSH discovers concrete local SSH `Host` aliases and runs tools on the remote; opens a remote folder as a workspace; no git sync, bootstrap or alias generation | You work inside DSH and want its tool calls to execute remotely; the repo is already on the machine | `remotree` adds repo/branch handoff, alias generation, `send`/`bring`, active state and cleanup for any agent. The alias layout is designed to be discoverable (`ssh-<id>`), but **this integration was not verified** by this project |

## Environments, containers and sync

| Tool | What it is | Use it instead when… | How `remotree` differs |
| --- | --- | --- | --- |
| [branchbox/branchbox](https://github.com/branchbox/branchbox) (Rust, MIT) | Feature worktrees plus a container/devcontainer stack (Compose identity, ports, DB, env) on the laptop | You need per-branch environment isolation and reproducible local stacks | `remotree` uses the remote machine's own toolchain and git as the only road; no containers, ports, databases or provisioning |
| [o-avdieiev/offbox](https://github.com/o-avdieiev/offbox) (Python ≥3.12 + uv, MIT) | One cloud VM per project; each worktree gets its own Docker daemon/volumes/ports; Mutagen two-way sync; OpenTofu provisioning | You want Docker stacks on a provisioned cloud VM and two-way file sync, and you accept a privileged trusted-project model | `remotree` adds no infrastructure, no Docker and no sync engine; the remote gets a bare repo plus worktrees over SSH (remote-workspace mode keeps uncommitted work local), and `exec` sends only a secret-filtered snapshot of the local tree to run one command |
| [loft-sh/devpod](https://github.com/loft-sh/devpod) / [Mutagen](https://github.com/mutagen-io/mutagen) / [VS Code Remote-SSH](https://code.visualstudio.com/docs/remote/ssh) | Mature general remote-dev stack: devcontainers, file sync, remote IDE | You want a full IDE/container environment and are happy to synchronise files | These isolate or mirror environments; `remotree` exists to hand a branch to a box without a GitHub key and without installing a runtime, and does not replace a devcontainer or IDE |

## Local-first remote execution: offload and `remotree exec`

[srawlin/offload](https://github.com/srawlin/offload) is the closest prior art for the `exec` mode,
and the two agree on the important part: the agent keeps editing locally, the working tree is
snapshotted through a private git index so the user's staging area is untouched, uncommitted
changes travel, ignored files and untracked secret-like files do not, and ignored build caches on
the remote stay warm. `remotree exec` borrows that shape and changes the transport and scope:

| Aspect | srawlin/offload | `remotree exec` |
| --- | --- | --- |
| Transport | HTTPS to a node service, token + TLS fingerprint | plain SSH, `git` and `bash`; no service, token, port or TLS |
| Machines | single node | `-m <id>` (repeatable) or `--all`, one snapshot fanned out in parallel |
| Snapshot | private index; committed snapshot whose parent is the last snapshot that node received; incremental git bundle | private index; one root snapshot commit per run (no history), pushed to the managed hub as `refs/remotree/snapshots/<sha>` |
| Remote workspace | warm workspaces per repo/agent, reflink clones | warm standalone clone per branch and machine (`~/.remotree/runners/<repo>/<branch>`); reset + `clean -fd`, so ignored caches persist |
| Locking | node pools workspaces per concurrent agent | lock per runner on that machine; another machine runs the same branch independently |
| Fallback | `mode: auto` runs locally when the node is unreachable; `--local` | explicit `--local`; opt-in `--fallback-local` for one remote target when it is unreachable or the snapshot push fails before the command starts, with a warning and the local command's exact code; fan-out, busy runners, timeouts and nonzero remote commands never fall back |
| Agent integration | Claude Code `PreToolUse` hook rewrites commands; native hooks for more agents on the roadmap | agent-agnostic CLI and skill: the agent runs `remotree exec -- <argv>` itself; no hook rewriting |
| Secrets | default `sync_exclude`; env vars not forwarded; `--env K=V` passes explicit variables | untracked secret-like paths excluded before hashing; env vars not forwarded by default; `--env KEY=VALUE` passes explicit command-only variables; files already in `HEAD` are included even if they look secret-like |
| Output paths | remote paths are rewritten to local paths | the canonical remote runner path is rewritten to the local worktree path in streamed stdout/stderr (line-buffered; own selection/snapshot/warning/summary lines untouched, remote stderr shares the rewriter, `--local`/fallback not rewritten; other remote paths unchanged) |
| Isolation | none per run; runs share the node's filesystem and CPUs | no per-run isolation either; runners are per branch/machine and locked, machines are separate |
| Platforms | Linux nodes only | remote-workspace Linux remote validated; `exec` real-machine coverage is the list in [smoke.md](smoke.md); macOS remotes untested; laptop macOS/Linux |
| Licence | Apache-2.0 | MIT |

Pick **offload** when you want a hook that makes an existing agent's commands remote automatically,
automatic local fallback, incremental bundles and warm reflink workspaces, and you are happy to
run a long-lived node service (or a hosted sandbox).
Pick **`remotree exec`** when you want the same local-first loop over machines you already SSH into,
with no service to install, secrets left out by default, and fan-out across several machines; or
when you also want the remote-workspace mode for work that should live on the box.

Also in the neighbourhood: [thegn](https://github.com/blakeashleyjr/thegn),
[switchyard](https://github.com/philontos/switchyard) and
[dsh-remote-agent](https://github.com/BeastyZ/dsh-remote-agent) assume an already-cloned remote
tree and add TUI/PTY/host layers; [lu0/git-worktree-wrapper](https://github.com/lu0/git-worktree-wrapper)
makes local worktrees pleasant and has no remote story.

## What `remotree` does not claim as new

Worktree-per-branch isolation, a bare mirror plus worktrees, tmux agent sessions, agent state
dashboards, terminal multiplexing across machines, git mirroring with backups, file sync,
command offload, containers/devcontainers, PR/review/merge automation and local worktree UX are
all done by others — often better. Snapshot-and-run-remotely in particular is not new: offload
already does it, with a warm node, agent hooks, explicit `--env`, fallback and path rewriting.
`remotree` intentionally duplicates none of
those whole systems. Its claim is the combination in "The short version" above — SSH-only
local-first `exec` across several machines plus the branch/workspace handoff — and nothing wider.

## Not tested here

- No competitor was installed, run or benchmarked. Findings come from READMEs, docs and package
  metadata read on 1 January 2027; star counts and `pushed_at` dates are proxies only.
- `srawlin/offload` was read from its repository README on 1 January 2027 (early preview): the
  snapshot, warm workspace, `--local` and single-node/Linux-only claims are its own. Its benchmark
  numbers are not repeated here and were not reproduced.
- `hermes-setu` was read from its PyPI project description (0.2.0) on 1 January 2027:
  committed-only transfer, submodule handling, backup refs and merge-on-pull are its own.
- `hermes-setu` and `session-forge` list no public repository at the time of reading, so their
  activity is judged only from PyPI metadata (one release each).
- Whether Claude Desktop SSH ever syncs repository content was not tested; its docs say source
  sync is not part of it and code must already exist on the remote.
- DSH Execution Host is experimental and was not tested with `remotree` aliases, `enter`, or a
  linked worktree. The `Include`/`Host` layout is a compatibility bet, not a tested promise.
- Links point at the projects' pages as read on 1 January 2027; they may move.
