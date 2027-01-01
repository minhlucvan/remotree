# Real-machine smoke record

**1 January 2027 · remotree 0.1.0 and 0.2.0 · Ubuntu 24.04 remote, home directory containing `@`**

This records the end-to-end runs of `remotree` on a real machine: v0.1.0 remote workspaces
(first section), the first v0.2.0 local-first `exec` smoke (second section), and the second
v0.2.0 smoke covering output path rewriting, `--env` and `--fallback-local` (third section).
Each is deliberately narrow; the commands that were not run are listed in its own section.
Machine IDs, addresses, paths and SHAs are replaced by placeholders. All smokes used a throwaway
repository in a temporary directory and an explicit `-m <id>` because the shared remote was busy
with an unrelated build (load average about 25 in the v0.1 run). The v0.1 local temporary
repository and remote copies were removed at the end; the v0.2 smokes used throwaway local
repositories and `cleanup` removed their remote copies.

## Environment

- Laptop: macOS; `python3`, `git`, `ssh`.
- Remote: Ubuntu 24.04, `git 2.43.0`, `tmux 3.4`, about 52 GiB free, home directory containing `@`.
- A `Host <id>` alias with the same host and user already existed from an earlier tool. The first
  `setup` preview treated that same-value alias as a conflict; the check was corrected so only a
  different hostname or user is a conflict. The re-run below is after that fix.
- No Python, daemon, container or agent runtime was installed on the remote for the smoke.

## Steps and results

| Step | Command | Result |
| --- | --- | --- |
| Alias preview | `remotree setup` | Showed the machine as configured; planned the managed ssh_config, the top-level `Include`, and a one-time backup; wrote nothing. |
| Alias apply | `remotree setup --apply` | Wrote `~/.config/remotree/ssh_config` and the `Include`, made the backup, and verified the alias. `ssh <id>` and `ssh -G <id>` showed the expected host/user and keepalive 30/4. |
| Read-only status | `remotree status -m <id>` | ssh ok, git 2.43.0, tmux 3.4, about 52 GiB free, repo missing (not created yet). |
| Open / seed | `remotree open feat --from main -m <id>` | Created `~/.remotree/worktrees/<repo>/feat` from the pushed base; wrote `.git/remotree/active.json`. |
| Run | `remotree run -m <id> -- git log --oneline -1` | Printed the initial commit from the remote worktree. |
| Enter (non-TTY) | `remotree enter -m <id> --print` | Created the tmux session `remotree-<repo>-<id>-feat` and printed the exact `ssh -t ... tmux attach -t =...` command; did not hang. |
| Send | local commit, then `remotree send -m <id>` | Pushed the local commit to `refs/remotes/origin/feat` and fast-forwarded the remote worktree; `run -- git log` showed the new commit. |
| Remote commit | `remotree run -m <id> -- git ... commit --allow-empty -m "..."` | First attempt was rejected by a global git hook on the remote that required a repo-local allowed email list. After `git config user.allowedemails ...` in the remote worktree, the commit succeeded. This is the remote's hook, not a remotree rule; remotree copies the local `user.name`/`user.email` only. |
| Bring | `remotree bring -m <id>` | Fetched the remote branch to local `refs/remotes/remotree/<id>/feat`; reported old and new SHA; no local branch was merged, reset or checked out. |
| Close | `remotree close --stop` | Cleared the active state and killed only the exact tmux session; worktree and branch stayed. |
| Cleanup preview | `remotree cleanup -m <id> --remove-repo` | Planned the worktree removal, prune, empty-dir removal and bare-repo removal; changed nothing. |
| Cleanup apply | `remotree cleanup -m <id> --apply --remove-repo` | Removed the clean worktree, pruned metadata, removed empty directories and the bare repo. `~/.remotree` was left empty; the pre-existing tmux session of another project was untouched. |

The local active state was already empty after `close`, so `cleanup` had nothing to clear. The
remote `~/.remotree` directory remained as an empty directory, as designed.

## Second smoke after the review fixes

After the independent review and its fixes (27 tests), a second throwaway repo was run through the
main loop on the same box with the final code:

```text
setup --apply
open feat --from main -m <id>
run -m <id> -- git log --oneline -1
send -m <id>                         # local commit, fast-forwarded remote worktree
run -m <id> -- git ... commit ...    # remote commit (after the box's allowed-email config)
bring -m <id>                        # local review ref created
close --stop                         # no tmux session was running; state cleared
cleanup -m <id> --apply --remove-repo
```

All steps succeeded; `cleanup` reported `local state: no active state` and removed the worktree,
empty directories and bare repo. `enter --print` was exercised in the first smoke; the second did
not start a tmux shell. The remote was still shared with an unrelated build (load varied, roughly
10–25), so every command used `-m <id>`.

## Not exercised on the real machine

- **Auto-selection under load.** The default machine probe uses a 15-second budget. The shared box
  was running an unrelated build at load average about 25, and the probe timed out, so the smoke
  used `-m <id>`. With the box quiet, manual `ssh ... true` probes and `ssh -G` succeeded. The
  automatic fallback path is unit-tested with the fake SSH backend only. On a heavily loaded or
  slow host, pass `-m <id>` (or retry when it is quieter).
