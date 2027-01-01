# Security

`remotree` runs local commands, writes to `~/.ssh/config` and `~/.config/remotree/ssh_config`
when you ask it to, and sends one generated `bash -s` script over SSH to a machine whose address
you put in `.env`. Remote writes should stay inside `REMOTREE_ROOT` (default `~/.remotree`), and
the tool should never print or sync the contents of `.env`. A bug in any of those is worth
reporting.

## Reporting privately

Please use GitHub's private vulnerability reporting on this repository (the **Security** tab →
**Report a vulnerability**). Do not open a public issue for a vulnerability, and do not include
exploit details in a pull request.

Include, as far as you can:

- the `remotree` version or commit, your OS, and the remote OS/shell;
- what you expected versus what happened, with the smallest reproduction you can manage;
- the impact: leaked address/secret, command injection, write or delete outside `REMOTREE_ROOT`,
  alias/config overwrite, or a safety gate that did not hold;
- whether cleanup, `send`/`bring`, `enter`/`run`, or `setup` is involved.

## Keep private values out of reports

Never paste private keys, tokens, `.env` file contents, real hostnames or addresses, real
machine IDs, host-key fingerprints, or screenshots containing them. Reproduce with invented
values such as `dev-1` and `owner@dev-1.example.invalid`, and redact logs.

If you think a key or token was exposed, rotate it first; reporting the tool bug can come after.

## Scope

In scope: command construction and quoting (`run` argv, branch and repo-name validation, remote
`bash -s` scripts), path containment and symlink handling in `cleanup`, `.env` leakage through
output, argv or JSON, `setup`'s SSH config backup/`Include` handling, and any case where a
documented safety gate does not hold.

Out of scope: the security of the remote machine itself or other accounts on a shared box,
host-key trust decisions (host keys must already be known; `BatchMode=yes` never accepts a new
one), credentials or permissions of the agent command you configure, and the security posture of
git, SSH, tmux or the remote OS.

## What to expect

No bug bounty. Reports are read and answered on a best-effort basis. Confirmed issues are fixed
in a release and noted in [CHANGELOG.md](CHANGELOG.md); coordinated disclosure is appreciated.
