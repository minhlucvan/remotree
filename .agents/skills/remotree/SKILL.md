---
name: remotree
description: Use when a branch should be built, tested or worked on in a remote SSH machine instead of this laptop — open a remote worktree for a branch, run commands there, start an agent session, send local commits to it, bring remote commits back for review, or retire a temporary box. Agent-agnostic (Claude Code, DSH, Codex, human shell); requires the `remotree` CLI on the control machine.
---

# Remote worktrees with remotree

`remotree` hands a branch to any SSH box through direct git over SSH. The remote keeps a bare
repo and one worktree per branch; the laptop stays the control, review and approval machine.
Remote needs only `sshd`, `git` and `bash` (`tmux` only for `enter`); laptop needs only
`python3`, `git` and `ssh`. Run `remotree --help`: the installed CLI is the authority if it
disagrees with this skill.

## Hard rules

- Run `remotree` from the control machine (the clone with `.env`), not from the remote.
- **One writer per branch.** Do not let two sessions or agents write the same branch at once.
- Never force-push, delete branches, `git clean -fdx`, `git reset --hard`, or force-remove a
  worktree. `remotree` refuses these; do not work around a refusal.
- `.env` is local only: never commit it, print addresses, or sync it. Use invented `.invalid`
  examples in anything that may be committed.
- **Ask the owner before `cleanup --discard-dirty` or `cleanup ... --remove-repo`.** Either can
  destroy remote commits or uncommitted work that never came back; run `bring` first when in
  doubt.
- No agent-specific flags: `REMOTREE_AGENT` or `--agent <cmd>` is just the command to run.
  Credentials and permissions on the remote belong to the owner and are never synced by the tool.
- Use only flags shown by `remotree --help`. There is no GitHub push, toolchain install or
  remote Python/daemon to ask for.
- On a non-TTY, `enter` does not attach: it ensures the tmux session and prints the attach
  command (always using `ssh -t <id>`; if the alias is not ready it says to run `setup --apply`).
  Report that command; never claim you are attached when you are not.
- Auto-selection probes each machine briefly. On a busy or slow host the probe can time out;
  pass `-m <id>` (from the `.env` list) instead of guessing or retrying in a loop.

## Workspace (active state)

- A workspace is a branch: remote worktree `~/.remotree/worktrees/<repo>/<branch>` by default.
- `open` selects one and writes repo-scoped active state shared by every shell and agent session
  in this clone. With an active workspace, omit machine and branch for `run`, `send`, `bring`,
  `enter` and `close`.
- Explicit `-m <id>` or `[branch]` overrides; with no active workspace, workspace commands need a
  branch (the error says to `open` first). `cleanup` uses `-m` or the active machine, never auto-probes.
- If the active machine was removed from `.env`, `open`/`send`/`bring`/`enter`/`run` refuse unless
  you pass `-m <id>`; do not assume a silent fallback. Only `status` warns and falls back.

## Daily loop

1. `remotree status` — read-only: machines, active workspace, remote readiness and disk; check first.
2. `remotree open <branch> --from <ref>` — select the branch; seeds or updates the base with
   `--from` (first use: current local branch; later: local `<base>` unless overridden), then
   creates or attaches the worktree. Idempotent; never resets an existing worktree. A workspace
   cannot be the base branch: `open main` is refused unless `--base` names another base.
3. `remotree run -- <argv...>` — run a build/test command in the workspace; optional
   `--timeout N`. Explicit argv only, no shell interpolation. `run` is a non-login bash: tools on
   a login-only PATH (`~/.local/bin`, nvm) need absolute paths or `enter`. It applies the same
   root/symlink/worktree guards as `enter`; Ctrl-C exits 130 and may leave the remote command
   running.
4. `remotree enter --agent <cmd>` or `--shell` — shell or agent in tmux; `--print` forces the
   non-hanging print form.
5. `remotree send [--ref <ref>]` — local commits to the remote worktree. Fast-forward only;
   refuses a dirty or in-progress remote tree; never writes the remote branch ref directly.
6. `remotree bring [branch]` — remote branch to local `refs/remotes/remotree/<machine>/<branch>`.
   It uses `--no-tags` and never merges or checks out; review with `git log`/`git show`, then
   integrate yourself.
7. `remotree close --stop` — leave the workspace; worktree and branch stay on the remote.

## Setup and teardown

- One-time, local only: `remotree setup --apply` writes `~/.config/remotree/ssh_config` plus a
  top-level `Include` in `~/.ssh/config`, so `ssh <id>` works for humans and tools that discover
  concrete `Host` aliases. Preview without `--apply`; that integration is not verified end to end here.
- Retire a temporary machine only on the owner's word, after bringing back anything worth
  keeping: `remotree cleanup -m <id> --apply --remove-repo`. Preview first without `--apply`;
  dirty, ignored-file (`.env`, caches) or broken worktrees need `--discard-dirty --apply`; locked
  ones always block; `--remove-repo` takes no branch and only runs after worktrees are gone.
  Unmanaged bare repos are never adopted or removed.
- When anything is unclear, stop and report: machine, branch, what ran, exit codes, SHAs, and
  what you did not do.