- **Interactive `enter` on a TTY** and a real `enter --agent <cmd>` session. The non-TTY/`--print`
  path was exercised; no agent was started.
- **`--timeout`** (unit-tested only), nested branch paths, a remote home containing spaces
  (unit-tested; the real home contained `@`), macOS remotes, non-standard ports/`ProxyJump` (use
  your own SSH config), and DSH Execution Host or Claude Code integration. Generated `Host <id>`
  aliases are the compatibility surface; that integration was not exercised end to end.
- **GitHub push and agent forwarding** — not part of v0.1.
- **A full project verify** of the predecessor tool never completed (the first run failed on an
  optional native binding installed under the wrong Node; the second was stopped to spare the
  shared box). This is background to the cut, not a remotree claim.

## v0.2.0 `exec` smoke: local-first snapshot and runners

**1 January 2027 · remotree 0.2.0 · Ubuntu 24.04 remote, home directory containing `@`**

This is the real-machine run for local-first `exec`. The box was busy with an unrelated build, so
explicit `-m <id>` was used throughout. The smoke only used `exec` and then `cleanup`; no
`open`/`enter`/`run`/`send`/`bring` workspace was created. The remote had no project toolchain or
dependencies set up, and no real project build or test was run: the commands were small `sh -c`
probes that reported the runner directory and which files were present. The local side was a
throwaway repository with a `.env` machine list, one tracked file (`README`), an ignored `target/`
cache and secrets.

Local state before the first `exec`: `README` modified but uncommitted; untracked `new.txt`;
untracked secret-like `.envrc`; ignored `target/cache.txt` and `key.pem`; `.env` held the machine
list (gitignored). No commit was made at any point in this smoke.

| Step | Command | Result |
| --- | --- | --- |
| First snapshot + run | `remotree exec -m <id> -- sh -c '...'` | stderr showed `machine: <id> (source: explicit)`, `snapshot: <sha> (runner main)`, and `remotree: warning: excluded 1 untracked secret-like path(s) from the snapshot; tracked files are included`. The command ran in `~/.remotree/runners/<repo>/main`. The remote saw the uncommitted `README` change and `new.txt`; `target/cache.txt`, `.env`, `.envrc` and `key.pem` were absent. Local `git status` was unchanged (`M README`, `?? .envrc`, `?? new.txt`). Exit 0. |
| Seed an ignored cache in the runner | `remotree exec -m <id> -- sh -c 'mkdir -p target; echo warm-cache > target/cache.txt'` | Created an ignored file in the runner through `exec`; exit 0. |
| Second snapshot + run | local edits: `README` changed again, `new.txt` deleted, `second.txt` added; then `remotree exec -m <id> -- sh -c '...'` | The remote saw the new `README` line and `second.txt`, and the old `new.txt` was gone; the runner's `target/cache.txt` still held `warm-cache`, and `.envrc` was still absent. Exit 0. |
| Local fallback | `remotree exec --local -- sh -c '...'` | Ran locally and propagated exit 0. |
| Fan-out formatting, one configured machine | `remotree exec --all -- sh -c 'echo all-ok $(basename $(pwd))'` | Printed `[<id>] all-ok main` and `summary:` / `  <id>: exit 0`; overall exit 0. |
| Cleanup preview | `remotree cleanup -m <id> --remove-repo` | Preview listed the runner as a disposable cache (`remove runner ~/.remotree/runners/<repo>/main (disposable cache; ignored build caches are lost)`) and the bare hub; changed nothing. |
| Cleanup apply | `remotree cleanup -m <id> --apply --remove-repo` | Removed the runner (and its ignored cache), empty runner/lock parent directories and the bare repo. Remote `~/.remotree` was empty; a pre-existing tmux session for another project was untouched. |

Local `git status` was unchanged by the snapshot (the real smoke checked that). Index, branch and
`HEAD` invariance, the snapshot message, the root-commit property and temp-index cleanup are
unit-tested; the real smoke did not independently inspect them beyond `git status`.

### Added after this smoke

After this smoke, `exec` gained three features that were not in the build exercised above:
repeatable `--env KEY=VALUE`, `--fallback-local`, and command-output path rewriting (the remote
runner absolute path becomes the local worktree path, line-buffered). They are covered by the
unit tests and by the second real-machine smoke below. The note below about output being
streamed as-is describes the build at first-smoke time, not 0.2.0 as released.

### Not exercised for `exec` on the real machine

- **Multi-machine fan-out.** `--all` ran against one configured machine, so the `[<id>]` prefix,
  the `summary:` line and overall exit 0 were exercised, but two or more machines, and a fan-out
  with a failing, timed-out or unreachable target returning overall 1, were unit-tested only.
  Multiple `-m` targets and duplicate-`-m` dedup were not exercised on real machines.
- **Busy-lock refusal, `--timeout` (remote and `--local`), Ctrl-C, a nonzero remote command**
  (single-target exact-code passthrough and the stderr message) and `--local` with a nonzero code
  or signal were unit-tested only; the `--local` probe exited 0. With one configured machine,
  `--all` is still fan-out format; a failing target's overall exit 1 was not run real-machine.
