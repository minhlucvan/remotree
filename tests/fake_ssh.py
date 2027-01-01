#!/usr/bin/env python3
"""A fake ssh for remotree tests: executes remote bash scripts locally.

Only used by tests. It never opens a network connection. `-G` resolves a
minimal OpenSSH config under the test HOME; git transport commands and
`bash -s` scripts run against a temporary "remote" HOME with real git.
"""

import fnmatch
import getpass
import glob
import json
import os
import shlex
import shutil
import subprocess
import sys

_VALUE_OPTS = {"-o", "-F", "-l", "-p", "-i", "-J", "-L", "-R", "-D", "-W", "-w", "-E",
               "-b", "-c", "-m", "-O", "-Q", "-S", "-e", "-I"}
_FLAG_OPTS = {"-t", "-tt", "-T", "-q", "-v", "-4", "-6", "-A", "-a", "-X", "-x", "-C",
              "-N", "-f", "-n", "-s", "-Y", "-K", "-k"}


def _log(entry):
    path = os.environ.get("FAKE_SSH_LOG")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, sort_keys=True) + "\n")
    except OSError:
        pass


def _local_user():
    try:
        import pwd
        return pwd.getpwuid(os.getuid()).pw_name
    except Exception:
        try:
            return getpass.getuser()
        except Exception:
            return "user"


def _parse(argv):
    config_only = False
    tty = False
    target = None
    rest = []
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == "--":
            index += 1
            break
        if arg == "-G":
            config_only = True
            index += 1
            continue
        if arg in ("-t", "-tt"):
            tty = True
            index += 1
            continue
        if arg in _FLAG_OPTS:
            index += 1
            continue
        if arg in _VALUE_OPTS:
            index += 2
            continue
        if arg.startswith("-o") and len(arg) > 2:
            index += 1
            continue
        if arg.startswith("-"):
            index += 1
            continue
        target = arg
        index += 1
        break
    rest = argv[index:]
    return config_only, tty, target, rest


def _host_matches(patterns, name):
    positive = False
    for raw in patterns:
        negated = raw.startswith("!")
        pattern = raw[1:] if negated else raw
        if fnmatch.fnmatchcase(name, pattern):
            if negated:
                return False
            positive = True
    return positive


def _config_tokens(line):
    try:
        tokens = shlex.split(line, comments=True)
    except ValueError:
        tokens = line.split()
    if not tokens:
        return []
    first = tokens[0]
    if "=" in first and not first.startswith("="):
        key, value = first.split("=", 1)
        tokens = ([key, value] if value else [key]) + tokens[1:]
    elif len(tokens) >= 2 and tokens[1] == "=":
        tokens = [tokens[0]] + tokens[2:]
    return tokens


def _include_paths(token, home):
    text = token.strip().strip('"')
    if not text:
        return []
    if text == "~":
        base = home
    elif text.startswith("~/"):
        base = os.path.join(home, text[2:])
    elif text.startswith("/"):
        base = text
    else:
        base = os.path.join(home, text)
    if any(ch in text for ch in "*?["):
        return glob.glob(base)
    return [base]


def _resolve_config(target):
    home = os.environ.get("HOME", os.path.expanduser("~"))
    hostname = [None]
    user = [None]
    port = [None]
    proxyjump = [None]
    proxycommand = [None]

    def parse(path, depth):
        if depth > 8:
            return
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                lines = handle.read().splitlines()
        except OSError:
            return
        in_host = False
        matches = False
        for raw in lines:
            stripped = raw.strip()
            if not stripped or stripped.startswith("#"):
                continue
            tokens = _config_tokens(stripped)
            if not tokens:
                continue
            keyword = tokens[0].lower()
            if keyword == "host":
                in_host = True
                matches = _host_matches(tokens[1:], target)
                continue
            if keyword == "match":
                in_host = False
                matches = False
                continue
            if keyword == "include":
                for token in tokens[1:]:
                    for path2 in _include_paths(token, home):
                        parse(path2, depth + 1)
                continue
            if not in_host or not matches or len(tokens) < 2:
                continue
            if keyword == "hostname" and hostname[0] is None:
                hostname[0] = tokens[1]
            elif keyword == "user" and user[0] is None:
                user[0] = tokens[1]
            elif keyword == "port" and port[0] is None:
                port[0] = tokens[1]
            elif keyword == "proxyjump" and proxyjump[0] is None:
                proxyjump[0] = tokens[1]
            elif keyword == "proxycommand" and proxycommand[0] is None:
                proxycommand[0] = tokens[1]

    parse(os.path.join(home, ".ssh", "config"), 0)
    return hostname[0] or target, user[0] or _local_user(), port[0], proxyjump[0], proxycommand[0]


