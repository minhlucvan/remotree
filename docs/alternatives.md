# Alternatives: where remotree fits, and when to use something else

`remotree` is a small answer to a narrow question: *how do I hand a branch to any SSH box, run
builds/tests and agents there, and keep my laptop as the one control and review machine — without
a daemon, a container, a remote runtime, or GitHub credentials on the box?*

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
3. a generated `ssh <id>` alias for every machine, usable by humans and agent tooling;
4. one repo-scoped *active workspace* shared by every agent and shell session on the laptop;
5. refs-only `bring`, fast-forward-or-stop `send`, and cleanup that previews, refuses dirty
   trees, removes only its own state and can retire the exact repo with `--remove-repo`;
6. an agent-agnostic skill instead of a plugin or a specific agent's flags.

If your problem is one of the rows below rather than all six, use that tool. `remotree` can sit
beside most of them: generated `ssh <id>` aliases make a remote worktree reachable from any of
these tools, and `remotree` does not own your terminal or your GitHub workflow.

## Closest neighbours: branch/tree handoff

| Tool | What it is | Use it instead when… | How `remotree` differs |
| --- | --- | --- | --- |
| [hermes-setu](https://pypi.org/project/hermes-setu/) (PyPI, Apache-2.0) | Python ≥3.11 CLI that mirrors a **local worktree** to a remote tree and syncs commits back; rich backup/merge/submodule semantics | You want a local worktree and a rich, merge-capable git mirror with backup refs; you do not need machine selection, aliases, an active workspace, session entry or teardown | `remotree` starts from a branch, not a local checkout, so it helps a full disk; sync is fast-forward-or-stop only; `bring` writes one review ref; `cleanup` previews and gates on dirtiness and its own paths |
| [abhi-arya1/wt](https://github.com/abhi-arya1/wt) (Bun, MIT) | Small sandbox manager: bare mirror + worktrees on a remote, tmux sessions, agent `SKILL.md` | You already use Bun, your remote can reach your git remote (deploy key or agent forwarding), and you want sandboxes plus tmux in one tool | No Bun/Node required; the remote needs no git-host access — the laptop pushes the branch over SSH; `remotree` adds active workspace, generated aliases, preview cleanup and dirty/root gates |
| [kenn-io/kwt](https://github.com/kenn-io/kwt) (Go, Apache-2.0) | Workspace engine: worktrees and plain dirs, tmux/Herdr Core, agent hooks/status, session restore, JSON CLI, local daemon; `kwt ssh`/`kwt exec --on HOST` | You want a TUI/JSON workspace platform with session restore, hooks and advisory multi-machine inventory | `remotree` is not a terminal, has no daemon, and puts the binary on neither the remote nor the laptop; multi-machine sync there is advisory, whereas `send`/`bring` actually move refs |
| [avinashjoshi/canopy](https://github.com/avinashjoshi/canopy) (Rust, MIT) | Thin client over a server that owns state and tmux; remote mode copies a binary; agent panes, PR/issue pickers | You want paired panes, a TUI and agent hooks; you do not need git handoff between machines | No server or binary on the remote and no TUI; `remotree` transports branch refs, not terminals, and can be launched from inside canopy/herdr |
| [session-forge](https://pypi.org/project/session-forge/) (Python, Apache-2.0) | Host/repo/feature registry; `sf sync` fans out feature branches and worktrees across hosts; HAPI mobile handoff; typer/rich/PyYAML/pydantic | You need multi-repo "features" synced across hosts, or HAPI/mobile control | Single repo, single file, zero dependencies; `remotree` has aliases and repo-scoped active state but no feature fan-out, registry, mobile handoff or multi-repo orchestration |
| [srawlin/offload](https://github.com/srawlin/offload) (Go + node service, Apache-2.0) | Offloads build/test **commands** to a warm node via a git-bundle snapshot over HTTPS; Claude `PreToolUse` hook rewrites commands; git and worktrees stay local | You want transparent command offload while your worktree stays local, and a long-lived service is acceptable | `remotree` moves the workspace itself and runs commands with `run`/`enter`; no HTTP service, token or TLS, no hook rewriting; uncommitted work does not travel |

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
| [o-avdieiev/offbox](https://github.com/o-avdieiev/offbox) (Python ≥3.12 + uv, MIT) | One cloud VM per project; each worktree gets its own Docker daemon/volumes/ports; Mutagen two-way sync; OpenTofu provisioning | You want Docker stacks on a provisioned cloud VM and two-way file sync, and you accept a privileged trusted-project model | `remotree` adds no infrastructure, no Docker and no sync engine; the remote gets a bare repo and worktrees over SSH, and uncommitted work never leaves the machine where it was made |
| [loft-sh/devpod](https://github.com/loft-sh/devpod) / [Mutagen](https://github.com/mutagen-io/mutagen) / [VS Code Remote-SSH](https://code.visualstudio.com/docs/remote/ssh) | Mature general remote-dev stack: devcontainers, file sync, remote IDE | You want a full IDE/container environment and are happy to synchronise files | These isolate or mirror environments; `remotree` exists to hand a branch to a box without a GitHub key and without installing a runtime, and does not replace a devcontainer or IDE |

Also in the neighbourhood: [thegn](https://github.com/blakeashleyjr/thegn),
[switchyard](https://github.com/philontos/switchyard) and
[dsh-remote-agent](https://github.com/BeastyZ/dsh-remote-agent) assume an already-cloned remote
tree and add TUI/PTY/host layers; [lu0/git-worktree-wrapper](https://github.com/lu0/git-worktree-wrapper)
makes local worktrees pleasant and has no remote story.

## What `remotree` does not claim as new

Worktree-per-branch isolation, a bare mirror plus worktrees, tmux agent sessions, agent state
dashboards, terminal multiplexing across machines, git mirroring with backups, file sync,
command offload, containers/devcontainers, PR/review/merge automation and local worktree UX are
all done by others — often better. `remotree` intentionally duplicates none of those. Its claim
is the combination in "The short version" above, and nothing wider.

## Not tested here

- No competitor was installed, run or benchmarked. Findings come from READMEs, docs and package
  metadata read on 1 January 2027; star counts and `pushed_at` dates are proxies only.
- `hermes-setu` and `session-forge` list no public repository at the time of reading, so their
  activity is judged only from PyPI metadata (one release each).
- Whether Claude Desktop SSH ever syncs repository content was not tested; its docs say source
  sync is not part of it and code must already exist on the remote.
- DSH Execution Host is experimental and was not tested with `remotree` aliases, `enter`, or a
  linked worktree. The `Include`/`Host` layout is a compatibility bet, not a tested promise.
- Links point at the projects' pages as read on 1 January 2027; they may move.