- **No real project build or test.** The remote had no project toolchain or dependencies set up;
  commands were small `sh -c` probes. Ignored-cache persistence was exercised with a
  `target/cache.txt` probe, not with a real `target/` or `node_modules/` build, and a first-time
  dependency install in the runner was not run.
- **Auto-selection** on a loaded host: the shared box was busy, so explicit `-m <id>` was used,
  as in the v0.1 smoke.
- **Submodules, Git LFS and remote-generated files.** Submodule content and LFS objects are not
  synced (by design); remote-generated files are not returned (not supported). At smoke time the
  command's output was streamed as-is; output path rewriting (see "Added after this smoke"),
  `--env` and `--fallback-local` were not exercised in this run.
- **Other modes.** `open`/`enter`/`run`/`send`/`bring` were not re-run in this smoke; the v0.1
  record above is their evidence. Remote workspaces were not combined with `exec` in this run
  (cleanup removed the bare hub entirely).

## v0.2.0 `exec` second smoke: path rewriting, `--env`, `--fallback-local`

**1 January 2027 · remotree 0.2.0 · same Ubuntu 24.04 remote (home containing `@`)**

After the three features above landed, a second short smoke ran on the same shared box, again
with explicit `-m <id>`. It used a throwaway local repository and added a second invented,
unreachable machine `dead-1` to `.env`; the connection attempt took about 5 seconds and did not
hang. The smoke used `exec` only; cleanup after it removed the runner, empty runner/lock parent
directories and the bare hub as before. Machine IDs, paths and values are placeholders.

| Step | Command | Result |
| --- | --- | --- |
| Output path rewriting | `remotree exec -m <id> -- sh -c 'pwd; echo "$PWD/README.md"; cat README.md'` | Printed the local worktree path (`<local-worktree>`) and `<local-worktree>/README.md`, then the local `README` content. No remote runner path appeared in the output. Exit 0. |
| `--env` remote | `remotree exec -m <id> --env SMOKE_VAR=remote-value -- sh -c 'echo ENV=$SMOKE_VAR; echo UNSET=${NOT_SET:-none}'` | Printed `ENV=remote-value` and `UNSET=none`: the explicit variable reached the command, an unset one was not forwarded. Exit 0. |
| `--env` local | `remotree exec --local --env SMOKE_VAR=local-value -- sh -c 'echo LOCAL_ENV=$SMOKE_VAR'` | Printed `LOCAL_ENV=local-value`. Exit 0. |
| `--fallback-local` | `remotree exec -m dead-1 --fallback-local -- sh -c 'echo FALLBACK_LOCAL_OK; pwd'` | Printed `remotree: warning: fallback-local: ssh to machine 'dead-1' failed: ...; running the command locally in the worktree instead`, then `FALLBACK_LOCAL_OK` and the local worktree path. Exit 0; the connection attempt took about 5 seconds rather than hanging. |
| Cleanup | cleanup after the smoke | Removed the runner, empty runner/lock parent directories and the bare repo as in the first smoke. |

### Not exercised in the second smoke

- **Multi-machine parallel fan-out** (two or more configured machines; unit-tested), a failing
  fan-out target's overall exit 1, busy-lock refusal, `--timeout` (remote and `--local`), Ctrl-C,
  a nonzero remote command on a real machine, and a real project build/test.
- **Path rewriting in fan-out.** The single-target rewrite was exercised; per-target rewriting
  with `[<id>]` prefixes is unit-tested only.
- **`--env` with special values** (empty, spaces, `=`, quotes, `$`, newlines, duplicate keys,
  invalid names) and a nonzero local command; simple values on remote and `--local` were
  exercised.
- **`--fallback-local` on a snapshot-push failure**, on no-reachable-selection, with a timeout,
  or with a nonzero local code; only an explicitly selected unreachable machine with exit 0 was
  exercised. Busy-runner/timeout/nonzero-command/fan-out non-fallback is unit-tested.
- **Auto-selection**, submodules/LFS, remote-generated files, and other modes
  (`open`/`enter`/`run`/`send`/`bring`) as in the first smoke; explicit `-m` was used throughout.

## Unit tests at the time (v0.1.0)

```text
PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest discover -s tests -v
Ran 27 tests in 42.729s
OK
```

The suite uses a fake SSH/tmux backend, temp HOME and remote HOME (including `@` and spaces), and
real local git/bare repos; no network and no real SSH.

## Unit tests at the time (v0.2.0)

```text
PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest discover -s tests -v
Ran 47 tests in 90.332s
OK
```

The suite has 27 tests for the v0.1 verbs and 20 for `exec` in `tests/test_exec.py`; it uses a
fake SSH/tmux backend, temp HOME and remote HOME (including `@` and spaces), and real local
git/bare repos; no network and no real SSH. `tests/fake_ssh.py` scrubs the remote environment to
mimic `sshd`, so "not forwarded by default" is tested rather than assumed.