def _remote_home_for(target, host):
    homes = {}
    raw = os.environ.get("FAKE_REMOTE_HOMES")
    if raw:
        try:
            homes = json.loads(raw)
        except ValueError:
            homes = {}
    for key in (target, host, host.split(".")[0]):
        if key in homes:
            return homes[key]
    return os.environ.get("FAKE_REMOTE_HOME") or os.path.expanduser("~")


def _remote_env(remote_home):
    """Approximate a real sshd environment: only basic vars and test plumbing.

    Arbitrary local variables (for example an application secret or a FORWARD_ME
    marker) are not inherited by the "remote" command, just as with real SSH.
    """
    env = {}
    for key in ("PATH", "LANG", "LC_ALL", "TMPDIR", "TERM", "USER", "LOGNAME", "SHELL", "TZ"):
        if key in os.environ:
            env[key] = os.environ[key]
    for key, value in os.environ.items():
        if key.startswith("FAKE_"):
            env[key] = value
    env["HOME"] = remote_home
    return env


def main(argv):
    config_only, tty, target, rest = _parse(argv)
    if target is None:
        sys.stderr.write("fake ssh: no target\n")
        return 255
    host = target.split("@", 1)[-1]
    if config_only:
        _log({"kind": "config", "argv": argv, "target": target})
        hostname, user, port, proxyjump, proxycommand = _resolve_config(target)
        sys.stdout.write("hostname %s\nuser %s\nport %s\n" % (hostname, user, port or "22"))
        if proxyjump is not None:
            sys.stdout.write("proxyjump %s\n" % proxyjump)
        if proxycommand is not None:
            sys.stdout.write("proxycommand %s\n" % proxycommand)
        return 0
    unreachable = [token for token in os.environ.get("FAKE_UNREACHABLE", "").split(",") if token]
    if any(token in (target, host, host.split(".")[0]) for token in unreachable):
        _log({"kind": "unreachable", "argv": argv, "target": target, "tty": tty})
        sys.stderr.write("ssh: connect to host %s port 22: Connection refused\n" % host)
        return 255
    remote_home = _remote_home_for(target, host)
    os.makedirs(remote_home, exist_ok=True)
    first = rest[0] if rest else ""
    if len(rest) == 1 and first == "true":
        _log({"kind": "probe", "argv": argv, "target": target})
        return 0
    if len(rest) == 2 and rest[0] == "bash" and rest[1] == "-s":
        data = sys.stdin.buffer.read()
        _log({"kind": "script", "argv": argv, "target": target, "tty": tty,
              "script": data.decode("utf-8", "replace")})
        env = _remote_env(remote_home)
        bash = "/bin/bash" if os.path.exists("/bin/bash") else (shutil.which("bash") or "bash")
        proc = subprocess.run([bash, "-s"], input=data, cwd=remote_home, env=env)
        return proc.returncode
    if first.startswith("git-upload-pack") or first.startswith("git-receive-pack"):
        command = " ".join(rest)
        _log({"kind": "git", "argv": argv, "target": target, "command": command, "tty": tty})
        env = _remote_env(remote_home)
        proc = subprocess.run(["/bin/sh", "-c", command], cwd=remote_home, env=env)
        return proc.returncode
    if first.startswith("tmux "):
        _log({"kind": "attach", "argv": argv, "target": target, "command": first, "tty": tty})
        return 0
    _log({"kind": "other", "argv": argv, "target": target, "command": " ".join(rest), "tty": tty})
    env = _remote_env(remote_home)
    proc = subprocess.run(["/bin/sh", "-c", " ".join(rest)] if rest else ["true"], cwd=remote_home, env=env)
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
