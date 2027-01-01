#!/usr/bin/env python3
"""A tiny fake tmux for remotree tests: records sessions in a JSON state file.

Supports only what remotree's remote scripts use: -V, list-sessions,
has-session, new-session -d -s NAME -c DIR CMD, kill-session -t =NAME, and
attach. No real terminal is involved.
"""

import json
import os
import sys


def _state_path():
    return os.environ.get("FAKE_TMUX_STATE")


def _load():
    path = _state_path()
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(state):
    path = _state_path()
    if not path:
        return
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(state, handle, sort_keys=True, indent=2)
    os.replace(tmp, path)


def _log(entry):
    path = os.environ.get("FAKE_TMUX_LOG")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, sort_keys=True) + "\n")
    except OSError:
        pass


def _target(name):
    return name[1:] if name.startswith("=") else name


def main(argv):
    _log({"argv": argv})
    if argv[:1] == ["-V"]:
        sys.stdout.write("tmux 3.4-fake\n")
        return 0
    name = None
    cwd = None
    target = None
    command = None
    rest = []
    if not argv:
        return 1
    command = argv[0]
    if command.startswith("-"):
        sys.stderr.write("fake tmux: options before the command are not supported\n")
        return 1
    index = 1
    while index < len(argv):
        arg = argv[index]
        if arg in ("-s", "-c", "-t", "-F", "-x", "-y", "-n", "-e", "-f", "-L", "-S", "-T"):
            value = argv[index + 1] if index + 1 < len(argv) else ""
            if arg == "-s":
                name = value
            elif arg == "-c":
                cwd = value
            elif arg == "-t":
                target = value
            index += 2
            continue
        if arg.startswith("-"):
            index += 1
            continue
        rest = argv[index:]
        break
    state = _load()
    if command is None:
        sys.stderr.write("fake tmux: no command\n")
        return 1
    if command == "list-sessions":
        if not state:
            sys.stderr.write("no server running on /tmp/tmux-fake/default\n")
            return 1
        for key in sorted(state):
            sys.stdout.write(key + "\n")
        return 0
    if command == "has-session":
        key = _target(target or "")
        return 0 if key in state else 1
    if command == "new-session":
        key = name or "0"
        if not key:
            return 1
        if key in state:
            if "-A" in argv:
                return 0
            sys.stderr.write("duplicate session: %s\n" % key)
            return 1
        state[key] = {"cwd": cwd, "command": " ".join(rest) if rest else None}
        _save(state)
        return 0
    if command == "kill-session":
        key = _target(target or "")
        if key in state:
            del state[key]
            _save(state)
            return 0
        sys.stderr.write("can't find session: %s\n" % key)
        return 1
    if command in ("attach", "attach-session"):
        return 0
    sys.stderr.write("fake tmux: unsupported command %s\n" % command)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
