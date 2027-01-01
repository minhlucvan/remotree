# Real-machine smoke record

**1 January 2027 · remotree 0.1.0 · Ubuntu 24.04 remote, home directory containing `@`**

This records the first end-to-end run of `remotree` on a real machine. It is deliberately narrow;
the commands that were not run are listed at the end. Machine IDs, addresses, paths and SHAs are
replaced by placeholders. The smoke used a throwaway repository in a temporary directory and an
explicit `-m <id>` because the shared remote was busy with an unrelated build (load average about
25). The temporary local repository and the remote copies created for the smoke were removed at
the end.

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

## Unit tests at the time

```text
PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest discover -s tests -v
Ran 27 tests in 42.729s
OK
```

The suite uses a fake SSH/tmux backend, temp HOME and remote HOME (including `@` and spaces), and
real local git/bare repos; no network and no real SSH.
