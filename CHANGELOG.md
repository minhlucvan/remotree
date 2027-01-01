# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

Planned, not in 0.1.0: PyPI trusted-publishing release workflow, macOS remote verification,
tested DSH Execution Host / Claude remote flows, and answers to the open questions in
[docs/design.md](docs/design.md).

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

[Unreleased]: https://github.com/minhlucvan/remotree/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/minhlucvan/remotree/releases/tag/v0.1.0
