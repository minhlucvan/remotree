#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""remotree - Git worktrees on any SSH box - no daemon, no containers, no runtime.
One control machine holds the repo, .env and active state; the remote owns a bare
repo plus one worktree per branch. Only sshd, git and bash are needed remotely
(tmux only for `enter`). See README.md.
"""
import sys
sys.dont_write_bytecode = True
import argparse
import datetime
import fnmatch
import getpass
import hashlib
import json
import math
import os
import re
import select
import shlex
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple
__version__ = "0.2.0"
# --- name-bearing constants (a rename touches this block and the docs) ---
PROG = "remotree"
ENV_PREFIX = "REMOTREE_"
DEFAULT_ROOT = "~/.remotree"
MANAGED_SSH_CONFIG = "~/.config/remotree/ssh_config"
USER_SSH_CONFIG = "~/.ssh/config"
SSH_BACKUP_SUFFIX = ".remotree.bak"
STATE_DIRNAME = "remotree"
STATE_FILENAME = "active.json"
WORKTREES_DIRNAME = "worktrees"
RUNNERS_DIRNAME = "runners"
LOCKS_DIRNAME = "locks"
RUNNER_MARKER = ".remotree-runner"
SNAPSHOT_REF_PREFIX = "refs/remotree/snapshots/"
REMOTE_SETUP_EXIT = 97  # remote exec setup failures, distinct from a command's own exit code
SESSION_PREFIX = "remotree-"
MAX_SESSION_NAME = 96
GIT_REFS_NAMESPACE = "remotree"
SEP = "\x1f"  # field separator inside remote record values
DEFAULT_MIN_FREE_GB = 2.0
SSH_OPTIONS = [ "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=4", ]
PROBE_OPTIONS = [ "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=5", ]
K_MACHINES = ENV_PREFIX + "MACHINES"
K_DEFAULT = ENV_PREFIX + "DEFAULT"
K_AGENT = ENV_PREFIX + "AGENT"
K_ROOT = ENV_PREFIX + "ROOT"
K_REPO_NAME = ENV_PREFIX + "REPO_NAME"
K_MIN_FREE_GB = ENV_PREFIX + "MIN_FREE_GB"
KNOWN_KEYS = (K_MACHINES, K_DEFAULT, K_AGENT, K_ROOT, K_REPO_NAME, K_MIN_FREE_GB)
ID_RE = re.compile(r"^[a-z][a-z0-9-]{1,31}$")
ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
USER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
REPO_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
# Untracked paths matching these are never snapshotted. Tracked files that match
# are already in the repository and stay included. Matching is on path segments
# (case-sensitive) so `certs/server.pem` and `deep/.ssh/id_rsa` are both excluded.
SNAPSHOT_SECRET_GLOBS = (".env", ".env.*", ".envrc", ".netrc", ".npmrc", "*.pem", "*.key", "id_rsa*", "*.p12", "*.pfx")
SNAPSHOT_SECRET_DIRS = (".ssh", ".aws")
# --- errors and output ---
class RemotreeError(Exception):
    def __init__(self, message: str, hint: Optional[str] = None, gate: str = "error", code: int = 1) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.gate = gate
        self.code = code
class UsageError(RemotreeError):
    def __init__(self, message: str, hint: Optional[str] = None, gate: str = "usage") -> None:
        super().__init__(message, hint=hint, gate=gate, code=2)
def out_line(text: str = "") -> None:
    sys.stdout.write(text + "\n")
    sys.stdout.flush()
def err_line(text: str) -> None:
    sys.stderr.write(text + "\n")
    sys.stderr.flush()
def format_error(exc: RemotreeError) -> str:
    lines = ["%s: error: [%s] %s" % (PROG, exc.gate, exc.message)]
    if exc.hint: lines.append("next: %s" % exc.hint)
    return "\n".join(lines)
def warn_line(text: str) -> None:
    err_line("%s: warning: %s" % (PROG, text))
def _emit_json(doc: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(doc, indent=2, sort_keys=False) + "\n")
    sys.stdout.flush()
# --- local process and git helpers (explicit argv only; shell=True is never used) ---
def _local_env(extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    env = os.environ.copy()
    env["LC_ALL"] = "C"
    env["GIT_TERMINAL_PROMPT"] = "0"
    if extra: env.update(extra)
    return env
def run_local(argv: Sequence[str], *, input_text: Optional[str] = None, cwd: Optional[str] = None, env: Optional[Dict[str, str]] = None, timeout: Optional[float] = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run( list(argv), input=input_text, cwd=cwd, env=env if env is not None else _local_env(), text=True, encoding="utf-8", errors="replace", stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, )
    except FileNotFoundError:
        raise RemotreeError( "`%s` was not found on PATH" % argv[0], hint="install %s (remotree needs python3, git and an OpenSSH client locally), then retry" % argv[0], gate="local tools", )
def git_local(args: Sequence[str], *, cwd: Optional[str] = None, check: bool = True, gate: str = "git", env: Optional[Dict[str, str]] = None) -> subprocess.CompletedProcess:
    proc = run_local(["git"] + list(args), cwd=cwd, env=env)
    if check and proc.returncode != 0:
        detail = _first_line(proc.stderr or proc.stdout) or ("exit %d" % proc.returncode)
        raise RemotreeError("git %s failed: %s" % (args[0] if args else "command", detail), hint="check the git error above and retry", gate=gate)
    return proc
def _first_line(text: Optional[str]) -> str:
    for line in (text or "").splitlines():
        line = line.strip()
        if line: return line
    return ""
def _short(sha: str) -> str:
    return sha[:7] if sha else "(none)"
def _repo_display(path: str) -> str:
    home = os.path.expanduser("~")
    return home_display(path, home)
# --- repository discovery ---
@dataclass
class Repo:
    toplevel: str
    common_dir: str
    main_root: str
def discover_repo() -> Repo:
    proc = run_local(["git", "rev-parse", "--show-toplevel", "--git-common-dir"])
    lines = [line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]
    if proc.returncode != 0 or len(lines) < 2: raise RemotreeError( "not inside a git work tree", hint="run `remotree` from the repository or a linked worktree (the repo root holds .env)", gate="repo", )
    toplevel = os.path.normpath(lines[0])
    common_path = lines[1]
    if not os.path.isabs(common_path): common_path = os.path.join(toplevel, common_path)
    common_dir = os.path.normpath(common_path)
    if os.path.basename(common_dir) == ".git": main_root = os.path.dirname(common_dir)
    else: main_root = toplevel
    return Repo(toplevel=toplevel, common_dir=common_dir, main_root=main_root)
def state_path(repo: Repo) -> str:
    return os.path.join(repo.common_dir, STATE_DIRNAME, STATE_FILENAME)
def state_display(repo: Repo) -> str:
    path = state_path(repo)
    try:
        rel = os.path.relpath(path, repo.main_root)
    except ValueError:
        return path
    if rel.startswith(".."): return path
    return rel
# --- configuration: .env at the main repo root, process environment overrides ---
@dataclass(frozen=True)
class Machine:
    id: str
    user: str
    host: str
    @property
    def address(self) -> str:
        return "%s@%s" % (self.user, self.host)
@dataclass
class Config:
    repo: Repo
    env_path: str
    env_present: bool
    env_gitignored: bool
    machines: List[Machine]
    default_id: Optional[str]
    agent: Optional[str]
    root_raw: str
    repo_key: str
    min_free_gb: float
    warnings: List[str] = field(default_factory=list)
    def machine(self, machine_id: str) -> Machine:
        for machine in self.machines:
            if machine.id == machine_id: return machine
        raise UsageError( "unknown machine %r; configured: %s" % (machine_id, ", ".join(m.id for m in self.machines)), hint="pass -m with a machine ID from REMOTREE_MACHINES, or add it to .env", gate="machine", )
    def has_machine(self, machine_id: str) -> bool:
        return any(m.id == machine_id for m in self.machines)
def _parse_dotenv(text: str) -> Tuple[Dict[str, str], List[str]]:
    values: Dict[str, str] = {}
    unknown: List[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"): continue
        if line.startswith("export "): line = line[len("export "):].lstrip()
        if "=" not in line: continue
        name, value = line.split("=", 1)
        name = name.strip()
        if not name.startswith(ENV_PREFIX): continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'): value = value[1:-1]
        else: value = re.split(r"\s+#", value, maxsplit=1)[0].rstrip()
        if name not in KNOWN_KEYS:
            unknown.append(name)
            continue
        values[name] = value
    return values, unknown
def _parse_machines(raw: str) -> List[Machine]:
    machines: List[Machine] = []
    seen = set()
    for index, piece in enumerate(raw.split(","), 1):
        entry = piece.strip()
        if not entry: raise RemotreeError( "REMOTREE_MACHINES has an empty entry at position %d" % index, hint="use comma-separated id=user@host entries, for example dev-1=owner@dev-1.example.invalid", gate="config", )
        if "=" not in entry: raise RemotreeError( "REMOTREE_MACHINES entry %d is not in id=user@host form" % index, hint="write e.g. dev-1=owner@dev-1.example.invalid (see .env.example)", gate="config", )
        machine_id, address = entry.split("=", 1)
        machine_id = machine_id.strip()
        address = address.strip()
        if not ID_RE.match(machine_id): raise RemotreeError( "REMOTREE_MACHINES entry %d has an invalid machine ID %r" % (index, machine_id), hint="IDs are 2-32 chars: a lowercase letter then lowercase letters, digits or '-', e.g. dev-1", gate="config", )
        if machine_id == "local" or machine_id.startswith("ssh-"): raise RemotreeError( "machine ID %r is reserved" % machine_id, hint="'local' and IDs starting with 'ssh-' are reserved; choose another ID such as dev-1", gate="config", )
        if machine_id in seen: raise RemotreeError( "duplicate machine ID %r in REMOTREE_MACHINES" % machine_id, hint="list each machine once in .env; remove the duplicate entry", gate="config", )
        if "@" not in address: raise RemotreeError( "machine %r address must be user@host" % machine_id, hint="write %s=owner@%s.example.invalid (an invented example)" % (machine_id, machine_id), gate="config", )
        user, host = address.split("@", 1)
        if not user or not host or not USER_RE.match(user) or not HOST_RE.match(host): raise RemotreeError( "machine %r has an invalid address" % machine_id, hint="use a plain user@host with no spaces, port, or extra '@'; put ports/ProxyJump in your own SSH config", gate="config", )
        seen.add(machine_id)
        machines.append(Machine(id=machine_id, user=user, host=host))
    if not machines: raise RemotreeError("REMOTREE_MACHINES lists no machines", hint="add at least one id=user@host entry to .env", gate="config")
    return machines
def _validate_root_raw(raw: str) -> str:
    raw = (raw or "").strip()
    def bad(message: str, hint: str) -> None:
        raise RemotreeError(message, hint=hint, gate="config")
    if not raw: bad("REMOTREE_ROOT is empty", "set REMOTREE_ROOT to a dedicated root such as ~/.remotree or /srv/remotree")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw): bad("REMOTREE_ROOT contains control characters", "use a normal path such as ~/.remotree")
    raw = raw.rstrip("/") or "/"
    if raw == "/": bad("REMOTREE_ROOT must not be /", "set REMOTREE_ROOT to a dedicated root such as ~/.remotree or /srv/remotree")
    if raw in ("~", "~."): bad("REMOTREE_ROOT must not be the remote home directory", "set REMOTREE_ROOT to ~/.remotree or /srv/remotree")
    if raw.startswith("~/"):
        rel = raw[2:]
        if not rel: bad("REMOTREE_ROOT must not be the remote home directory", "set REMOTREE_ROOT to ~/.remotree")
        is_abs = False
    elif raw.startswith("/"):
        rel = raw[1:]
        is_abs = True
    else: bad("REMOTREE_ROOT must start with ~/ or be an absolute path", "set REMOTREE_ROOT to ~/.remotree or /srv/remotree")
    segments = rel.split("/")
    if any(seg in ("", ".", "..") for seg in segments): bad("REMOTREE_ROOT contains an empty, '.' or '..' segment", "use a normal path such as ~/.remotree or /srv/remotree")
    if is_abs and len(segments) < 2: bad("REMOTREE_ROOT is too shallow: %r" % raw, "use ~/.remotree or at least two levels below /, such as /srv/remotree")
    return raw
def _sanitize_repo_key(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", name or "").strip(".-")
    cleaned = re.sub(r"-{2,}", "-", cleaned)
    if not cleaned: return "repo"
    if len(cleaned) > 64:
        digest = hashlib.sha256(name.encode("utf-8", "replace")).hexdigest()[:8]
        cleaned = cleaned[:55].rstrip(".-") + "-" + digest
    return cleaned
def _env_gitignore_warning(repo: Repo) -> Optional[str]:
    tracked_msg = (".env is tracked by git; run `git rm --cached .env`, add .env to .gitignore, and rotate " "any addresses or secrets it contained")
    ignored_msg = (".env is not gitignored; add `.env` to .gitignore (or your global excludes) so machine " "addresses are never committed")
    env_path = os.path.join(repo.main_root, ".env")
    if not os.path.exists(env_path): return None
    status = git_local(["status", "--porcelain", "--ignored=matching", "--", ".env"], cwd=repo.main_root, check=False)
    if status.returncode == 0:
        state = ((status.stdout or "").strip().splitlines() or [""])[0]
        if state.startswith("!!"): return None
        if state.startswith("??"): return ignored_msg
        if state: return tracked_msg
        tracked = git_local(["ls-files", "--error-unmatch", "--", ".env"], cwd=repo.main_root, check=False)
        return tracked_msg if tracked.returncode == 0 else None
    tracked = git_local(["ls-files", "--error-unmatch", "--", ".env"], cwd=repo.main_root, check=False)
    if tracked.returncode == 0: return tracked_msg
    ignored = git_local(["check-ignore", "-q", "--", ".env"], cwd=repo.main_root, check=False)
    return None if ignored.returncode == 0 else ignored_msg
def load_config(repo: Repo) -> Config:
    env_path = os.path.join(repo.main_root, ".env")
    env_present = os.path.isfile(env_path)
    values: Dict[str, str] = {}
    unknown: List[str] = []
    if env_present:
        try:
            with open(env_path, "r", encoding="utf-8", errors="replace") as handle: values, unknown = _parse_dotenv(handle.read())
        except OSError as exc:
            raise RemotreeError("could not read .env: %s" % exc.strerror, hint="check the file's permissions and retry", gate="config")
    for key in KNOWN_KEYS:
        if key in os.environ: values[key] = os.environ[key]
    warnings: List[str] = []
    if not env_present and K_MACHINES not in values: raise RemotreeError( "REMOTREE_MACHINES is not set and .env is missing", hint="copy .env.example to .env at the repository root and fill in REMOTREE_MACHINES; " "never commit .env", gate="config", )
    if unknown: warnings.append("ignored unknown config key(s): %s (supported: %s)" % ( ", ".join(sorted(set(unknown))), ", ".join(KNOWN_KEYS)))
    env_warning = _env_gitignore_warning(repo)
    if env_warning: warnings.append(env_warning)
    if not env_present and K_MACHINES in values: warnings.append(".env not found at the repository root; using REMOTREE_* from the process environment")
    raw_machines = values.get(K_MACHINES, "")
    if not raw_machines.strip(): raise RemotreeError( "REMOTREE_MACHINES is empty or missing", hint="set REMOTREE_MACHINES=dev-1=owner@dev-1.example.invalid in .env (see .env.example)", gate="config", )
    machines = _parse_machines(raw_machines)
    default_id = values.get(K_DEFAULT, "").strip() or None
    if default_id is not None and not any(m.id == default_id for m in machines): raise RemotreeError( "REMOTREE_DEFAULT names unknown machine %r" % default_id, hint="set REMOTREE_DEFAULT to one of: %s (or remove the key)" % ", ".join(m.id for m in machines), gate="config", )
    root_raw = _validate_root_raw(values.get(K_ROOT, "").strip() or DEFAULT_ROOT)
    repo_name_raw = values.get(K_REPO_NAME, "").strip()
    if repo_name_raw:
        if not REPO_KEY_RE.match(repo_name_raw): raise RemotreeError( "REMOTREE_REPO_NAME %r is not a safe path key" % repo_name_raw, hint="use 1-64 chars: letters, digits, '.', '_' or '-', starting with a letter or digit", gate="config", )
        repo_key = repo_name_raw
    else: repo_key = _sanitize_repo_key(os.path.basename(repo.main_root.rstrip("/")))
    min_free = DEFAULT_MIN_FREE_GB
    min_free_raw = values.get(K_MIN_FREE_GB, "").strip()
    if min_free_raw:
        try:
            min_free = float(min_free_raw)
        except ValueError:
            raise RemotreeError("REMOTREE_MIN_FREE_GB is not a number", hint="set REMOTREE_MIN_FREE_GB to a non-negative number of GiB, or remove it", gate="config")
        if not math.isfinite(min_free) or min_free < 0: raise RemotreeError("REMOTREE_MIN_FREE_GB must be a finite non-negative number", hint="set e.g. REMOTREE_MIN_FREE_GB=2, or remove it", gate="config")
    agent = values.get(K_AGENT, "").strip() or None
    return Config( repo=repo, env_path=env_path, env_present=env_present, env_gitignored=(env_warning is None), machines=machines, default_id=default_id, agent=agent, root_raw=root_raw, repo_key=repo_key, min_free_gb=min_free, warnings=warnings, )
def _print_config_warnings(cfg: Config, stream: str = "stderr") -> None:
    for warning in cfg.warnings:
        if stream == "stdout": out_line("warning: %s" % warning)
        else: warn_line(warning)
# --- active state: <git common dir>/remotree/active.json (0600, dir 0700) ---
def _branch_looks_valid(repo: Repo, name: str) -> bool:
    if not name or name.startswith("-") or name in ("HEAD", "@") or "@{" in name: return False
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in name): return False
    proc = git_local(["check-ref-format", "--branch", name], cwd=repo.toplevel, check=False)
    return proc.returncode == 0
def validate_branch(repo: Repo, name: Optional[str], gate: str = "branch") -> str:
    if name is None or name == "": raise UsageError("missing branch name", hint="pass a branch name such as feat-x", gate=gate)
    if not _branch_looks_valid(repo, name): raise UsageError( "invalid branch name %r" % name, hint="branch names follow `git check-ref-format --branch` (e.g. feat-x, feat/x); " "they must not start with '-', contain '..', or use @{...} shorthand", gate=gate, )
    return name
def read_active(repo: Repo) -> Optional[Dict[str, Any]]:
    path = state_path(repo)
    if not os.path.exists(path): return None
    try:
        with open(path, "r", encoding="utf-8") as handle: data = json.load(handle)
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict) or any( not isinstance(data.get(key), str) or not data.get(key) for key in ("machine", "branch", "worktree", "base", "opened_at")): raise RemotreeError( "active state at %s is unreadable or incomplete" % state_display(repo), hint="run `remotree close` to clear it (or delete that file), then `remotree open <branch>` again", gate="state", )
    if not ID_RE.match(data["machine"]) or not _branch_looks_valid(repo, data["branch"]): raise RemotreeError( "active state at %s has an invalid machine or branch" % state_display(repo), hint="run `remotree close` to clear it, then `remotree open <branch>` again", gate="state", )
    return data
def write_active(repo: Repo, machine: str, branch: str, worktree: str, base: str) -> Dict[str, Any]:
    data = { "machine": machine, "branch": branch, "worktree": worktree, "base": base, "opened_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), }
    directory = os.path.join(repo.common_dir, STATE_DIRNAME)
    path = os.path.join(directory, STATE_FILENAME)
    payload = json.dumps(data, indent=2) + "\n"
    tmp = os.path.join(directory, ".active.json.tmp.%d" % os.getpid())
    try:
        os.makedirs(directory, mode=0o700, exist_ok=True)
        os.chmod(directory, 0o700)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
            os.chmod(path, 0o600)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError as exc:
        raise RemotreeError( "could not write active state at %s: %s" % (state_display(repo), exc.strerror or exc), hint="check that the repository's .git directory is writable and retry", gate="state", )
    return data
def clear_active(repo: Repo) -> bool:
    path = state_path(repo)
    if not os.path.exists(path): return False
    try:
        os.unlink(path)
    except OSError as exc:
        raise RemotreeError( "could not remove active state at %s: %s" % (state_display(repo), exc.strerror or exc), hint="remove that file yourself if it is stuck, then rerun the command", gate="state", )
    return True
# --- machine selection and SSH transport ---
_PROBE_CACHE: Dict[str, bool] = {}
_HOME_CACHE: Dict[str, str] = {}
_TARGET_CACHE: Dict[str, str] = {}
@dataclass(frozen=True)
class Selected:
    machine: Machine
    source: str  # explicit | active | default | auto
def machine_target(machine: Machine) -> str:
    """SSH/git target: the alias <id> when ssh -G resolves it to the expected host/user.

    Honours Port/ProxyJump/ProxyCommand from the alias; falls back to the .env
    address when no matching alias is configured (or ssh -G fails).
    """
    target = _TARGET_CACHE.get(machine.id)
    if target: return target
    target = machine.address
    values, error = ssh_g(machine.id)
    if not error and values and values.get("hostname", "").casefold() == machine.host.casefold() and values.get("user", "") == machine.user:
        target = machine.id
    _TARGET_CACHE[machine.id] = target
    return target
def probe_machine(machine: Machine, timeout: float = 15.0) -> bool:
    if machine.address in _PROBE_CACHE: return _PROBE_CACHE[machine.address]
    argv = ["ssh"] + PROBE_OPTIONS + [machine_target(machine), "true"]
    try:
        proc = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout)
        ok = proc.returncode == 0
    except FileNotFoundError:
        raise RemotreeError("`ssh` was not found on PATH", hint="install an OpenSSH client and retry", gate="ssh")
    except subprocess.TimeoutExpired:
        ok = False
    _PROBE_CACHE[machine.address] = ok
    return ok
def select_machine(cfg: Config, active: Optional[Dict[str, Any]], explicit: Optional[str], warnings: Optional[List[str]] = None, allow_active_fallback: bool = True) -> Selected:
    if explicit: return Selected(cfg.machine(explicit), "explicit")
    if active and active.get("machine"):
        active_id = active["machine"]
        if cfg.has_machine(active_id):
            machine = cfg.machine(active_id)
            if probe_machine(machine): return Selected(machine, "active")
            raise RemotreeError( "machine '%s' for the active workspace is not reachable" % active_id, hint="fix SSH to it (check the address in .env and that its host key is known, or run " "`remotree setup --apply`), or pass -m <id>; the active workspace was left unchanged", gate="machine", )
        if not allow_active_fallback:
            raise RemotreeError( "active workspace machine '%s' is no longer in REMOTREE_MACHINES" % active_id, hint="pass -m <id> to retarget this command explicitly, or `remotree close` and reopen the workspace; the active workspace was left unchanged", gate="machine", )
        message = "active workspace machine '%s' is no longer in REMOTREE_MACHINES; continuing with default/auto selection" % active_id
        if warnings is not None: warnings.append(message)
        else: warn_line(message)
    if cfg.default_id:
        machine = cfg.machine(cfg.default_id)
        if probe_machine(machine): return Selected(machine, "default")
        raise RemotreeError( "default machine '%s' is not reachable; not falling back to another machine" % cfg.default_id, hint="check SSH to it (and that its host key is known), pass -m <id> for another machine, or " "change REMOTREE_DEFAULT", gate="machine", )
    tried = []
    for machine in cfg.machines:
        if probe_machine(machine): return Selected(machine, "auto")
        tried.append(machine.id)
    raise RemotreeError( "no configured machine is reachable (tried: %s)" % ", ".join(tried), hint="check `ssh <id> true` with the address from .env (run `remotree setup --apply` for aliases), " "or pass -m <id>; cleanup never auto-selects", gate="machine", )
def _redact(machine: Machine, text: Optional[str]) -> str:
    if not text: return ""
    return text.replace(machine.address, machine.id).replace(machine.host, machine.id)
def _ssh_failure(machine: Machine, proc: subprocess.CompletedProcess, hint: Optional[str] = None) -> RemotreeError:
    detail = _first_line(_redact(machine, proc.stderr or proc.stdout)) or "connection failed"
    return RemotreeError( "ssh to machine '%s' failed: %s" % (machine.id, detail), hint=hint or ("check that the host key is already known and `ssh -o BatchMode=yes %s true` works; " "run `remotree setup --apply` for aliases, or pass -m <other>" % machine.id), gate="ssh", )
def ssh_exec(machine: Machine, script: str, timeout: float = 120.0, gate: str = "remote") -> Tuple[subprocess.CompletedProcess, List[Tuple[str, str]]]:
    argv = ["ssh"] + SSH_OPTIONS + [machine_target(machine), "bash", "-s"]
    try:
        proc = run_local(argv, input_text=script, timeout=timeout)
    except RemotreeError as exc:
        if exc.gate == "local tools": raise RemotreeError("`ssh` was not found on PATH", hint="install an OpenSSH client and retry", gate="ssh")
        raise
    except subprocess.TimeoutExpired:
        raise RemotreeError( "ssh command to machine '%s' timed out after %ss" % (machine.id, int(timeout)), hint="check the connection and retry; `remotree status` shows what is reachable", gate="ssh", )
    recs = parse_records(proc.stdout)
    if proc.returncode == 255: raise _ssh_failure(machine, proc)
    return proc, recs
def remote_records(machine: Machine, script: str, timeout: float = 120.0, gate: str = "remote") -> List[Tuple[str, str]]:
    proc, recs = ssh_exec(machine, script, timeout=timeout, gate=gate)
    if proc.returncode != 0:
        err = first(recs, "error")
        sgate = first(recs, "gate") or gate
        nxt = first(recs, "next")
        if err: raise RemotreeError(err, hint=nxt, gate=sgate)
        detail = _first_line(_redact(machine, proc.stderr or proc.stdout))
        raise RemotreeError( "remote command failed on machine '%s'%s" % (machine.id, (": " + detail) if detail else ""), hint="check that the remote has bash and git and that the remote root is writable, then retry", gate=gate, )
    return recs
def parse_records(text: Optional[str]) -> List[Tuple[str, str]]:
    records: List[Tuple[str, str]] = []
    for line in (text or "").splitlines():
        if "\t" not in line: continue
        key, value = line.split("\t", 1)
        if key: records.append((key, value))
    return records
def first(recs: Sequence[Tuple[str, str]], key: str, default: Optional[str] = None) -> Optional[str]:
    for rec_key, value in recs:
        if rec_key == key: return value
    return default
def all_of(recs: Sequence[Tuple[str, str]], key: str) -> List[str]:
    return [value for rec_key, value in recs if rec_key == key]
def remote_home(machine: Machine) -> str:
    if machine.id in _HOME_CACHE: return _HOME_CACHE[machine.id]
    recs = remote_records(machine, _sh_preamble() + 'HOME="$(canon_path "$HOME")"\nemit home "$HOME"\n', timeout=30.0, gate="remote env")
    home = first(recs, "home") or ""
    if not home.startswith("/") or any(ord(ch) < 32 or ord(ch) == 127 for ch in home): raise RemotreeError( "could not determine the remote home directory on machine '%s'" % machine.id, hint="check that ssh runs bash on the remote and that $HOME is an absolute path", gate="remote env", )
    home = home.rstrip("/") or "/"
    _HOME_CACHE[machine.id] = home
    return home
def expand_root_abs(root_raw: str, home: str) -> str:
    if root_raw in ("~", "~/"): return home
    if root_raw.startswith("~/"): return home.rstrip("/") + "/" + root_raw[2:]
    return root_raw
def git_url(machine: Machine, abs_path: str) -> str:
    return "%s:%s" % (machine_target(machine), abs_path)
def git_ssh_env() -> Dict[str, str]:
    env = _local_env()
    env["GIT_SSH_COMMAND"] = " ".join(shlex.quote(part) for part in (["ssh"] + SSH_OPTIONS))
    return env
def home_display(path: str, home: str) -> str:
    home = (home or "/").rstrip("/") or "/"
    if path == home: return "~"
    if home != "/" and path.startswith(home + "/"): return "~/" + path[len(home) + 1:]
    return path
def worktree_display(cfg: Config, branch: str) -> str:
    return "%s/%s/%s/%s" % (cfg.root_raw.rstrip("/"), WORKTREES_DIRNAME, cfg.repo_key, branch)
def session_name(repo_key: str, machine_id: str, branch: str) -> str:
    raw = "%s%s-%s-%s" % (SESSION_PREFIX, repo_key, machine_id, branch)
    parts: List[str] = []
    for ch in raw:
        if ("a" <= ch <= "z") or ("A" <= ch <= "Z") or ("0" <= ch <= "9") or ch in "_-/": parts.append(ch)
        else:
            for byte in ch.encode("utf-8"): parts.append("%%%02X" % byte)
    name = "".join(parts)
    if len(name) > MAX_SESSION_NAME:
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:10]
        name = name[:MAX_SESSION_NAME - 11].rstrip("-") + "-" + digest
    return name
def repo_key_from_state(active: Optional[Dict[str, Any]], branch: str, fallback: str) -> str:
    if not active or not branch: return fallback
    worktree = active.get("worktree") or ""
    marker = "/%s/" % WORKTREES_DIRNAME
    index = worktree.find(marker)
    if index < 0: return fallback
    rest = worktree[index + len(marker):]
    suffix = "/" + branch
    if not rest.endswith(suffix): return fallback
    candidate = rest[: -len(suffix)]
    if REPO_KEY_RE.match(candidate): return candidate
    return fallback
# --- local git helpers ---
def current_local_branch(repo: Repo) -> Optional[str]:
    proc = git_local(["symbolic-ref", "--quiet", "--short", "HEAD"], cwd=repo.toplevel, check=False)
    if proc.returncode != 0: return None
    name = proc.stdout.strip()
    return name or None
def resolve_commit(repo: Repo, ref: str) -> Optional[str]:
    if not ref or ref.startswith("-") or any(ord(ch) < 32 or ord(ch) == 127 for ch in ref): return None
    proc = git_local(["rev-parse", "--verify", "--quiet", ref + "^{commit}"], cwd=repo.toplevel, check=False)
    if proc.returncode != 0: return None
    sha = proc.stdout.strip()
    return sha or None
def local_git_config(repo: Repo, key: str) -> Optional[str]:
    proc = git_local(["config", "--get", key], cwd=repo.toplevel, check=False)
    if proc.returncode != 0: return None
    value = proc.stdout.strip()
    return value or None
def local_dirty(repo: Repo) -> bool:
    proc = git_local(["status", "--porcelain", "--untracked-files=normal"], cwd=repo.toplevel, check=False)
    return bool(proc.stdout.strip())
# --- local-first snapshot for `exec` ---
@dataclass
class Snapshot:
    sha: str
    branch: Optional[str]
    runner_key: str
    excluded: List[str] = field(default_factory=list)
    user_name: str = ""
    user_email: str = ""
def _is_secret_like(path: str) -> bool:
    """True when any path segment matches the untracked secret-like list."""
    parts = [part for part in path.split("/") if part]
    if any(part in SNAPSHOT_SECRET_DIRS for part in parts): return True
    return any(fnmatch.fnmatchcase(part, pattern) for part in parts for pattern in SNAPSHOT_SECRET_GLOBS)
def _snapshot_runner_key(repo: Repo, branch: Optional[str], head_sha: Optional[str]) -> str:
    if branch:
        if not _branch_looks_valid(repo, branch): raise RemotreeError( "current branch %r cannot be used as a runner key" % branch, hint="check out a normal branch (for example `git switch -c feat-x`) and retry `remotree exec`", gate="snapshot", )
        return branch
    if head_sha: return "detached-" + head_sha[:7]
    raise RemotreeError( "cannot snapshot a detached HEAD without a commit", hint="check out a branch or commit first, then retry `remotree exec`", gate="snapshot" )
def create_snapshot(repo: Repo) -> Snapshot:
    """Commit the local WORKING TREE as a root commit without touching the real index/HEAD.

    A private GIT_INDEX_FILE in a fresh temporary directory is seeded from HEAD,
    updated from tracked paths (`git add -u`), then filled with untracked
    non-ignored files that do not match the secret-like exclusion list (secret
    paths are filtered before `git add`, so their blobs never enter the object
    database). `git write-tree` + `git commit-tree` create a parentless commit;
    no local ref or index is written. The temporary directory is always removed.
    """
    user_name = local_git_config(repo, "user.name")
    user_email = local_git_config(repo, "user.email")
    if not user_name or not user_email: raise RemotreeError( "local git identity is incomplete (user.name and user.email are required to create a snapshot commit)", hint="set them locally, e.g. `git config user.name \"Your Name\"` and `git config user.email you@example.invalid`, then retry", gate="local git identity", )
    branch = current_local_branch(repo)
    head_sha = resolve_commit(repo, "HEAD")
    runner_key = _snapshot_runner_key(repo, branch, head_sha)
    timestamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    subject = ("branch %s" % branch) if branch else "detached HEAD"
    message = "remotree snapshot: %s at %s" % (subject, timestamp)
    tempdir = tempfile.mkdtemp(prefix="remotree-index-%d-" % os.getpid())
    index_path = os.path.join(tempdir, "index")
    env = _local_env({"GIT_INDEX_FILE": index_path})
    try:
        def snap_git(args: Sequence[str], what: str) -> subprocess.CompletedProcess:
            proc = run_local(["git"] + list(args), cwd=repo.toplevel, env=env)
            if proc.returncode != 0:
                detail = _first_line(proc.stderr or proc.stdout) or ("exit %d" % proc.returncode)
                raise RemotreeError("snapshot %s failed: %s" % (what, detail), hint="check the local git repository and retry; your index, branch and HEAD were not changed", gate="snapshot")
            return proc
        if head_sha: snap_git(["read-tree", "HEAD"], "read-tree")
        else: snap_git(["read-tree", "--empty"], "read-tree")
        # Tracked changes/deletions only first: untracked secret-like files are never hashed.
        cached = snap_git(["ls-files", "--cached", "-z"], "tracked listing").stdout or ""
        if cached.strip("\0"): snap_git(["add", "-u", "--", "."], "add of tracked changes")
        others = snap_git(["ls-files", "--others", "--exclude-standard", "-z"], "untracked listing").stdout or ""
        excluded: List[str] = []
        to_add: List[str] = []
        for path in [p for p in others.split("\0") if p]:
            if _is_secret_like(path): excluded.append(path)
            else: to_add.append(path)
        for start in range(0, len(to_add), 200):
            snap_git(["add", "--"] + to_add[start:start + 200], "add of untracked files")
        tree = snap_git(["write-tree"], "write-tree").stdout.strip()
        if not re.match(r"^[0-9a-f]{40,64}$", tree): raise RemotreeError("snapshot write-tree returned no tree id", hint="check the local git repository and retry", gate="snapshot")
        sha = snap_git(["commit-tree", tree, "-m", message], "commit").stdout.strip()
        if not re.match(r"^[0-9a-f]{40,64}$", sha): raise RemotreeError("snapshot commit-tree returned no commit id", hint="check the local git repository and retry", gate="snapshot")
        return Snapshot(sha=sha, branch=branch, runner_key=runner_key, excluded=excluded, user_name=user_name, user_email=user_email)
    finally:
        shutil.rmtree(tempdir, ignore_errors=True)
# --- SSH alias setup (local only) ---
def _home() -> str:
    return os.path.expanduser("~")
def managed_ssh_path() -> str:
    return os.path.expanduser(MANAGED_SSH_CONFIG)
def user_ssh_path() -> str:
    return os.path.expanduser(USER_SSH_CONFIG)
def user_ssh_target() -> str:
    path = user_ssh_path()
    if os.path.islink(path): return os.path.realpath(path)
    return path
def render_managed(machines: Sequence[Machine], exclude: Sequence[str] = ()) -> str:
    lines = [ "# Managed by remotree. Generated from .env by `remotree setup --apply`.", "# Do not edit by hand; rerun `remotree setup --apply` after changing the machine list.", "# One concrete Host block per machine; no IdentityFile and no agent forwarding.", "", ]
    for machine in machines:
        if machine.id in exclude: continue
        lines.extend([ "Host %s" % machine.id, "    HostName %s" % machine.host, "    User %s" % machine.user, "    ServerAliveInterval 30", "    ServerAliveCountMax 4", "", ])
    return "\n".join(lines)
def include_line() -> str:
    home = _home()
    managed = managed_ssh_path()
    shown = home_display(managed, home)
    if any(ch.isspace() or ch in ('"', "#") for ch in managed) or any(ch in ('"', "#") for ch in shown): return 'Include "%s"' % managed.replace('"', '\\"')
    return "Include %s" % shown
def _ssh_tokens(line: str) -> List[str]:
    stripped = line.strip()
    if not stripped or stripped.startswith("#"): return []
    try: tokens = shlex.split(stripped, comments=True)
    except ValueError: tokens = stripped.split()
    if not tokens: return []
    # OpenSSH accepts "Keyword value", "Keyword=value" and (in practice) "Keyword = value".
    first = tokens[0]
    if "=" in first and not first.startswith("="):
        key, value = first.split("=", 1)
        tokens = ([key, value] if value else [key]) + tokens[1:]
    elif len(tokens) >= 2 and tokens[1] == "=":
        tokens = [tokens[0]] + tokens[2:]
    elif len(tokens) >= 2 and tokens[1].startswith("="):
        rest = tokens[1][1:]
        tokens = [tokens[0]] + ([rest] if rest else []) + tokens[2:]
    return tokens
def _include_candidates(token: str, home: str) -> List[str]:
    import glob
    text = token.strip().strip('"')
    if not text: return []
    if text == "~": bases = [home]
    elif text.startswith("~/"): bases = [os.path.join(home, text[2:])]
    elif text.startswith("/"): bases = [text]
    else: bases = [os.path.join(home, text), os.path.join(home, ".ssh", text)]
    if any(ch in text for ch in "*?["):
        candidates: List[str] = []
        for base in bases: candidates.extend(glob.glob(base))
        return candidates
    return bases
def has_top_level_include(user_text: str) -> bool:
    managed = os.path.normpath(managed_ssh_path())
    home = _home()
    for raw in (user_text or "").splitlines():
        tokens = _ssh_tokens(raw)
        if not tokens: continue
        keyword = tokens[0].lower()
        if keyword in ("host", "match"): return False
        if keyword == "include":
            for token in tokens[1:]:
                for candidate in _include_candidates(token, home):
                    if os.path.normpath(candidate) == managed: return True
    return False
def insert_top_level_include(text: str) -> str:
    lines = (text or "").splitlines(keepends=True)
    insert_at = len(lines)
    for index, raw in enumerate(lines):
        tokens = _ssh_tokens(raw)
        if tokens and tokens[0].lower() in ("host", "match"):
            insert_at = index
            break
    block = ("# remotree managed SSH aliases (top-level Include; regenerate with `remotree setup --apply`)\n" + include_line() + "\n")
    prefix = "".join(lines[:insert_at])
    suffix = "".join(lines[insert_at:])
    if prefix:
        if not prefix.endswith("\n"): prefix += "\n"
        if not prefix.endswith("\n\n"): block = "\n" + block
    if suffix: block += "\n"
    return prefix + block + suffix
def _atomic_write(path: str, text: str, mode: int = 0o600, preserve_mode: bool = False) -> None:
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, mode=0o700, exist_ok=True)
    target_mode = mode
    if preserve_mode:
        try:
            target_mode = stat.S_IMODE(os.stat(path).st_mode)
        except OSError:
            target_mode = mode
    fd, tmp = tempfile.mkstemp(prefix=".remotree-tmp-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, target_mode)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
def _local_username() -> str:
    try:
        import pwd
        return pwd.getpwuid(os.getuid()).pw_name
    except Exception:
        return getpass.getuser()
def ssh_g(machine_id: str) -> Tuple[Optional[Dict[str, str]], Optional[str]]:
    try:
        proc = run_local(["ssh", "-G", machine_id], timeout=15.0)
    except RemotreeError as exc:
        if exc.gate == "local tools": raise RemotreeError("`ssh` was not found on PATH", hint="install an OpenSSH client and retry", gate="ssh")
        raise
    except subprocess.TimeoutExpired:
        return None, "ssh -G timed out"
    if proc.returncode != 0: return None, _first_line(proc.stderr or proc.stdout) or "ssh -G failed"
    values: Dict[str, str] = {}
    for line in proc.stdout.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and parts[0].lower() in ("hostname", "user"): values.setdefault(parts[0].lower(), parts[1].strip())
    return values, None
@dataclass
class UserAlias:
    hostname: Optional[str] = None
    user: Optional[str] = None
    exact: bool = False
def evaluate_user_alias(text: str, machine_id: str) -> UserAlias:
    """HostName/User from user-config Host blocks that explicitly name machine_id.

    Wildcard Host blocks (for example `Host *`) and Match blocks are ignored here:
    our managed block is prepended at the top of ~/.ssh/config, so generic defaults
    are not conflicts and are not mistaken for a user-owned alias for this ID.
    """
    result = UserAlias()
    section: Optional[str] = None
    matches = False
    for raw in (text or "").splitlines():
        tokens = _ssh_tokens(raw)
        if not tokens: continue
        keyword = tokens[0].lower()
        if keyword == "host":
            section = "host"
            patterns = tokens[1:]
            negated = ("!" + machine_id) in patterns
            matches = (machine_id in patterns) and not negated
            if matches: result.exact = True
            continue
        if keyword == "match":
            section = "match"; matches = False; continue
        if keyword == "include" or section != "host" or not matches or len(tokens) < 2: continue
        if keyword == "hostname" and result.hostname is None: result.hostname = tokens[1]
        elif keyword == "user" and result.user is None: result.user = tokens[1]
    return result
def _managed_block_ids(text: Optional[str]) -> set:
    ids = set()
    for raw in (text or "").splitlines():
        tokens = _ssh_tokens(raw)
        if tokens and tokens[0].lower() == "host" and len(tokens) >= 2: ids.add(tokens[1])
    return ids
@dataclass
class AliasState:
    machine_id: str
    address: str
    state: str  # configured | missing | conflict
    detail: str = ""
@dataclass
class SetupReport:
    machines: List[AliasState]
    managed_path: str
    user_config_path: str
    backup_path: str
    managed_content: str
    managed_current: bool
    include_ok: bool
    user_config_exists: bool
    backup_exists: bool
    will_write_managed: bool
    will_add_include: bool
    will_backup: bool
    conflicts: List[AliasState]
def _read_optional(path: str) -> Optional[str]:
    if not os.path.exists(path): return None
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle: return handle.read()
    except OSError as exc:
        raise RemotreeError("could not read %s: %s" % (_repo_display(path), exc.strerror or exc), hint="check the file's permissions and retry", gate="setup")
def inspect_setup(cfg: Config) -> SetupReport:
    managed = managed_ssh_path()
    user_config = user_ssh_path()
    target = user_ssh_target()
    backup = target + SSH_BACKUP_SUFFIX
    managed_text = _read_optional(managed)
    user_text = _read_optional(target)
    include_ok = has_top_level_include(user_text or "")
    old_ids = _managed_block_ids(managed_text)
    local_user = _local_username()
    infos: Dict[str, Tuple[UserAlias, Optional[Dict[str, str]], Optional[str]]] = {}
    user_owned = set()
    for machine in cfg.machines:
        user_alias = evaluate_user_alias(user_text or "", machine.id)
        values, error = ssh_g(machine.id)
        infos[machine.id] = (user_alias, values, error)
        if error or values is None: continue
        effective_ok = (values.get("hostname", "").casefold() == machine.host.casefold() and values.get("user", "") == machine.user)
        explicit_differs = ((user_alias.hostname is not None and user_alias.hostname.casefold() != machine.host.casefold()) or (user_alias.user is not None and user_alias.user != machine.user))
        host_ok = (user_alias.hostname is not None and user_alias.hostname.casefold() == machine.host.casefold()) or (user_alias.hostname is None and machine.host.casefold() == machine.id.casefold())
        user_ok = (user_alias.user is not None and user_alias.user == machine.user) or (user_alias.user is None and local_user == machine.user)
        if user_alias.exact and not explicit_differs and host_ok and user_ok and effective_ok:
            user_owned.add(machine.id)
    expected_managed = render_managed(cfg.machines, exclude=user_owned)
    managed_current = managed_text == expected_managed
    states: List[AliasState] = []
    for machine in cfg.machines:
        user_alias, values, error = infos[machine.id]
        if error or values is None:
            states.append(AliasState(machine.id, machine.address, "conflict", "ssh -G %s failed: %s" % (machine.id, error)))
            continue
        effective_host = values.get("hostname", "")
        effective_user = values.get("user", "")
        effective_ok = (effective_host.casefold() == machine.host.casefold() and effective_user == machine.user)
        default_ok = (effective_host.casefold() == machine.id.casefold() and effective_user == local_user)
        explicit_differs = ((user_alias.hostname is not None and user_alias.hostname.casefold() != machine.host.casefold()) or (user_alias.user is not None and user_alias.user != machine.user))
        host_ok = (user_alias.hostname is not None and user_alias.hostname.casefold() == machine.host.casefold()) or (user_alias.hostname is None and machine.host.casefold() == machine.id.casefold())
        user_ok = (user_alias.user is not None and user_alias.user == machine.user) or (user_alias.user is None and local_user == machine.user)
        if user_alias.exact:
            if explicit_differs:
                state = "conflict"
                detail = "existing Host %s in ~/.ssh/config resolves to %s@%s, expected %s@%s" % (machine.id, user_alias.user or local_user, user_alias.hostname or machine.id, machine.user, machine.host)
            elif machine.id in user_owned:
                state = "configured"
                detail = "existing Host %s block kept; your extra SSH options (Port/ProxyJump/...) are preserved" % machine.id
            elif host_ok and user_ok:
                state = "conflict"
                detail = "existing Host %s in ~/.ssh/config resolves to %s@%s under ssh -G, expected %s@%s; check ordering, Include and Match blocks" % (machine.id, effective_user or "?", effective_host or "?", machine.user, machine.host)
            else:
                state = "conflict"
                detail = "existing Host %s in ~/.ssh/config does not define the expected %s@%s; fix it (or remove/rename it so remotree can manage it) or choose another ID" % (machine.id, machine.user, machine.host)
        else:
            if effective_ok and include_ok:
                state = "configured"; detail = ""
            elif include_ok and machine.id in old_ids and managed_current:
                state = "conflict"
                detail = "ssh -G %s resolves to %s@%s, expected %s@%s; our managed Host %s is shadowed by another block or system ssh_config" % (machine.id, effective_user or "?", effective_host or "?", machine.user, machine.host, machine.id)
            elif include_ok and machine.id in old_ids:
                state = "missing"; detail = "managed alias is stale and will be rewritten"
            elif default_ok:
                state = "missing"; detail = "alias will be generated"
            else:
                state = "missing"; detail = "alias will be generated (non-specific defaults are overridden by the managed Host block)"
        states.append(AliasState(machine.id, machine.address, state, detail))
    conflicts = [state for state in states if state.state == "conflict"]
    user_exists = os.path.exists(target)
    backup_exists = os.path.exists(backup)
    will_add_include = not include_ok
    will_write_managed = not managed_current
    will_backup = bool(will_add_include and user_exists and not backup_exists)
    return SetupReport( machines=states, managed_path=managed, user_config_path=user_config, backup_path=backup, managed_content=expected_managed, managed_current=managed_current, include_ok=include_ok, user_config_exists=user_exists, backup_exists=backup_exists, will_write_managed=will_write_managed, will_add_include=will_add_include, will_backup=will_backup, conflicts=conflicts, )
# --- remote bash scripts. Every value is shlex-quoted; bash 3.2+ compatible. ---
def _bash_assign(name: str, value: str) -> str:
    return "%s=%s\n" % (name, shlex.quote(value))
def _sh_preamble() -> str:
    return r"""set -u
umask 077
sep="$(printf '\037')"
emit() { printf '%s\t%s\n' "$1" "$2"; }
fail() {
  if [ "${PLAIN_ERRORS:-0}" = 1 ]; then printf 'remotree: error: [%s] %s\nnext: %s\n' "$1" "$2" "$3" >&2; else printf 'gate\t%s\nerror\t%s\nnext\t%s\n' "$1" "$2" "$3"; fi
  exit 1
}
canon_path() {
  local p="$1" tail="" base
  while [ ! -e "$p" ] && [ "$p" != "/" ]; do tail="/${p##*/}${tail}"; p="${p%/*}"; [ -n "$p" ] || p="/"; done
  if [ -e "$p" ]; then base="$(cd -P -- "$p" 2>/dev/null && pwd -P)" || base="$p"; else base="$p"; fi
  [ "$base" = "/" ] && printf '/%s' "${tail#/}" || printf '%s%s' "$base" "$tail"
}
oneline() { local s="$1"; s="${s//$'\t'/ }"; s="${s//$'\r'/ }"; printf '%s' "${s%%$'\n'*}"; }
home_display() { case "$1" in "$HOME") printf '~' ;; "$HOME"/*) printf '~/%s' "${1#"$HOME"/}" ;; *) printf '%s' "$1" ;; esac; }
have() { command -v "$1" >/dev/null 2>&1; }
is_bare() { [ -d "$GIT_DIR" ] && [ "$(git -C "$GIT_DIR" rev-parse --is-bare-repository 2>/dev/null || true)" = "true" ]; }
is_managed() { is_bare && [ "$(git -C "$GIT_DIR" config --get remotree.managed 2>/dev/null || true)" = "true" ]; }
detect_repo() {
  REPO_EXISTS=0; REPO_BARE=0
  if is_bare; then REPO_EXISTS=1; REPO_BARE=1; elif [ -e "$GIT_DIR" ]; then REPO_EXISTS=1; fi
}
link_in_path() {
  local p="$1"
  [ -L "$ROOT" ] && return 0
  while :; do
    [ -L "$p" ] && return 0
    [ "$p" = "$ROOT" ] && break
    case "$p" in "$ROOT"/*) p="${p%/*}" ;; *) break ;; esac
  done
  return 1
}
resolve_root() {
  case "$ROOT_RAW" in "~"|"~/") ROOT="$HOME" ;; "~/"*) ROOT="$HOME/${ROOT_RAW#??}" ;; /*) ROOT="$ROOT_RAW" ;; *) fail "root guard" "REMOTREE_ROOT must start with ~/ or be absolute" "set REMOTREE_ROOT to ~/.remotree or /srv/remotree" ;; esac
  case "/$ROOT_RAW/" in */../*|*/./*) fail "root guard" "REMOTREE_ROOT must not contain '.' or '..' segments" "set REMOTREE_ROOT to ~/.remotree or /srv/remotree" ;; esac
  while [ "$ROOT" != "/" ] && [ "${ROOT%/}" != "$ROOT" ]; do ROOT="${ROOT%/}"; done
  local hint="set REMOTREE_ROOT to ~/.remotree or /srv/remotree"
  [ "$ROOT" != "/" ] || fail "root guard" "REMOTREE_ROOT must not be /" "$hint"
  [ "$ROOT" != "$HOME" ] || fail "root guard" "REMOTREE_ROOT must not be the remote home directory" "$hint"
  case "$HOME" in "$ROOT"/*) fail "root guard" "REMOTREE_ROOT must not be a parent of the remote home directory" "$hint" ;; esac
  case "$ROOT" in /*) rel="${ROOT#/}"; case "$rel" in */*) ;; *) fail "root guard" "REMOTREE_ROOT is too shallow" "use ~/.remotree or /srv/remotree (at least two levels below /)" ;; esac ;; esac
  [ ! -L "$ROOT" ] || fail "root guard" "remote root $(home_display "$ROOT") is a symlink; refusing" "use the real path or remove the symlink"
  if [ -e "$ROOT" ] && [ ! -d "$ROOT" ]; then fail "root guard" "remote root $(home_display "$ROOT") exists but is not a directory" "move it aside or choose another REMOTREE_ROOT"; fi
  # Canonicalize the remote home/root so symlinked ancestors (e.g. a symlinked home) do not make our
  # paths differ from git's canonical worktree paths. Symlinks at/below ROOT are still refused above/below.
  local canon_home canon_root rel2
  canon_home="$(canon_path "$HOME")"; [ -n "$canon_home" ] || canon_home="$HOME"; HOME="$canon_home"
  case "$ROOT_RAW" in "~"|"~/") ROOT="$HOME" ;; "~/"*) ROOT="$HOME/${ROOT_RAW#??}" ;; *) ROOT="$ROOT_RAW" ;; esac
  canon_root="$(canon_path "$ROOT")"; [ -n "$canon_root" ] || canon_root="$ROOT"; ROOT="$canon_root"
  [ "$ROOT" != "/" ] || fail "root guard" "REMOTREE_ROOT must not resolve to /" "$hint"
  [ "$ROOT" != "$HOME" ] || fail "root guard" "REMOTREE_ROOT must not resolve to the remote home directory" "$hint"
  case "$HOME" in "$ROOT"/*) fail "root guard" "REMOTREE_ROOT must not be a parent of the remote home directory" "$hint" ;; esac
  case "$ROOT" in /*) rel2="${ROOT#/}"; case "$rel2" in */*) ;; *) fail "root guard" "REMOTREE_ROOT resolves to a shallow path" "use ~/.remotree or /srv/remotree (at least two levels below /)" ;; esac ;; esac
  [ ! -L "$ROOT" ] || fail "root guard" "remote root $(home_display "$ROOT") is a symlink; refusing" "use the real path or remove the symlink"
}
validate_repo() { case "$REPO" in ""|.*|-*|*[!A-Za-z0-9._-]*) fail "repo key" "invalid REMOTREE_REPO_NAME" "use letters, digits, '.', '_' or '-'" ;; esac; }
assert_under_root() {
  case "$1" in "$ROOT"/*) ;; *) fail "path guard" "path is outside the remote root" "check REMOTREE_ROOT and the branch name" ;; esac
  case "/$1/" in */../*|*/./*) fail "path guard" "path contains '.' or '..' segments" "check REMOTREE_ROOT and the branch name" ;; esac
  link_in_path "$1" && fail "path guard" "refusing a symlink on $(home_display "$1")" "remove the symlink or use the real path"
  return 0
}
list_worktrees() {
  git -C "$GIT_DIR" worktree list --porcelain 2>/dev/null | {
    wp=""; wb=""; flags=""
    while IFS= read -r line; do
      case "$line" in
        "worktree "*) wp="${line#worktree }"; wb=""; flags="" ;;
        "branch "*) wb="${line#branch }"; wb="${wb#refs/heads/}" ;;
        "bare") flags="$flags,bare," ;;
        "locked"*) flags="$flags,locked," ;;
        "detached") flags="$flags,detached," ;;
        "prunable"*) flags="$flags,prunable," ;;
        "") if [ -n "$wp" ]; then printf '%s\037%s\037%s\n' "$wp" "$wb" "$flags"; fi; wp=""; wb=""; flags="" ;;
      esac
    done
    if [ -n "$wp" ]; then printf '%s\037%s\037%s\n' "$wp" "$wb" "$flags"; fi
  }
}
find_wt() {  # uses WT and BRANCH; sets FOUND_AT (branch at WT), WHERE_BRANCH (path holding BRANCH), LOCKED
  FOUND_AT=""; WHERE_BRANCH=""; LOCKED=0
  local list wp wb flags
  list="$(list_worktrees)"
  while IFS="$sep" read -r wp wb flags; do
    case "$flags" in *,bare,*) continue ;; esac
    [ -n "$wp" ] || continue
    if [ "$wp" = "$WT" ]; then FOUND_AT="$wb"; case "$flags" in *,locked,*) LOCKED=1 ;; esac; fi
    [ -n "$wb" ] && [ "$wb" = "$BRANCH" ] && WHERE_BRANCH="$wp"
  done <<< "$list"
}
in_progress_of() {
  local wt="$1" gd
  if ! gd="$(git -C "$wt" rev-parse --git-dir 2>/dev/null)"; then printf 'error'; return 0; fi
  [ -n "$gd" ] || { printf 'error'; return 0; }
  case "$gd" in /*) ;; *) gd="$wt/$gd" ;; esac
  [ -e "$gd/MERGE_HEAD" ] && { printf 'merge'; return 0; }
  if [ -d "$gd/rebase-merge" ] || [ -d "$gd/rebase-apply" ]; then printf 'rebase'; return 0; fi
  [ -e "$gd/CHERRY_PICK_HEAD" ] && { printf 'cherry-pick'; return 0; }
  [ -e "$gd/REVERT_HEAD" ] && { printf 'revert'; return 0; }
  [ -e "$gd/BISECT_LOG" ] && { printf 'bisect'; return 0; }
  [ -d "$gd/sequencer" ] && { printf 'sequencer'; return 0; }
  return 0
}
dirty_count() { local out line n=0; if ! out="$(git -C "$1" status --porcelain --untracked-files=normal 2>/dev/null)"; then printf 'error'; return 0; fi; while IFS= read -r line; do [ -n "$line" ] && n=$((n + 1)); done <<< "$out"; printf '%s' "$n"; }
ignored_count() { local out line n=0; if ! out="$(git -C "$1" status --porcelain --untracked-files=normal --ignored=matching 2>/dev/null)"; then printf 'error'; return 0; fi; while IFS= read -r line; do case "$line" in "!! "*) n=$((n + 1)) ;; esac; done <<< "$out"; printf '%s' "$n"; }
disk_avail_kb() {
  local target="$1" out last fs total used avail rest
  [ -d "$target" ] || target="$HOME"
  out="$(df -Pk "$target" 2>/dev/null || true)"; last=""
  while IFS= read -r line; do [ -n "$line" ] && last="$line"; done <<< "$out"
  [ -n "$last" ] || { printf ''; return 0; }
  read -r fs total used avail rest <<< "$last"; printf '%s' "${avail:-}"
}
"""
def _path_header(root_raw: str, repo_key: str, pre: str = "") -> str:
    return (_sh_preamble() + pre + _bash_assign("ROOT_RAW", root_raw) + _bash_assign("REPO", repo_key)
            + 'resolve_root\nvalidate_repo\nGIT_DIR="$ROOT/$REPO.git"\nWT_DIR="$ROOT/worktrees/$REPO"\n')
def _script(cfg: Config, **values: str) -> str:
    plain = bool(values.pop("_plain", False))
    text = _path_header(cfg.root_raw, cfg.repo_key, _bash_assign("PLAIN_ERRORS", "1") if plain else "")
    for key in sorted(values):
        text += _bash_assign(key, values[key])
    return text
def _sh_runner_scan() -> str:
    """Recursive walk of RUNNERS_DIR that stops at runner dirs (never descends into caches).

    Calls on_runner_candidate REL for directories holding a real marker file and
    on_foreign_runner REL LINK for any other entry. Bash 3.2 / BSD compatible.
    """
    return r"""
scan_runners() {
  local dir="$1" rel="$2" entry name child any=0 link=0
  if [ -f "$dir/.remotree-runner" ] && [ ! -L "$dir/.remotree-runner" ]; then on_runner_candidate "$rel"; return; fi
  for entry in "$dir"/* "$dir"/.[!.]*; do
    [ -e "$entry" ] || [ -L "$entry" ] || continue
    any=1
    name="${entry##*/}"
    child="${rel:+$rel/}$name"
    if [ -d "$entry" ] && [ ! -L "$entry" ]; then scan_runners "$entry" "$child"; else
      link=0; [ -L "$entry" ] && link=1
      on_foreign_runner "$child" "$link"
    fi
  done
  if [ "$any" = 0 ] && [ -n "$rel" ]; then on_foreign_runner "$rel" 0; fi
}
"""
def open_prep_script(cfg: Config, user_name: str, user_email: str) -> str:
    text = _script(cfg, USER_NAME=user_name, USER_EMAIL=user_email) + r"""
[ ! -L "$ROOT" ] || fail "root guard" "remote root $(home_display "$ROOT") is a symlink; refusing" "use the real path or remove the symlink"
mkdir -p "$ROOT" 2>/dev/null || fail "remote root" "could not create remote root $(home_display "$ROOT")" "check permissions on the remote home or set REMOTREE_ROOT to a writable directory"
emit home "$HOME"; emit root "$ROOT"; emit disk_avail_kb "$(disk_avail_kb "$ROOT")"
if [ -L "$GIT_DIR" ]; then fail "repo" "remote repo path $(home_display "$GIT_DIR") is a symlink; refusing" "remove the symlink or set REMOTREE_REPO_NAME to another key"; fi
if [ -e "$GIT_DIR" ]; then
  is_bare || fail "repo" "remote path $(home_display "$GIT_DIR") exists but is not a bare git repo" "move it aside or set REMOTREE_REPO_NAME to another key; refusing to clobber"
  is_managed || fail "repo" "remote path $(home_display "$GIT_DIR") is a bare git repo that remotree did not create (missing remotree.managed); refusing to adopt it" "set REMOTREE_REPO_NAME to another key or move that repository aside"
  emit repo_created 0
else
  out="$(git init --bare "$GIT_DIR" 2>&1)" || fail "repo" "git init --bare failed at $(home_display "$GIT_DIR"): $(oneline "$out")" "check that git is installed and the remote root is writable"
  git -C "$GIT_DIR" config remotree.managed true || fail "repo" "could not mark the new remote bare repo as managed" "check that $GIT_DIR/config is writable"
  emit repo_created 1
fi
for kv in "user.name:$USER_NAME" "user.email:$USER_EMAIL"; do
  key="${kv%%:*}"; val="${kv#*:}"
  [ -n "$(git -C "$GIT_DIR" config --get "$key" 2>/dev/null || true)" ] || git -C "$GIT_DIR" config "$key" "$val" || fail "repo" "could not set $key in the remote bare repo" "check that $GIT_DIR/config is writable"
done
emit base "$(git -C "$GIT_DIR" config --get remotree.base 2>/dev/null || true)"; emit git_dir "$(home_display "$GIT_DIR")"
WT_LIST="$(list_worktrees)"
while IFS="$sep" read -r wp wb flags; do [ -n "$wp" ] || continue; emit worktree "$(home_display "$wp")$sep$wb$sep$flags"; done <<< "$WT_LIST"
"""
    return text
def open_worktree_script(cfg: Config, branch: str, base: str) -> str:
    text = _script(cfg, BRANCH=branch, BASE=base) + r"""
WT="$WT_DIR/$BRANCH"
[ ! -L "$GIT_DIR" ] || fail "path guard" "remote repo path $(home_display "$GIT_DIR") is a symlink; refusing" "remove the symlink or use the real path"
is_bare || fail "repo" "remote bare repo $(home_display "$GIT_DIR") is missing" "rerun \`remotree open $BRANCH --from <ref>\`"
is_managed || fail "repo" "remote path $(home_display "$GIT_DIR") is not managed by remotree (missing remotree.managed); refusing to touch it" "set REMOTREE_REPO_NAME to another key or move that repository aside"
assert_under_root "$WT"
find_wt
if [ -n "$FOUND_AT" ] && [ "$WHERE_BRANCH" = "$WT" ] && [ -d "$WT" ]; then emit status existing; emit path "$(home_display "$WT")"; emit head "$(git -C "$WT" rev-parse HEAD 2>/dev/null || true)"; exit 0; fi
if [ -n "$WHERE_BRANCH" ] && [ "$WHERE_BRANCH" != "$WT" ]; then fail "worktree" "branch '$BRANCH' is already checked out at $(home_display "$WHERE_BRANCH")" "clean up that workspace first or choose another branch; existing worktrees are never moved"; fi
if [ -n "$FOUND_AT" ]; then
  [ "$FOUND_AT" = "$BRANCH" ] || fail "worktree" "$(home_display "$WT") is a registered worktree on branch '$FOUND_AT', not '$BRANCH'" "choose another branch name or clean up the existing worktree; nothing was moved"
  fail "worktree" "worktree registration exists at $(home_display "$WT") but its directory is missing" "repair it manually (git worktree prune in the bare repo) or run \`remotree cleanup $BRANCH --apply\`; nothing was reset or removed"
fi
[ ! -e "$WT" ] || fail "worktree" "remote path $(home_display "$WT") already exists but is not a registered worktree" "move it aside or choose another branch name; refusing to touch it"
git -C "$GIT_DIR" config remotree.base "$BASE" || fail "repo" "could not record remotree.base in the remote bare repo" "check that $GIT_DIR/config is writable"
parent="${WT%/*}"; mkdir -p -- "$parent" 2>/dev/null || fail "worktree" "could not create worktree directory $(home_display "$parent")" "check permissions under the remote root"
if git -C "$GIT_DIR" show-ref --verify --quiet "refs/heads/$BRANCH"; then
  out="$(git -C "$GIT_DIR" worktree add "$WT" "$BRANCH" 2>&1)" || fail "worktree" "git worktree add failed for $(home_display "$WT"): $(oneline "$out")" "inspect the remote repo and retry; nothing was forced or reset"
  emit status attached
else
  git -C "$GIT_DIR" rev-parse --verify --quiet "refs/remotes/origin/$BASE" >/dev/null 2>&1 || fail "base" "base ref refs/remotes/origin/$BASE is missing in the remote repo" "rerun \`remotree open $BRANCH --from <ref>\`; nothing was created"
  out="$(git -C "$GIT_DIR" worktree add --no-track -b "$BRANCH" "$WT" "refs/remotes/origin/$BASE" 2>&1)" || fail "worktree" "git worktree add failed for $(home_display "$WT"): $(oneline "$out")" "inspect the remote repo and retry; nothing was forced or reset"
  emit status created
fi
emit path "$(home_display "$WT")"; emit head "$(git -C "$WT" rev-parse HEAD 2>/dev/null || true)"
"""
    return text
def status_script(cfg: Config) -> str:
    agent_bin = ""
    if cfg.agent:
        try:
            parts = shlex.split(cfg.agent); agent_bin = parts[0] if parts else ""
        except ValueError:
            agent_bin = ""
    text = _script(cfg, AGENT_BIN=agent_bin) + _sh_runner_scan() + r"""
export GIT_OPTIONAL_LOCKS=0
emit root "$(home_display "$ROOT")"; emit disk_avail_kb "$(disk_avail_kb "$ROOT")"
gv="$(git --version 2>/dev/null || true)"; emit git_ok "$( [ -n "$gv" ] && printf 1 || printf 0 )"; emit git_version "$gv"
if have tmux; then emit tmux_ok 1; emit tmux_version "$(tmux -V 2>/dev/null || true)"; else emit tmux_ok 0; emit tmux_version ""; fi
if [ -n "$AGENT_BIN" ]; then ap="$(command -v -- "$AGENT_BIN" 2>/dev/null || true)"; emit agent_path "$( [ -n "$ap" ] && home_display "$ap" || true )"; else emit agent_path ""; fi
emit repo_path "$(home_display "$GIT_DIR")"; detect_repo; emit repo_exists "$REPO_EXISTS"; emit repo_bare "$REPO_BARE"; emit repo_managed "$( is_managed && printf 1 || printf 0 )"
base=""; [ "$REPO_BARE" = 1 ] && base="$(git -C "$GIT_DIR" config --get remotree.base 2>/dev/null || true)"; emit repo_base "$base"
if [ "$REPO_BARE" = 1 ]; then
  WT_LIST="$(list_worktrees)"
  while IFS="$sep" read -r wp wb flags; do
    case "$flags" in *,bare,*) continue ;; esac
    [ -n "$wp" ] || continue
    dc=0; ip=""; if [ -d "$wp" ]; then dc="$(dirty_count "$wp")"; ip="$(in_progress_of "$wp")"; else dc="missing"; fi
    emit worktree "$(home_display "$wp")$sep$wb$sep$flags$sep$dc$sep$ip"
  done <<< "$WT_LIST"
fi
if have tmux; then tmux list-sessions -F '#{session_name}' 2>/dev/null | while IFS= read -r s; do case "$s" in remotree-*) emit session "$s" ;; esac; done; fi
RUNNERS_DIR="$ROOT/runners/$REPO"; LOCKS_DIR="$ROOT/locks/$REPO"
emit runner_tree_symlink "$( [ -L "$ROOT/runners" ] || [ -L "$RUNNERS_DIR" ] && printf 1 || printf 0 )"
on_runner_candidate() {
  local rel="$1" lk=0
  if [ -e "$LOCKS_DIR/$rel.lock" ] || [ -L "$LOCKS_DIR/$rel.lock" ]; then lk=1; fi
  emit runner "$(home_display "$RUNNERS_DIR/$rel")$sep$rel$sep$lk"
}
on_foreign_runner() { emit foreign_runner "$(home_display "$RUNNERS_DIR/$1")$sep$1$sep$2"; }
if [ -d "$RUNNERS_DIR" ] && [ ! -L "$RUNNERS_DIR" ] && [ ! -L "$ROOT/runners" ]; then scan_runners "$RUNNERS_DIR" ""; fi
"""
    return text
def enter_script(cfg: Config, machine_id: str, branch: str, session: str, session_cmd: str, min_free_kb: int) -> str:
    text = _script(cfg, MACHINE=machine_id, BRANCH=branch, SESSION=session, SESSION_CMD=session_cmd)
    text += "MIN_FREE_KB=%d\n" % min_free_kb
    text += r"""
WT="$WT_DIR/$BRANCH"; assert_under_root "$WT"
is_bare || fail "workspace" "remote repository is missing for machine '$MACHINE'" "run \`remotree open $BRANCH\` first"
is_managed || fail "repo" "remote path $(home_display "$GIT_DIR") is not managed by remotree (missing remotree.managed); refusing to enter it" "set REMOTREE_REPO_NAME to another key or use \`remotree open $BRANCH\`"
find_wt
if [ "$FOUND_AT" != "$BRANCH" ] || [ "$WHERE_BRANCH" != "$WT" ] || [ ! -d "$WT" ]; then fail "workspace" "no remote worktree for branch '$BRANCH' on machine '$MACHINE'" "run \`remotree open $BRANCH\` first"; fi
have tmux || fail "tmux" "tmux is not installed on machine '$MACHINE'" "install tmux on the remote (or use \`remotree run -- <argv>\`; run does not need tmux)"
avail="$(disk_avail_kb "$WT")"
case "$avail" in ''|*[!0-9]*) ;; *) if [ "$avail" -lt "$MIN_FREE_KB" ]; then emit warning "low disk space: $((avail / 1048576)) GiB free on machine '$MACHINE' is below REMOTREE_MIN_FREE_GB"; fi ;; esac
if tmux has-session -t "=$SESSION" 2>/dev/null; then emit created 0; else
  tmux new-session -d -s "$SESSION" -c "$WT" "$SESSION_CMD" >/dev/null 2>&1 || fail "enter" "tmux new-session failed for session $SESSION" "check tmux on the remote (try \`tmux list-sessions\`) or use \`remotree run -- <argv>\`"
  tmux has-session -t "=$SESSION" 2>/dev/null || fail "enter" "tmux session $SESSION was not created" "check tmux on the remote or use \`remotree run -- <argv>\`"
  emit created 1
fi
emit session "$SESSION"; emit worktree "$(home_display "$WT")"; emit branch "$BRANCH"; emit status ok
"""
    return text
def stop_session_script(session: str) -> str:
    return _sh_preamble() + _bash_assign("SESSION", session) + r"""
if ! have tmux; then emit tmux_ok 0; emit stopped 0; emit reason "tmux is not installed"; exit 0; fi
emit tmux_ok 1
if tmux has-session -t "=$SESSION" 2>/dev/null; then
  if tmux kill-session -t "=$SESSION" >/dev/null 2>&1; then emit stopped 1; else emit stopped 0; emit reason "tmux kill-session failed"; fi
else emit stopped 0; emit reason "session was not running"; fi
"""
def send_precheck_script(cfg: Config, branch: str) -> str:
    text = _script(cfg, BRANCH=branch) + r"""
WT="$WT_DIR/$BRANCH"; assert_under_root "$WT"
is_bare || fail "send" "remote repository is missing" "run \`remotree open $BRANCH\` first; nothing was pushed"
is_managed || fail "send" "remote path $(home_display "$GIT_DIR") is not managed by remotree (missing remotree.managed)" "set REMOTREE_REPO_NAME to another key; nothing was pushed"
[ -d "$WT" ] || fail "send" "remote worktree $(home_display "$WT") is missing" "run \`remotree open $BRANCH\` first; nothing was pushed"
find_wt
if [ -n "$WHERE_BRANCH" ] && [ "$WHERE_BRANCH" != "$WT" ]; then fail "send" "branch '$BRANCH' is checked out at $(home_display "$WHERE_BRANCH"), not $(home_display "$WT")" "remove or clean up that worktree yourself, then open the workspace again; nothing was pushed"; fi
[ "$FOUND_AT" = "$BRANCH" ] || fail "send" "remote worktree $(home_display "$WT") is not checked out on branch '$BRANCH'" "run \`remotree open $BRANCH\` or check the remote worktree; nothing was pushed"
dc="$(dirty_count "$WT")"; ip="$(in_progress_of "$WT")"
if [ "$dc" = "error" ] || [ "$ip" = "error" ]; then fail "send" "remote worktree $(home_display "$WT") is broken (git cannot read its state)" "repair it (\`git worktree repair\`) or run \`remotree cleanup $BRANCH --apply\`; nothing was pushed"; fi
if [ "$dc" != "0" ] || [ -n "$ip" ]; then
  if [ -n "$ip" ]; then reason="in progress ($ip)"; else reason="dirty ($dc uncommitted entries)"; fi
  fail "send" "remote worktree $(home_display "$WT") is $reason" "commit or stash the remote changes (or run \`remotree enter\`), then retry; nothing was pushed"
fi
emit home "$HOME"; emit head "$(git -C "$WT" rev-parse HEAD 2>/dev/null || true)"; emit status clean
"""
    return text
def send_merge_script(cfg: Config, branch: str) -> str:
    text = _script(cfg, BRANCH=branch) + r"""
WT="$WT_DIR/$BRANCH"; assert_under_root "$WT"
if ! is_bare || [ ! -d "$WT" ]; then emit gate send; emit error "remote repository or worktree disappeared before the fast-forward"; emit next "the push may have updated refs/remotes/origin/$BRANCH; run \`remotree status\` and reopen the workspace; the worktree was not touched"; exit 1; fi
if ! is_managed; then emit gate send; emit error "remote path $(home_display "$GIT_DIR") is not managed by remotree (missing remotree.managed)"; emit next "the pushed commit stays in refs/remotes/origin/$BRANCH and the worktree was not touched; set REMOTREE_REPO_NAME to another key"; exit 1; fi
if ! git -C "$WT" rev-parse --git-dir >/dev/null 2>&1; then emit gate send; emit error "remote worktree $(home_display "$WT") is broken: git cannot read its git dir"; emit next "repair it (\`git worktree repair\`) or reopen the workspace; the pushed commit stays in refs/remotes/origin/$BRANCH and the worktree was not changed"; exit 1; fi
find_wt
if [ -n "$WHERE_BRANCH" ] && [ "$WHERE_BRANCH" != "$WT" ]; then emit gate send; emit error "branch '$BRANCH' moved to another worktree before the fast-forward"; emit next "run \`remotree status\`; the pushed commit stays in refs/remotes/origin/$BRANCH and the worktree was not touched"; exit 1; fi
if [ "$FOUND_AT" != "$BRANCH" ]; then emit gate send; emit error "remote worktree $(home_display "$WT") is no longer checked out on branch '$BRANCH'"; emit next "run \`remotree status\`; the pushed commit stays in refs/remotes/origin/$BRANCH and the worktree was not touched"; exit 1; fi
dc="$(dirty_count "$WT")"; ip="$(in_progress_of "$WT")"
if [ "$dc" = "error" ] || [ "$ip" = "error" ]; then emit gate send; emit error "remote worktree $(home_display "$WT") is broken: git cannot read its state"; emit next "repair it (\`git worktree repair\`) or reopen the workspace; the pushed commit stays in refs/remotes/origin/$BRANCH and the worktree was not changed"; exit 1; fi
if [ "$dc" != "0" ] || [ -n "$ip" ]; then emit gate send; emit error "remote worktree became dirty or in progress before the fast-forward (pushed commit is stored in refs/remotes/origin/$BRANCH)"; emit next "clean up the remote worktree, then run \`remotree send\` again; the worktree was not changed"; exit 1; fi
old="$(git -C "$WT" rev-parse HEAD 2>/dev/null || true)"
target="$(git -C "$GIT_DIR" rev-parse --verify --quiet "refs/remotes/origin/$BRANCH" 2>/dev/null || true)"
if [ -z "$target" ]; then emit gate send; emit error "remote tracking ref refs/remotes/origin/$BRANCH is missing after the push"; emit next "run \`remotree open $BRANCH\` again; the worktree was not changed"; exit 1; fi
if [ "$old" = "$target" ]; then emit status up_to_date; emit old "$old"; emit new "$target"; exit 0; fi
out="$(git -C "$WT" merge --ff-only "refs/remotes/origin/$BRANCH" 2>&1)"; rc=$?
if [ "$rc" != "0" ]; then
  emit status diverged; emit old "$old"; emit new "$target"; emit detail "$(oneline "$out")"
  emit gate send
  emit error "remote worktree could not fast-forward to refs/remotes/origin/$BRANCH (remote and local commits diverged)"
  emit next "run \`remotree bring\` to review the remote commits, reconcile (merge/rebase) locally, then \`remotree send\` again; the worktree was not changed"
  exit 1
fi
emit status merged; emit old "$old"; emit new "$(git -C "$WT" rev-parse HEAD 2>/dev/null || true)"
"""
    return text
def run_script(cfg: Config, machine_id: str, branch: str, argv: Sequence[str], min_free_kb: int) -> str:
    tokens = " ".join(shlex.quote(arg) for arg in argv)
    text = _script(cfg, _plain=True, MACHINE=machine_id, BRANCH=branch)
    text += "MIN_FREE_KB=%d\n" % min_free_kb
    text += r"""
WT="$WT_DIR/$BRANCH"; assert_under_root "$WT"
is_bare || fail "workspace" "remote repository is missing for machine '$MACHINE'" "run \`remotree open $BRANCH\` first"
is_managed || fail "repo" "remote path $(home_display "$GIT_DIR") is not managed by remotree (missing remotree.managed); refusing to run in it" "set REMOTREE_REPO_NAME to another key or use \`remotree open $BRANCH\`"
find_wt
if [ "$FOUND_AT" != "$BRANCH" ] || [ "$WHERE_BRANCH" != "$WT" ] || [ ! -d "$WT" ]; then fail "workspace" "no remote worktree for branch '$BRANCH' on machine '$MACHINE'" "run \`remotree open $BRANCH\` first"; fi
avail="$(disk_avail_kb "$WT")"
case "$avail" in ''|*[!0-9]*) ;; *) if [ "$avail" -lt "$MIN_FREE_KB" ]; then printf 'remotree: warning: [disk] %s GiB free on machine %s is below REMOTREE_MIN_FREE_GB; continuing (warning only)\n' "$((avail / 1048576))" "$MACHINE" >&2; fi ;; esac
cd -- "$WT" || fail "workspace" "could not enter $(home_display "$WT")" "inspect the remote worktree permissions"
argv=(__ARGV__)
exec "${argv[@]}"
"""
    return text.replace("__ARGV__", tokens)

def exec_prep_script(cfg: Config, user_name: str, user_email: str) -> str:
    """Ensure the managed hub exists (bare + remotree.managed) before a snapshot push."""
    text = _script(cfg, USER_NAME=user_name, USER_EMAIL=user_email) + r"""
[ ! -L "$ROOT" ] || fail "root guard" "remote root $(home_display "$ROOT") is a symlink; refusing" "use the real path or remove the symlink"
mkdir -p "$ROOT" 2>/dev/null || fail "remote root" "could not create remote root $(home_display "$ROOT")" "check permissions on the remote home or set REMOTREE_ROOT to a writable directory"
emit home "$HOME"; emit root "$ROOT"; emit disk_avail_kb "$(disk_avail_kb "$ROOT")"
if [ -L "$GIT_DIR" ]; then fail "repo" "remote repo path $(home_display "$GIT_DIR") is a symlink; refusing" "remove the symlink or set REMOTREE_REPO_NAME to another key"; fi
if [ -e "$GIT_DIR" ]; then
  is_bare || fail "repo" "remote path $(home_display "$GIT_DIR") exists but is not a bare git repo" "move it aside or set REMOTREE_REPO_NAME to another key; refusing to clobber"
  is_managed || fail "repo" "remote path $(home_display "$GIT_DIR") is a bare git repo that remotree did not create (missing remotree.managed); refusing to adopt it" "set REMOTREE_REPO_NAME to another key or move that repository aside"
  emit repo_created 0
else
  out="$(git init --bare "$GIT_DIR" 2>&1)" || fail "repo" "git init --bare failed at $(home_display "$GIT_DIR"): $(oneline "$out")" "check that git is installed and the remote root is writable"
  git -C "$GIT_DIR" config remotree.managed true || fail "repo" "could not mark the new remote bare repo as managed" "check that $GIT_DIR/config is writable"
  emit repo_created 1
fi
for kv in "user.name:$USER_NAME" "user.email:$USER_EMAIL"; do
  key="${kv%%:*}"; val="${kv#*:}"
  [ -n "$(git -C "$GIT_DIR" config --get "$key" 2>/dev/null || true)" ] || git -C "$GIT_DIR" config "$key" "$val" || fail "repo" "could not set $key in the remote bare repo" "check that $GIT_DIR/config is writable"
done
emit git_dir "$(home_display "$GIT_DIR")"; emit status ok
"""
    return text
def exec_run_script(cfg: Config, machine_id: str, snapshot: str, runner_key: str, argv: Sequence[str], env_pairs: Sequence[Tuple[str, str]] = ()) -> str:
    """Update/create the warm runner under a per-runner mkdir lock, then run argv.

    Setup failures exit REMOTE_SETUP_EXIT (distinct from the command's own code);
    the command's exit code is preserved and the lock is released by an EXIT trap.
    """
    tokens = " ".join(shlex.quote(arg) for arg in argv)
    pre = (_bash_assign("PLAIN_ERRORS", "1") + _bash_assign("REMOTE_SETUP_EXIT", str(REMOTE_SETUP_EXIT))
           + "fail() { printf 'remotree: error: [%s] %s\\nnext: %s\\n' \"$1\" \"$2\" \"$3\" >&2; exit \"$REMOTE_SETUP_EXIT\"; }\n")
    text = _path_header(cfg.root_raw, cfg.repo_key, pre)
    for key, value in sorted({"MACHINE": machine_id, "SNAPSHOT": snapshot, "RUNNER_KEY": runner_key}.items()):
        text += _bash_assign(key, value)
    text += r"""
RUNNERS_DIR="$ROOT/runners/$REPO"
LOCKS_DIR="$ROOT/locks/$REPO"
RUNNER="$RUNNERS_DIR/$RUNNER_KEY"
LOCK_DIR="$LOCKS_DIR/$RUNNER_KEY.lock"
assert_under_root "$RUNNER"
assert_under_root "$LOCK_DIR"
if [ -L "$GIT_DIR" ]; then fail "path guard" "remote repo path $(home_display "$GIT_DIR") is a symlink; refusing" "remove the symlink or use the real path"; fi
is_bare || fail "workspace" "remote hub $(home_display "$GIT_DIR") is missing on machine '$MACHINE'" "retry \`remotree exec\` or \`remotree open <branch>\`; nothing was run"
is_managed || fail "repo" "remote path $(home_display "$GIT_DIR") is not managed by remotree (missing remotree.managed); refusing to run in it" "set REMOTREE_REPO_NAME to another key or move that repository aside; nothing was run"
if ! mkdir -p -- "${LOCK_DIR%/*}" 2>/dev/null; then fail "runner" "could not create lock directory $(home_display "${LOCK_DIR%/*}")" "check permissions under the remote root and retry; nothing was run"; fi
if ! mkdir -- "$LOCK_DIR" 2>/dev/null; then
  if [ -d "$LOCK_DIR" ] && [ ! -L "$LOCK_DIR" ]; then fail "runner" "runner '$RUNNER_KEY' on machine '$MACHINE' is busy: another remote command is running; try another machine or wait" "wait for the running command to finish and retry, or pass -m <other>; the lock was not taken over and nothing was run"; fi
  fail "runner" "could not create runner lock $(home_display "$LOCK_DIR")" "check permissions under the remote root and retry; nothing was run"
fi
release_lock() { rmdir -- "$LOCK_DIR" 2>/dev/null || true; }
trap release_lock EXIT
trap 'release_lock; exit 130' INT
trap 'release_lock; exit 143' TERM
trap 'release_lock; exit 129' HUP
runner_ok=0
if [ -e "$RUNNER" ] || [ -L "$RUNNER" ]; then
  if [ -L "$RUNNER" ]; then fail "runner" "remote runner path $(home_display "$RUNNER") is a symlink; refusing" "remove the symlink or run \`remotree cleanup\`; nothing was run"; fi
  [ -d "$RUNNER" ] || fail "runner" "remote runner path $(home_display "$RUNNER") exists but is not a directory; refusing to touch it" "move it aside or choose another branch; nothing was run"
  if [ ! -f "$RUNNER/.remotree-runner" ] || [ -L "$RUNNER/.remotree-runner" ]; then fail "runner" "remote path $(home_display "$RUNNER") exists but is not a remotree runner (missing .remotree-runner); refusing to touch it" "move it aside or run \`remotree cleanup\`; nothing was run"; fi
  grep -qxF "repo=$REPO" "$RUNNER/.remotree-runner" 2>/dev/null || fail "runner" "remote runner $(home_display "$RUNNER") has an unrecognized .remotree-runner marker; refusing to touch it" "move it aside or run \`remotree cleanup\`; nothing was run"
  origin="$(git -C "$RUNNER" config --get remote.origin.url 2>/dev/null || true)"
  [ "$origin" = "$GIT_DIR" ] || fail "runner" "remote runner $(home_display "$RUNNER") does not point at the managed hub $(home_display "$GIT_DIR") (origin: ${origin:-unset}); refusing to touch it" "move it aside or run \`remotree cleanup\`; nothing was run"
  git -C "$RUNNER" rev-parse --git-dir >/dev/null 2>&1 || fail "runner" "remote runner $(home_display "$RUNNER") is not a readable git checkout; refusing to touch it" "run \`remotree cleanup\` to remove the disposable runner and retry; nothing was run"
  runner_ok=1
fi
if [ "$runner_ok" = 1 ]; then
  out="$(git -C "$RUNNER" fetch --quiet --no-tags origin "refs/remotree/snapshots/$SNAPSHOT" 2>&1)" || fail "snapshot" "snapshot $SNAPSHOT was not found in the remote hub on machine '$MACHINE': $(oneline "$out")" "check the push and retry \`remotree exec\`; nothing was run"
  out="$(git -C "$RUNNER" reset --hard --quiet FETCH_HEAD 2>&1)" || fail "runner" "could not update runner $(home_display "$RUNNER") to snapshot $SNAPSHOT: $(oneline "$out")" "run \`remotree cleanup\` to remove the disposable runner and retry; nothing was run"
  out="$(git -C "$RUNNER" clean -fd --quiet 2>&1)" || fail "runner" "could not clean untracked files in runner $(home_display "$RUNNER"): $(oneline "$out")" "inspect the runner manually or run \`remotree cleanup\`; nothing was run"
else
  mkdir -p -- "${RUNNER%/*}" 2>/dev/null || fail "runner" "could not create runner parent $(home_display "${RUNNER%/*}")" "check permissions under the remote root; nothing was run"
  out="$(git clone --no-checkout --quiet "$GIT_DIR" "$RUNNER" 2>&1)" || { rmdir -- "$RUNNER" 2>/dev/null || true; fail "runner" "could not create runner $(home_display "$RUNNER") from hub $(home_display "$GIT_DIR"): $(oneline "$out")" "check git and permissions under the remote root; nothing was run"; }
  git -C "$RUNNER" remote set-url origin "$GIT_DIR" >/dev/null 2>&1 || fail "runner" "could not set the runner origin to the managed hub $(home_display "$GIT_DIR")" "run \`remotree cleanup\` and retry; nothing was run"
  if [ -d "$RUNNER/.git/info" ] && [ ! -L "$RUNNER/.git/info" ]; then :; else mkdir -p -- "$RUNNER/.git/info" 2>/dev/null || fail "runner" "could not prepare runner metadata at $(home_display "$RUNNER/.git/info")" "check permissions under the remote root; nothing was run"; fi
  if ! grep -qxF ".remotree-runner" "$RUNNER/.git/info/exclude" 2>/dev/null; then printf '%s\n' ".remotree-runner" >> "$RUNNER/.git/info/exclude" || fail "runner" "could not exclude the runner marker from runner git state" "check permissions under the remote root; nothing was run"; fi
  if ! printf 'remotree-runner\nrepo=%s\n' "$REPO" > "$RUNNER/.remotree-runner" 2>/dev/null; then fail "runner" "could not write the runner marker at $(home_display "$RUNNER/.remotree-runner")" "check permissions under the remote root; nothing was run"; fi
  out="$(git -C "$RUNNER" fetch --quiet --no-tags origin "refs/remotree/snapshots/$SNAPSHOT" 2>&1)" || fail "snapshot" "snapshot $SNAPSHOT was not found in the remote hub on machine '$MACHINE': $(oneline "$out")" "check the push and retry \`remotree exec\`; nothing was run"
  out="$(git -C "$RUNNER" checkout --quiet --detach FETCH_HEAD 2>&1)" || fail "runner" "could not check out snapshot $SNAPSHOT in runner $(home_display "$RUNNER"): $(oneline "$out")" "run \`remotree cleanup\` to remove the disposable runner and retry; nothing was run"
fi
cd -- "$RUNNER" || fail "runner" "could not enter runner $(home_display "$RUNNER")" "inspect the remote runner permissions; nothing was run"
set -- __ARGV__
"""
    if env_pairs:
        exports = "".join("  export %s=%s\n" % (key, shlex.quote(value)) for key, value in env_pairs)
        text += "(\n%s  \"$@\"\n)\n" % exports
    else:
        text += "\"$@\"\n"
    text += "rc=$?\nexit \"$rc\"\n"
    return text.replace("__ARGV__", tokens)

def cleanup_inspect_script(cfg: Config, machine_id: str) -> str:
    text = _script(cfg, MACHINE=machine_id) + _sh_runner_scan() + r"""
export GIT_OPTIONAL_LOCKS=0
emit root "$(home_display "$ROOT")"; emit repo_key "$REPO"; emit git_dir "$(home_display "$GIT_DIR")"; emit wt_dir "$(home_display "$WT_DIR")"
emit root_symlink "$( [ -L "$ROOT" ] && printf 1 || printf 0 )"
tree_link=0; if [ -L "$ROOT" ] || [ -L "$ROOT/worktrees" ] || [ -L "$WT_DIR" ]; then tree_link=1; fi; emit tree_symlink "$tree_link"
detect_repo; emit repo_exists "$REPO_EXISTS"; emit repo_bare "$REPO_BARE"; emit repo_managed "$( is_managed && printf 1 || printf 0 )"
emit git_dir_symlink "$( [ -L "$GIT_DIR" ] && printf 1 || printf 0 )"
base=""; [ "$REPO_BARE" = 1 ] && base="$(git -C "$GIT_DIR" config --get remotree.base 2>/dev/null || true)"; emit repo_base "$base"
if [ "$REPO_BARE" = 1 ]; then
  WT_LIST="$(list_worktrees)"
  while IFS="$sep" read -r wp wb flags; do
    case "$flags" in *,bare,*) continue ;; esac
    [ -n "$wp" ] || continue
    dc=0; ip=""; ig=0; if [ -d "$wp" ]; then dc="$(dirty_count "$wp")"; ip="$(in_progress_of "$wp")"; ig="$(ignored_count "$wp")"; fi
    inroot=0; rel=""; case "$wp" in "$WT_DIR"/*) inroot=1; rel="${wp#"$WT_DIR"/}" ;; esac
    link=0; link_in_path "$wp" && link=1
    emit worktree "$(home_display "$wp")$sep$wb$sep$flags$sep$dc$sep$ip$sep$inroot$sep$rel$sep$link$sep$ig"
  done <<< "$WT_LIST"
  git -C "$GIT_DIR" for-each-ref --format='%(refname:short)' refs/heads 2>/dev/null | while IFS= read -r b; do [ -n "$b" ] && emit branch "$b"; done
fi
if have tmux; then emit tmux_ok 1; tmux list-sessions -F '#{session_name}' 2>/dev/null | while IFS= read -r s; do case "$s" in remotree-*) emit session "$s" ;; esac; done; else emit tmux_ok 0; fi
RUNNERS_DIR="$ROOT/runners/$REPO"; LOCKS_DIR="$ROOT/locks/$REPO"
emit runner_tree_symlink "$( [ -L "$ROOT/runners" ] || [ -L "$RUNNERS_DIR" ] && printf 1 || printf 0 )"
emit lock_tree_symlink "$( [ -L "$ROOT/locks" ] || [ -L "$LOCKS_DIR" ] && printf 1 || printf 0 )"
on_runner_candidate() {
  local rel="$1" rp="$RUNNERS_DIR/$1" link=0 lock=0 state="owned" reason="" marker_ok=0 git_ok=0 origin_ok=0 origin=""
  link_in_path "$rp" && link=1
  if [ "$link" = 1 ]; then state="unsafe"; reason="symlink in path"; fi
  if [ -f "$rp/.remotree-runner" ] && [ ! -L "$rp/.remotree-runner" ] && grep -qxF "repo=$REPO" "$rp/.remotree-runner" 2>/dev/null; then marker_ok=1; fi
  if [ "$marker_ok" != 1 ]; then state="unsafe"; [ -n "$reason" ] || reason="unrecognized runner marker"; fi
  if git -C "$rp" rev-parse --git-dir >/dev/null 2>&1; then git_ok=1; fi
  if [ "$git_ok" != 1 ]; then state="unsafe"; [ -n "$reason" ] || reason="not a readable git checkout"; fi
  origin="$(git -C "$rp" config --get remote.origin.url 2>/dev/null || true)"
  if [ "$git_ok" = 1 ] && [ "$origin" = "$GIT_DIR" ]; then origin_ok=1; fi
  if [ "$git_ok" = 1 ] && [ "$origin_ok" != 1 ]; then state="unsafe"; [ -n "$reason" ] || reason="origin does not match the managed hub"; fi
  if [ -e "$LOCKS_DIR/$rel.lock" ] || [ -L "$LOCKS_DIR/$rel.lock" ]; then lock=1; fi
  emit runner "$(home_display "$rp")$sep$rel$sep$state$sep$link$sep$lock$sep$reason"
}
on_foreign_runner() { emit foreign_runner "$(home_display "$RUNNERS_DIR/$1")$sep$1$sep$2"; }
if [ -d "$RUNNERS_DIR" ] && [ ! -L "$RUNNERS_DIR" ] && [ ! -L "$ROOT/runners" ]; then scan_runners "$RUNNERS_DIR" ""; fi
if [ -d "$LOCKS_DIR" ] && [ ! -L "$LOCKS_DIR" ] && [ ! -L "$ROOT/locks" ]; then
  find "$LOCKS_DIR" -name '*.lock' -print 2>/dev/null | while IFS= read -r lp; do
    [ -n "$lp" ] || continue
    emit lock "$(home_display "$lp")$sep${lp#"$LOCKS_DIR"/}"
  done
fi
emit status ok
"""
    return text
def cleanup_apply_script(cfg: Config, machine_id: str, target_branches: Sequence[str], sessions: Sequence[str], discard_dirty: bool, remove_repo: bool, target_runners: Sequence[str] = (), scope_branch: Optional[str] = None) -> str:
    text = _script(cfg, MACHINE=machine_id, TARGET_BRANCHES="\n".join(target_branches), TARGET_SESSIONS="\n".join(sessions), TARGET_RUNNERS="\n".join(target_runners), SCOPE_BRANCH=scope_branch or "") + _sh_runner_scan()
    text += "DISCARD_DIRTY=%d\nREMOVE_REPO=%d\n" % (1 if discard_dirty else 0, 1 if remove_repo else 0)
    text += r"""
block=0; blockers=""
add_blocker() { blockers="${blockers}blocker	$1
"; block=1; }
RUNNERS_DIR="$ROOT/runners/$REPO"; LOCKS_DIR="$ROOT/locks/$REPO"
in_target_runners() {
  local want="$1" tr
  while IFS= read -r tr; do [ -n "$tr" ] || continue; [ "$tr" = "$want" ] && return 0; done <<< "$TARGET_RUNNERS"
  return 1
}
on_runner_candidate() {
  local rel="$1" disp
  in_target_runners "$rel" && return 0
  if [ "$REMOVE_REPO" = 1 ]; then disp="$(home_display "$RUNNERS_DIR/$rel")"; add_blocker "runner $disp remains and is not targeted by this cleanup; refusing --remove-repo while it exists"; fi
}
on_foreign_runner() {
  local rel="$1" link="$2" disp
  if [ "$REMOVE_REPO" = 1 ]; then
    disp="$(home_display "$RUNNERS_DIR/$rel")"
    if [ "$link" = 1 ]; then add_blocker "path $disp under the runner directory is a symlink; refusing cleanup"; else add_blocker "path $disp under the runner directory is not a tool-owned runner; refusing --remove-repo while it exists"; fi
  fi
}
if [ -L "$ROOT" ]; then add_blocker "remote root $(home_display "$ROOT") is a symlink; refusing cleanup"; fi
if [ -L "$ROOT/worktrees" ] || [ -L "$WT_DIR" ]; then add_blocker "worktree directory under $(home_display "$ROOT") is a symlink; refusing cleanup"; fi
if [ -L "$ROOT/runners" ] || [ -L "$RUNNERS_DIR" ]; then add_blocker "runner directory under $(home_display "$ROOT") is a symlink; refusing cleanup"; fi
if [ -L "$ROOT/locks" ] || [ -L "$LOCKS_DIR" ]; then add_blocker "lock directory under $(home_display "$ROOT") is a symlink; refusing cleanup"; fi
detect_repo
if [ "$REPO_EXISTS" = 1 ] && [ -L "$GIT_DIR" ]; then add_blocker "remote path $(home_display "$GIT_DIR") is a symlink; refusing cleanup"; elif [ "$REPO_EXISTS" = 1 ] && [ "$REPO_BARE" != 1 ]; then add_blocker "remote path $(home_display "$GIT_DIR") exists but is not a bare git repo; refusing cleanup"; elif [ "$REPO_BARE" = 1 ] && ! is_managed; then add_blocker "remote path $(home_display "$GIT_DIR") is not managed by remotree (missing remotree.managed); refusing to touch it"; fi
WT_LIST=""; [ "$REPO_BARE" = 1 ] && WT_LIST="$(list_worktrees)"
check_targets=""
while IFS= read -r br; do
  [ -n "$br" ] || continue
  WT="$WT_DIR/$br"; BRANCH="$br"
  if [ -L "$ROOT" ]; then add_blocker "remote root is a symlink; refusing to remove $(home_display "$WT")"; continue; fi
  case "$WT" in "$ROOT"/*) ;; *) add_blocker "calculated worktree path is outside the remote root; refusing"; continue ;; esac
  if link_in_path "$WT"; then add_blocker "refusing a symlink in the path of $(home_display "$WT")"; continue; fi
  find_wt
  if [ "$REPO_BARE" != 1 ]; then add_blocker "remote bare repo is missing; cannot remove worktree for branch '$br'"; continue; fi
  if [ -n "$WHERE_BRANCH" ] && [ "$WHERE_BRANCH" != "$WT" ]; then add_blocker "branch '$br' is checked out at $(home_display "$WHERE_BRANCH"); refusing to touch it"; continue; fi
  if [ "$FOUND_AT" != "$br" ]; then add_blocker "expected worktree $(home_display "$WT") for branch '$br' is not registered; refusing to remove it"; continue; fi
  if [ "$LOCKED" = 1 ]; then add_blocker "worktree $(home_display "$WT") is locked; unlock it manually before cleanup"; continue; fi
  if [ -d "$WT" ]; then
    dc="$(dirty_count "$WT")"; ip="$(in_progress_of "$WT")"; ig="$(ignored_count "$WT")"
    if [ "$dc" = "error" ] || [ "$ip" = "error" ] || [ "$ig" = "error" ]; then add_blocker "worktree $(home_display "$WT") is broken (git cannot read its state); repair it or remove it manually"; continue; fi
    if [ "$dc" != "0" ] || [ -n "$ip" ] || [ "$ig" != "0" ]; then
      if [ "$DISCARD_DIRTY" = 1 ]; then check_targets="${check_targets}force$sep$br
"; else
        if [ "$dc" != "0" ] || [ -n "$ip" ]; then
          if [ -n "$ip" ]; then reason="in progress ($ip)"; else reason="dirty ($dc uncommitted entries)"; fi
          add_blocker "worktree $(home_display "$WT") is $reason; commit or stash, or pass --discard-dirty with --apply (uncommitted work is lost)"
        fi
        if [ "$ig" != "0" ]; then add_blocker "worktree $(home_display "$WT") has $ig ignored entries that cleanup would delete; move them out or pass --discard-dirty with --apply (ignored work is lost)"; fi
      fi
    else check_targets="${check_targets}clean$sep$br
"; fi
  else check_targets="${check_targets}missing$sep$br
"; fi
done <<< "$TARGET_BRANCHES"
check_runners=""
while IFS= read -r tr; do
  [ -n "$tr" ] || continue
  RUNNER="$RUNNERS_DIR/$tr"; LOCK_DIR="$LOCKS_DIR/$tr.lock"
  if [ -L "$ROOT" ]; then add_blocker "remote root is a symlink; refusing to remove runner $(home_display "$RUNNER")"; continue; fi
  case "$RUNNER" in "$RUNNERS_DIR"/*) ;; *) add_blocker "calculated runner path is outside the runner directory; refusing"; continue ;; esac
  case "/$RUNNER/" in */../*|*/./*) add_blocker "calculated runner path contains '.' or '..' segments; refusing"; continue ;; esac
  if link_in_path "$RUNNER"; then add_blocker "refusing a symlink in the path of $(home_display "$RUNNER")"; continue; fi
  if [ -L "$RUNNER" ]; then add_blocker "runner path $(home_display "$RUNNER") is a symlink; refusing to remove it"; continue; fi
  if [ ! -d "$RUNNER" ]; then add_blocker "expected runner $(home_display "$RUNNER") is missing; refusing to remove it"; continue; fi
  if [ ! -f "$RUNNER/.remotree-runner" ] || [ -L "$RUNNER/.remotree-runner" ] || ! grep -qxF "repo=$REPO" "$RUNNER/.remotree-runner" 2>/dev/null; then add_blocker "runner $(home_display "$RUNNER") is not a tool-owned runner for this repo; refusing to remove it"; continue; fi
  origin="$(git -C "$RUNNER" config --get remote.origin.url 2>/dev/null || true)"
  if [ "$origin" != "$GIT_DIR" ]; then add_blocker "runner $(home_display "$RUNNER") does not point at the managed hub $(home_display "$GIT_DIR"); refusing to remove it"; continue; fi
  if [ -e "$LOCK_DIR" ] || [ -L "$LOCK_DIR" ]; then add_blocker "runner $(home_display "$RUNNER") is busy (lock $(home_display "$LOCK_DIR") is held); wait for the running command to finish before cleanup"; continue; fi
  check_runners="${check_runners}clean$sep$tr
"
done <<< "$TARGET_RUNNERS"
LOCK_LIST=""
if [ -d "$LOCKS_DIR" ] && [ ! -L "$LOCKS_DIR" ] && [ ! -L "$ROOT/locks" ]; then LOCK_LIST="$(find "$LOCKS_DIR" -name '*.lock' -print 2>/dev/null || true)"; fi
while IFS= read -r lp; do
  [ -n "$lp" ] || continue
  lrel="${lp#"$LOCKS_DIR"/}"; lrel="${lrel%.lock}"
  if in_target_runners "$lrel"; then continue; fi
  if [ -n "$SCOPE_BRANCH" ]; then
    [ "$lrel" = "$SCOPE_BRANCH" ] || continue
    add_blocker "runner lock $(home_display "$lp") exists for branch '$SCOPE_BRANCH' (a command may be running, or a stale lock remains); wait or remove it manually before cleanup"
  else
    add_blocker "runner lock $(home_display "$lp") exists (a command may be running, or a stale lock remains); wait or remove it manually before cleanup"
  fi
done <<< "$LOCK_LIST"
if [ "$REMOVE_REPO" = 1 ]; then
  if [ "$REPO_EXISTS" = 1 ] && [ "$REPO_BARE" != 1 ]; then add_blocker "remote path $(home_display "$GIT_DIR") is not a bare git repo; refusing --remove-repo"; fi
  if [ -d "$RUNNERS_DIR" ] && [ ! -L "$RUNNERS_DIR" ] && [ ! -L "$ROOT/runners" ]; then scan_runners "$RUNNERS_DIR" ""; fi
  if [ "$REPO_BARE" = 1 ]; then
    while IFS="$sep" read -r wp wb flags; do
      case "$flags" in *,bare,*) continue ;; esac
      [ -n "$wp" ] || continue
      keep=0
      while IFS="$sep" read -r state br; do [ -n "$br" ] || continue; [ "$wp" = "$WT_DIR/$br" ] && keep=1; done <<< "$check_targets"
      [ "$keep" = 1 ] || add_blocker "worktree $(home_display "$wp") remains and is not tool-owned; refusing --remove-repo while it exists"
    done <<< "$WT_LIST"
  fi
fi
while IFS= read -r s; do [ -n "$s" ] || continue; case "$s" in remotree-*) ;; *) add_blocker "refusing to kill non-remotree tmux session '$s'"; continue ;; esac; done <<< "$TARGET_SESSIONS"
if [ "$block" = 1 ]; then printf '%s' "$blockers"; emit status blocked; exit 0; fi
ACQUIRED_LOCKS=""
release_acquired_locks() {
  local lp
  while IFS= read -r lp; do [ -n "$lp" ] || continue; rmdir -- "$lp" 2>/dev/null || true; done <<< "$ACQUIRED_LOCKS"
  ACQUIRED_LOCKS=""
}
trap release_acquired_locks EXIT
trap 'release_acquired_locks; exit 130' INT
trap 'release_acquired_locks; exit 143' TERM
trap 'release_acquired_locks; exit 129' HUP
while IFS= read -r tr; do
  [ -n "$tr" ] || continue
  LOCK_DIR="$LOCKS_DIR/$tr.lock"
  if ! mkdir -p -- "${LOCK_DIR%/*}" 2>/dev/null; then fail "cleanup" "could not create lock directory $(home_display "${LOCK_DIR%/*}")" "check permissions under the remote root; nothing was removed"; fi
  if ! mkdir -- "$LOCK_DIR" 2>/dev/null; then fail "cleanup" "runner '$tr' became busy (lock $(home_display "$LOCK_DIR") appeared before removal); nothing was removed" "wait for the running command to finish and rerun cleanup"; fi
  ACQUIRED_LOCKS="${ACQUIRED_LOCKS}${LOCK_DIR}
"
done <<< "$TARGET_RUNNERS"
if [ -n "$TARGET_SESSIONS" ]; then
  if ! have tmux; then emit warning "tmux is not installed; no sessions were killed"; else
    while IFS= read -r s; do
      [ -n "$s" ] || continue
      if tmux has-session -t "=$s" 2>/dev/null; then
        if tmux kill-session -t "=$s" >/dev/null 2>&1; then emit session_killed "$s"; else fail "cleanup" "could not kill tmux session $s" "kill it manually (tmux kill-session -t =$s) and rerun cleanup"; fi
      else emit session_absent "$s"; fi
    done <<< "$TARGET_SESSIONS"
  fi
fi
prune_parents() {
  local p="${1%/*}"
  while [ -n "$p" ] && [ "$p" != "$WT_DIR" ] && [ "$p" != "$ROOT" ]; do
    case "$p" in "$WT_DIR"/*) rmdir "$p" 2>/dev/null || break; emit dir_removed "$(home_display "$p")" ;; *) break ;; esac
    p="${p%/*}"
  done
}
prune_lock_parents() {
  local p="${1%/*}"
  while [ -n "$p" ] && [ "$p" != "$LOCKS_DIR" ] && [ "$p" != "$ROOT" ]; do
    case "$p" in "$LOCKS_DIR"/*) rmdir "$p" 2>/dev/null || break; emit dir_removed "$(home_display "$p")" ;; *) break ;; esac
    p="${p%/*}"
  done
}
prune_runner_parents() {
  local p="${1%/*}"
  while [ -n "$p" ] && [ "$p" != "$RUNNERS_DIR" ] && [ "$p" != "$ROOT" ]; do
    case "$p" in "$RUNNERS_DIR"/*) rmdir "$p" 2>/dev/null || break; emit dir_removed "$(home_display "$p")" ;; *) break ;; esac
    p="${p%/*}"
  done
}
removed=0; missing=0
while IFS="$sep" read -r state br; do
  [ -n "$br" ] || continue
  WT="$WT_DIR/$br"
  if [ "$state" = "missing" ]; then missing=$((missing + 1)); emit worktree_missing "$(home_display "$WT")"; prune_parents "$WT"; continue; fi
  if [ "$state" = "force" ]; then
    out="$(git -C "$GIT_DIR" worktree remove --force "$WT" 2>&1)" || fail "cleanup" "forced removal of dirty worktree $(home_display "$WT") failed: $(oneline "$out")" "inspect the worktree manually; no branch was deleted"
    emit worktree_removed "$(home_display "$WT")"; emit worktree_discarded "$(home_display "$WT")"
  else
    out="$(git -C "$GIT_DIR" worktree remove "$WT" 2>&1)" || fail "cleanup" "git worktree remove failed for $(home_display "$WT"): $(oneline "$out")" "inspect the worktree manually; no branch was deleted"
    emit worktree_removed "$(home_display "$WT")"
  fi
  prune_parents "$WT"
  removed=$((removed + 1))
done <<< "$check_targets"
if [ "$REPO_BARE" = 1 ]; then
  git -C "$GIT_DIR" worktree prune >/dev/null 2>&1 || true; emit pruned 1
  if [ "$removed" != "0" ] || [ "$missing" != "0" ]; then rmdir "$WT_DIR" 2>/dev/null && emit dir_removed "$(home_display "$WT_DIR")" || true; fi
  if [ "$removed" != "0" ] || [ "$missing" != "0" ]; then rmdir "$ROOT/worktrees" 2>/dev/null && emit dir_removed "$(home_display "$ROOT/worktrees")" || true; fi
fi
removed_runners=0
while IFS= read -r tr; do
  [ -n "$tr" ] || continue
  RUNNER="$RUNNERS_DIR/$tr"; LOCK_DIR="$LOCKS_DIR/$tr.lock"
  if link_in_path "$RUNNER" || [ -L "$RUNNER" ] || [ ! -d "$RUNNER" ] || [ ! -f "$RUNNER/.remotree-runner" ] || [ -L "$RUNNER/.remotree-runner" ] || ! grep -qxF "repo=$REPO" "$RUNNER/.remotree-runner" 2>/dev/null; then fail "cleanup" "runner $(home_display "$RUNNER") changed before removal; refusing to remove it" "inspect the runner path and rerun cleanup"; fi
  origin="$(git -C "$RUNNER" config --get remote.origin.url 2>/dev/null || true)"
  if [ "$origin" != "$GIT_DIR" ]; then fail "cleanup" "runner $(home_display "$RUNNER") no longer points at the managed hub $(home_display "$GIT_DIR"); refusing to remove it" "inspect the runner path and rerun cleanup"; fi
  rm -rf -- "$RUNNER" || fail "cleanup" "could not remove runner $(home_display "$RUNNER")" "inspect permissions under the remote root and rerun cleanup"
  emit runner_removed "$(home_display "$RUNNER")"
  removed_runners=$((removed_runners + 1))
  rmdir -- "$LOCK_DIR" 2>/dev/null || true
  prune_lock_parents "$LOCK_DIR"
  prune_runner_parents "$RUNNER"
done <<< "$TARGET_RUNNERS"
rmdir "$RUNNERS_DIR" 2>/dev/null && emit dir_removed "$(home_display "$RUNNERS_DIR")" || true
rmdir "$ROOT/runners" 2>/dev/null && emit dir_removed "$(home_display "$ROOT/runners")" || true
rmdir "$LOCKS_DIR" 2>/dev/null && emit dir_removed "$(home_display "$LOCKS_DIR")" || true
rmdir "$ROOT/locks" 2>/dev/null && emit dir_removed "$(home_display "$ROOT/locks")" || true
if [ "$REMOVE_REPO" = 1 ]; then
  if [ "$REPO_EXISTS" != 1 ]; then emit repo_absent "$(home_display "$GIT_DIR")"; else
    [ ! -L "$GIT_DIR" ] || fail "cleanup" "refusing to remove symlinked repo path" "remove the symlink yourself"
    is_bare || fail "cleanup" "remote path is not a bare git repo; refusing --remove-repo" "inspect it manually"
    remaining=""; WT_LIST="$(list_worktrees)"
    while IFS="$sep" read -r wp wb flags; do
      [ -n "$wp" ] || continue
      case "$flags" in *,bare,*) continue ;; esac
      remaining="$(printf '%s%s\n' "$remaining" "$wp")"
    done <<< "$WT_LIST"
    [ -z "$remaining" ] || fail "cleanup" "worktrees remain at $(oneline "$remaining"); refusing --remove-repo" "remove or clean up those worktrees first; nothing was deleted"
    if [ -d "$RUNNERS_DIR" ] && [ ! -L "$RUNNERS_DIR" ]; then
      left="$(find "$RUNNERS_DIR" -mindepth 1 -print 2>/dev/null | head -n 1)"
      [ -z "$left" ] || fail "cleanup" "paths remain under $(home_display "$RUNNERS_DIR") (first: $(home_display "$left")); refusing --remove-repo" "remove or clean up those paths first; the bare repo was not removed"
    fi
    if [ -d "$LOCKS_DIR" ] && [ ! -L "$LOCKS_DIR" ]; then
      left="$(find "$LOCKS_DIR" -mindepth 1 -print 2>/dev/null | head -n 1)"
      [ -z "$left" ] || fail "cleanup" "paths remain under $(home_display "$LOCKS_DIR") (first: $(home_display "$left")); refusing --remove-repo" "wait for running commands or remove stale locks first; the bare repo was not removed"
    fi
    rm -rf -- "$GIT_DIR" || fail "cleanup" "could not remove bare repo $(home_display "$GIT_DIR")" "remove it manually after checking permissions"
    emit repo_removed "$(home_display "$GIT_DIR")"
  fi
fi
emit status cleaned
"""
    return text
# --- commands ---
def _cmd_setup(args: Any, repo: Repo) -> int:
    cfg = load_config(repo)
    report = inspect_setup(cfg)
    out_line("%s setup (%s)" % (PROG, "apply" if args.apply else "preview; nothing written; pass --apply to write"))
    env_display = _repo_display(cfg.env_path)
    if cfg.env_present: out_line("env: %s (%s)" % (env_display, "gitignored" if cfg.env_gitignored else "NOT gitignored"))
    else: out_line("env: %s (missing; using process environment)" % env_display)
    _print_config_warnings(cfg, "stdout")
    out_line("machines:")
    for state in report.machines:
        line = "  %-13s %-32s alias %s" % (state.machine_id, state.address, state.state)
        if state.detail: line += " (%s)" % state.detail
        out_line(line)
    out_line("managed config: %s (%s)" % (_repo_display(report.managed_path), "up to date" if report.managed_current else "will write"))
    include_state = "Include present" if report.include_ok else ( "will create file" if not report.user_config_exists else "will insert top-level Include")
    out_line("user config: %s (%s)" % (_repo_display(report.user_config_path), include_state))
    if report.will_add_include and report.user_config_exists: out_line("backup: %s (%s)" % (_repo_display(report.backup_path), "exists, left as is" if report.backup_exists else "will create once"))
    if report.conflicts:
        out_line("conflicts:")
        for conflict in report.conflicts: out_line("  %s: %s" % (conflict.machine_id, conflict.detail))
        out_line("nothing was written. next: rename the conflicting Host block in ~/.ssh/config or choose another " "machine ID in REMOTREE_MACHINES, then rerun `remotree setup`")
        return 1
    if not args.apply:
        plan: List[str] = []
        if report.will_write_managed: plan.append("write %s" % _repo_display(report.managed_path))
        if report.will_add_include:
            if report.user_config_exists: plan.append("insert top-level Include in %s" % _repo_display(report.user_config_path))
            else: plan.append("create %s with the top-level Include" % _repo_display(report.user_config_path))
        if report.will_backup: plan.append("back up %s to %s" % (_repo_display(report.user_config_path), _repo_display(report.backup_path)))
        if not plan:
            out_line("plan: no changes; aliases are up to date")
            out_line("next: run `remotree open <branch>` to create a workspace")
            return 0
        out_line("plan:")
        for item in plan: out_line("  " + item)
        out_line("next: rerun `remotree setup --apply` to write these changes")
        return 0
    try:
        if report.will_write_managed:
            os.makedirs(os.path.dirname(report.managed_path) or ".", mode=0o700, exist_ok=True)
            _atomic_write(report.managed_path, report.managed_content, mode=0o600)
        if report.will_add_include:
            target = user_ssh_target()
            if os.path.isdir(target): raise RemotreeError("%s is a directory" % _repo_display(target), hint="move the directory aside and retry `remotree setup --apply`", gate="setup")
            os.makedirs(os.path.dirname(target) or ".", mode=0o700, exist_ok=True)
            old_text = ""
            if os.path.exists(target): old_text = _read_optional(target) or ""
            if report.will_backup and os.path.exists(target): shutil.copy2(target, report.backup_path)
            new_text = insert_top_level_include(old_text)
            _atomic_write(target, new_text, mode=0o600, preserve_mode=True)
    except RemotreeError:
        raise
    except OSError as exc:
        where = getattr(exc, "filename", None) or "the SSH configuration"
        raise RemotreeError( "could not write SSH alias configuration (%s): %s" % (_repo_display(str(where)), exc.strerror or exc), hint="check that ~/.config/remotree and ~/.ssh are writable by you, then rerun `remotree setup --apply`", gate="setup", )
    verify = inspect_setup(cfg)
    if verify.conflicts:
        conflict = verify.conflicts[0]
        raise RemotreeError( "post-write alias verification found a conflict for %s: %s" % (conflict.machine_id, conflict.detail), hint="inspect ~/.ssh/config and `ssh -G %s`; the managed file was written but is not in effect" % conflict.machine_id, gate="setup", )
    if any(state.state != "configured" for state in verify.machines) or not verify.include_ok or not verify.managed_current:
        bad = ", ".join(state.machine_id for state in verify.machines if state.state != "configured") or "Include"
        raise RemotreeError( "SSH alias verification failed for: %s" % bad, hint="inspect ~/.ssh/config and `ssh -G <id>`; rerun `remotree setup --apply` after fixing the conflict", gate="setup", )
    changed = report.will_write_managed or report.will_add_include
    if changed:
        out_line("applied: SSH aliases written and verified")
        if report.will_backup: out_line("backup: %s" % _repo_display(report.backup_path))
        out_line("next: `ssh %s` works now; run `remotree open <branch>` to create a workspace" % verify.machines[0].machine_id if verify.machines else "next: run `remotree open <branch>`")
    else:
        out_line("applied: no changes; aliases already up to date and verified")
        out_line("next: `ssh %s` works now; run `remotree open <branch>` to create a workspace" % verify.machines[0].machine_id if verify.machines else "next: run `remotree open <branch>`")
    return 0
def _status_base(repo: Repo, cfg: Optional[Config], active: Optional[Dict[str, Any]], sel: Optional[Selected], warnings: List[str]) -> Dict[str, Any]:
    repo_key = cfg.repo_key if cfg is not None else _sanitize_repo_key(os.path.basename(repo.main_root.rstrip("/")))
    doc: Dict[str, Any] = { "ok": False, "command": "status", "version": __version__, "repo": { "name": repo_key, "root": repo.main_root, "state_file": state_display(repo), }, "env": { "path": _repo_display(cfg.env_path if cfg is not None else os.path.join(repo.main_root, ".env")), "present": bool(cfg.env_present) if cfg is not None else os.path.isfile(os.path.join(repo.main_root, ".env")), "gitignored": bool(cfg.env_gitignored) if cfg is not None else None, }, "machines": [ {"id": m.id, "default": m.id == cfg.default_id, "active": bool(active and active.get("machine") == m.id)} for m in (cfg.machines if cfg is not None else []) ], "active": active, "machine": sel.machine.id if sel is not None else None, "selected": sel.source if sel is not None else None, "remote": None, "warnings": list(warnings), }
    return doc
def _status_human_local(repo: Repo, cfg: Optional[Config], active: Optional[Dict[str, Any]], sel: Optional[Selected], warnings: List[str]) -> None:
    out_line("%s status" % PROG)
    repo_key = cfg.repo_key if cfg is not None else _sanitize_repo_key(os.path.basename(repo.main_root.rstrip("/")))
    out_line("repo: %s at %s" % (repo_key, _repo_display(repo.main_root)))
    if cfg is not None:
        env_display = _repo_display(cfg.env_path)
        if cfg.env_present: out_line("env: %s (%s)" % (env_display, "gitignored" if cfg.env_gitignored else "NOT gitignored"))
        else: out_line("env: %s (missing; using process environment)" % env_display)
        machines = ", ".join("%s%s" % (m.id, " (default)" if m.id == cfg.default_id else "") for m in cfg.machines)
        out_line("machines: %s" % machines)
    if active: out_line("active: %s %s (base %s, opened %s)" % ( active["machine"], active["branch"], active["base"], active["opened_at"]))
    else: out_line("active: none")
    if sel is not None: out_line("selected: %s (source: %s)" % (sel.machine.id, sel.source))
    for warning in warnings: out_line("warning: %s" % warning)
def _parse_status_remote(cfg: Config, machine: Machine, recs: Sequence[Tuple[str, str]]) -> Dict[str, Any]:
    warnings: List[str] = []
    git_ok = first(recs, "git_ok") == "1"
    git_version_raw = first(recs, "git_version") or ""
    git_version = git_version_raw.strip()
    if git_version.startswith("git version "): git_version = git_version[len("git version "):]
    tmux_ok = first(recs, "tmux_ok") == "1"
    tmux_version_raw = (first(recs, "tmux_version") or "").strip()
    tmux_version = tmux_version_raw[4:].strip() if tmux_version_raw.startswith("tmux ") else tmux_version_raw
    avail_raw = (first(recs, "disk_avail_kb") or "").strip()
    available_gb: Optional[float] = None
    disk_warning = False
    if avail_raw.isdigit():
        available_gb = round(int(avail_raw) / 1048576.0, 2)
        disk_warning = available_gb < cfg.min_free_gb
        if disk_warning: warnings.append("low disk space on machine '%s': %.2f GiB free, below REMOTREE_MIN_FREE_GB=%s (warning only)" % (machine.id, available_gb, _format_gb(cfg.min_free_gb)))
    else: warnings.append("could not read free disk space on machine '%s'" % machine.id)
    agent_doc: Dict[str, Any]
    if cfg.agent:
        binary = None
        try:
            parts = shlex.split(cfg.agent)
            binary = parts[0] if parts else None
        except ValueError:
            binary = None
        agent_path = (first(recs, "agent_path") or "") or None
        agent_doc = {"command": cfg.agent, "binary": binary, "path": agent_path, "ok": bool(agent_path)}
        if not agent_path: warnings.append("agent binary %r for REMOTREE_AGENT was not found in the remote non-login PATH " "(enter runs it through a login shell, so check with `remotree enter`)" % binary)
    else: agent_doc = {"command": None, "binary": None, "path": None, "ok": None}
    repo_exists = first(recs, "repo_exists") == "1"
    repo_bare = first(recs, "repo_bare") == "1"
    repo_managed = first(recs, "repo_managed") == "1"
    repo_doc: Dict[str, Any] = { "path": first(recs, "repo_path") or ("~/.remotree/%s.git" % cfg.repo_key), "exists": repo_exists, "bare": repo_bare, "managed": repo_managed, "base": (first(recs, "repo_base") or None) if repo_bare else None, }
    worktrees: List[Dict[str, Any]] = []
    for value in all_of(recs, "worktree"):
        parts = value.split(SEP)
        if len(parts) < 5: continue
        path, branch, flags, dirty_raw, in_progress = parts[0], parts[1], parts[2], parts[3], parts[4]
        if ",bare," in flags: continue
        dirty_error = (not dirty_raw.isdigit()) or in_progress == "error"
        dirty_entries = int(dirty_raw) if dirty_raw.isdigit() else 0
        in_progress_val = None if in_progress in ("", "error") else in_progress
        worktrees.append({ "path": path, "branch": branch or None, "clean": (not dirty_error) and dirty_entries == 0 and not in_progress_val, "dirty_entries": dirty_entries, "in_progress": in_progress_val, "dirty_error": dirty_error, "locked": ",locked," in flags, "detached": ",detached," in flags, })
        if dirty_error: warnings.append("could not read the state of worktree %s (git failed; treated as not clean)" % path)
    sessions = sorted(all_of(recs, "session"))
    runners: List[Dict[str, Any]] = []
    for value in all_of(recs, "runner"):
        parts = value.split(SEP)
        if len(parts) < 2: continue
        runners.append({"path": parts[0], "key": parts[1], "locked": (len(parts) > 2 and parts[2] == "1")})
    foreign_runners = [value.split(SEP)[0] for value in all_of(recs, "foreign_runner")]
    if first(recs, "runner_tree_symlink") == "1": warnings.append("a runner directory under the remote root is a symlink; exec and cleanup refuse symlinked runner paths")
    if foreign_runners: warnings.append("non-tool-owned path(s) under the runner directory are left alone: %s" % ", ".join(foreign_runners))
    if repo_exists and not repo_bare: warnings.append("remote path %s exists but is not a bare git repo; open refuses to clobber it" % repo_doc["path"])
    if repo_bare and not repo_managed: warnings.append("remote path %s is not managed by remotree (missing remotree.managed); open and cleanup will refuse it" % repo_doc["path"])
    return { "reachable": True, "ssh": True, "root": first(recs, "root") or cfg.root_raw, "git": {"ok": git_ok, "version": git_version or None}, "tmux": {"ok": tmux_ok, "version": tmux_version or None}, "disk": {"available_gb": available_gb, "min_free_gb": cfg.min_free_gb, "warning": disk_warning}, "agent": agent_doc, "repo": repo_doc, "worktrees": worktrees, "sessions": sessions, "runners": runners, "warnings": warnings, }
def _format_gb(value: float) -> str:
    return ("%g" % value)
def _status_human_remote(doc: Dict[str, Any]) -> None:
    out_line("remote:")
    out_line("  ssh: ok")
    git = doc["git"]
    out_line("  git: %s" % (git["version"] if git["ok"] else "NOT FOUND (install git on the remote)"))
    tmux = doc["tmux"]
    out_line("  tmux: %s" % (tmux["version"] or ("available" if tmux["ok"] else "NOT FOUND (needed only for `enter`)")))
    disk = doc["disk"]
    if disk["available_gb"] is None: out_line("  disk: unknown")
    else: out_line("  disk: %.2f GiB free (min %s GiB)%s" % ( disk["available_gb"], _format_gb(disk["min_free_gb"]), " [below minimum]" if disk["warning"] else ""))
    agent = doc["agent"]
    if agent["command"] is None: out_line("  agent: unset (enter uses a login shell)")
    elif agent["ok"]: out_line("  agent: %s -> %s (found in non-login PATH)" % (agent["command"], agent["path"]))
    else: out_line("  agent: %s (binary not found in non-login PATH; enter runs it in a login shell)" % agent["command"])
    repo = doc["repo"]
    if repo["exists"] and repo["bare"] and repo.get("managed"): out_line("  repo: %s (bare, managed, base %s)" % (repo["path"], repo["base"] or "unset"))
    elif repo["exists"] and repo["bare"]: out_line("  repo: %s (bare, NOT managed by remotree; open/cleanup refuse it)" % repo["path"])
    elif repo["exists"]: out_line("  repo: %s (exists but is not a bare repo; open refuses to clobber it)" % repo["path"])
    else: out_line("  repo: %s (missing; run `remotree open <branch>`)" % repo["path"])
    worktrees = doc["worktrees"]
    if not worktrees: out_line("  worktrees: none")
    else:
        out_line("  worktrees:")
        for wt in worktrees:
            branch = wt["branch"] or ("(detached)" if wt["detached"] else "(unknown)")
            state = "clean"
            if wt.get("dirty_error"): state = "UNKNOWN (git status failed)"
            elif wt["in_progress"]: state = "in progress (%s)" % wt["in_progress"]
            elif wt["dirty_entries"]: state = "dirty (%d entries)" % wt["dirty_entries"]
            if wt["locked"]: state += ", locked"
            out_line("    %s  %s  %s" % (branch, wt["path"], state))
    sessions = doc["sessions"]
    if sessions:
        out_line("  sessions:")
        for session in sessions: out_line("    %s" % session)
    else: out_line("  sessions: none")
    runners = doc.get("runners", [])
    if not runners: out_line("  runners: none")
    else:
        out_line("  runners:")
        for runner in runners: out_line("    %s%s" % (runner["path"], " (locked)" if runner.get("locked") else ""))
    for warning in doc.get("warnings", []): out_line("  warning: %s" % warning)
def _cmd_status(args: Any, repo: Repo) -> int:
    warnings: List[str] = []
    cfg: Optional[Config] = None
    active: Optional[Dict[str, Any]] = None
    sel: Optional[Selected] = None
    local_printed = False
    try:
        cfg = load_config(repo)
        active = read_active(repo)
        sel = select_machine(cfg, active, args.machine, warnings=warnings)
        if args.json:
            doc = _status_base(repo, cfg, active, sel, warnings)
            recs = remote_records(sel.machine, status_script(cfg), timeout=90.0, gate="status")
            remote = _parse_status_remote(cfg, sel.machine, recs)
            doc["remote"] = remote
            doc["warnings"].extend(remote.get("warnings", []))
            doc["ok"] = True
            _emit_json(doc)
            return 0
        _status_human_local(repo, cfg, active, sel, warnings)
        local_printed = True
        recs = remote_records(sel.machine, status_script(cfg), timeout=90.0, gate="status")
        _status_human_remote(_parse_status_remote(cfg, sel.machine, recs))
        return 0
    except RemotreeError as exc:
        if args.json:
            doc = _status_base(repo, cfg, active, sel, warnings)
            doc.update({"ok": False, "error": exc.message, "gate": exc.gate, "next": exc.hint})
            _emit_json(doc)
            return exc.code
        if not local_printed: _status_human_local(repo, cfg, active, sel, warnings)
        err_line(format_error(exc))
        return exc.code
def _push_base(repo: Repo, url: str, refspecs: Sequence[str], machine: Machine, base: str, seed_label: str, seed_sha: str) -> str:
    """Push refs/heads/<base> and refs/remotes/origin/<base> atomically; fall back to ordered pushes only if git/remote lacks --atomic."""
    env = git_ssh_env()
    def run_push(extra_args: Sequence[str], refs: Optional[Sequence[str]] = None) -> subprocess.CompletedProcess:
        argv = ["git", "-C", repo.toplevel, "push"] + list(extra_args) + [url] + list(refspecs if refs is None else refs)
        try:
            return run_local(argv, env=env, timeout=300.0)
        except RemotreeError:
            raise
        except subprocess.TimeoutExpired:
            raise RemotreeError("git push of base '%s' timed out" % base, hint="check the connection to machine '%s' and retry" % machine.id, gate="base update")
    push = run_push(["--atomic"])
    push_output = (push.stdout or "") + (push.stderr or "")
    unsupported = ("does not support --atomic" in push_output.lower()) or ("does not support atomic" in push_output.lower())
    if push.returncode != 0 and unsupported:
        # Older git/remote: push refs/heads/<base> first, then origin/<base>; report partial state explicitly.
        first = run_push([], [refspecs[0]])
        first_out = (first.stdout or "") + (first.stderr or "")
        if first.returncode != 0:
            detail = _git_error_detail(machine, first.stderr or first.stdout) or "push rejected"
            if _git_non_ff_error(first_out): raise RemotreeError( "base update rejected on machine '%s': refs/heads/%s is not a fast-forward of local %s (%s); no refs were updated" % (machine.id, base, seed_label, detail), hint="open never force-pushes; reconcile base '%s' yourself (e.g. `remotree bring`, merge locally) or open with a different --base" % base, gate="base update" )
            raise RemotreeError( "could not push base '%s' to machine '%s': %s; no refs were updated" % (base, machine.id, detail), hint="check remote hooks/permissions and that git and ssh work on the remote (`remotree status`), then retry", gate="base update" )
        second = run_push([], [refspecs[1]])
        second_out = (second.stdout or "") + (second.stderr or "")
        if second.returncode != 0:
            detail = _git_error_detail(machine, second.stderr or second.stdout) or "push rejected"
            raise RemotreeError( "base ref refs/heads/%s was updated to %s, but refs/remotes/origin/%s could not be updated: %s" % (base, seed_sha[:7], base, detail), hint="refs/heads/%s is current; fix the push problem and rerun `remotree open` to refresh origin/%s" % (base, base), gate="base update" )
        return second_out
    if push.returncode != 0:
        detail = _git_error_detail(machine, push.stderr or push.stdout) or "push rejected"
        if _git_non_ff_error(push_output): raise RemotreeError( "base update rejected on machine '%s': refs/heads/%s is not a fast-forward of local %s (%s); no refs were updated (atomic push)" % (machine.id, base, seed_label, detail), hint="open never force-pushes; reconcile base '%s' yourself (e.g. `remotree bring`, merge locally) or open with a different --base" % base, gate="base update" )
        raise RemotreeError( "could not push base '%s' to machine '%s': %s; no refs were updated (atomic push)" % (base, machine.id, detail), hint="check remote hooks/permissions and that git and ssh work on the remote (`remotree status`), then retry", gate="base update" )
    return push_output
def _cmd_open(args: Any, repo: Repo) -> int:
    cfg = load_config(repo)
    _print_config_warnings(cfg)
    active = read_active(repo)
    current = current_local_branch(repo)
    if args.branch: branch = validate_branch(repo, args.branch)
    else:
        if not current: raise UsageError("cannot infer a branch from a detached HEAD", hint="pass a branch name: `remotree open <branch>`", gate="branch")
        branch = validate_branch(repo, current)
    from_ref = args.from_ref
    base_arg = validate_branch(repo, args.base, gate="base") if args.base else None
    sel = select_machine(cfg, active, args.machine, allow_active_fallback=False)
    machine = sel.machine
    user_name = local_git_config(repo, "user.name")
    user_email = local_git_config(repo, "user.email")
    if not user_name or not user_email: raise RemotreeError( "local git identity is incomplete (user.name and user.email are required to set up remote commits)", hint="set them locally, e.g. `git config user.name \"Your Name\"` and `git config user.email you@example.invalid`, then retry", gate="local git identity", )
    prep_recs = remote_records(machine, open_prep_script(cfg, user_name, user_email), timeout=120.0, gate="open")
    remote_home_abs = first(prep_recs, "home") or ""
    root_abs = first(prep_recs, "root") or ""
    if not remote_home_abs.startswith("/"): remote_home_abs = remote_home(machine)
    if not root_abs.startswith("/"): root_abs = expand_root_abs(cfg.root_raw, remote_home_abs)
    recorded_base = first(prep_recs, "base") or None
    avail_raw = (first(prep_recs, "disk_avail_kb") or "").strip()
    if avail_raw.isdigit() and (int(avail_raw) / 1048576.0) < cfg.min_free_gb:
        warn_line("low disk space on machine '%s': %.2f GiB free, below REMOTREE_MIN_FREE_GB=%s (warning only)"
                  % (machine.id, int(avail_raw) / 1048576.0, _format_gb(cfg.min_free_gb)))
    worktrees: List[Tuple[str, str, str]] = []
    for value in all_of(prep_recs, "worktree"):
        parts = value.split(SEP)
        if len(parts) >= 3: worktrees.append((parts[0], parts[1], parts[2]))
    base = base_arg or recorded_base
    if from_ref:
        seed_ref = from_ref
        if base is None:
            base = from_ref[len("refs/heads/"):] if from_ref.startswith("refs/heads/") else _infer_branch_name(repo, from_ref)
            base = base or "main"
    elif recorded_base is None:
        if not current: raise UsageError("detached HEAD and no --from given", hint="pass `--from <local-branch-or-ref>` to seed the remote base", gate="seed ref")
        seed_ref = "refs/heads/" + current
        base = base or current
    else:
        base = base or recorded_base
        seed_ref = "refs/heads/" + base
    base = validate_branch(repo, base, gate="base")
    if branch == base:
        raise RemotreeError( "branch '%s' is the base branch; a workspace must not check out the base branch" % branch, hint="pass a different `--base <name>` (for example `--base main --from main`), or open a different branch; base updates refuse a checked-out base", gate="workspace", )
    if seed_ref.startswith("refs/heads/"): seed_label = seed_ref[len("refs/heads/"):]
    else: seed_label = seed_ref
    seed_sha = resolve_commit(repo, seed_ref)
    if not seed_sha:
        if from_ref: raise RemotreeError( "cannot resolve seed ref %r to a commit in the local repo" % from_ref, hint="pass `--from <local-branch-or-ref>` with a ref that exists locally (e.g. --from main)", gate="seed ref", )
        raise RemotreeError( "local base branch %r was not found and no --from was given" % base, hint="pass `--from <local-branch-or-ref>` to update base '%s' from another local ref, or `--base <name>`" % base, gate="seed ref", )
    checked_out = [wb for _, wb, flags in worktrees if ",bare," not in flags and wb == base]
    if checked_out:
        holder = next((path for path, wb, flags in worktrees if ",bare," not in flags and wb == base), "")
        raise RemotreeError( "base '%s' is checked out in a remote worktree on machine '%s' (%s)" % (base, machine.id, holder), hint="choose another --base, or run `remotree cleanup %s --apply` first; existing worktrees are never moved" % base, gate="base update", )
    if local_dirty(repo): warn_line("local checkout has uncommitted changes; only committed refs travel (base update uses %s)" % seed_label)
    git_dir_abs = root_abs.rstrip("/") + "/" + cfg.repo_key + ".git"
    url = git_url(machine, git_dir_abs)
    refspecs = ["%s:refs/heads/%s" % (seed_sha, base), "%s:refs/remotes/origin/%s" % (seed_sha, base)]
    push_output = _push_base(repo, url, refspecs, machine, base, seed_label, seed_sha)
    up_to_date = "everything up-to-date" in push_output.lower()
    wt_recs = remote_records(machine, open_worktree_script(cfg, branch, base), timeout=180.0, gate="open")
    wt_status = first(wt_recs, "status") or "existing"
    wt_display = worktree_display(cfg, branch)
    head = first(wt_recs, "head") or ""
    data = write_active(repo, machine=machine.id, branch=branch, worktree=wt_display, base=base)
    base_state = "up to date at %s" % _short(seed_sha) if up_to_date else "updated from %s at %s" % (seed_label, _short(seed_sha))
    out_line("machine: %s (source: %s)" % (machine.id, sel.source))
    out_line("branch: %s" % branch)
    out_line("base: %s (%s)" % (base, base_state))
    out_line("worktree: %s (%s%s)" % (wt_display, wt_status, (", HEAD %s" % _short(head)) if head else ""))
    out_line("state: %s (active)" % state_display(repo))
    out_line("next: `remotree enter` (shell or REMOTREE_AGENT in tmux) or `remotree run -- <argv>`")
    out_line("      `remotree send` / `remotree bring` / `remotree close`; opened %s" % data["opened_at"])
    return 0
def _infer_branch_name(repo: Repo, ref: str) -> Optional[str]:
    proc = git_local(["rev-parse", "--symbolic-full-name", ref], cwd=repo.toplevel, check=False)
    full = proc.stdout.strip()
    if proc.returncode == 0 and full.startswith("refs/heads/"): return full[len("refs/heads/"):]
    return None
def _enter_session_cmd(agent_cmd: Optional[str]) -> str:
    if agent_cmd is None: return "exec bash -l"
    return "exec bash -lc " + shlex.quote(agent_cmd)
def _attach_command(machine: Machine, session: str) -> str:
    return "ssh -t %s %s" % (machine.id, shlex.quote("tmux attach -t =" + session))
def _cmd_enter(args: Any, repo: Repo) -> int:
    if args.shell and args.agent is not None: raise UsageError("pass either --shell or --agent, not both", hint="choose one: `remotree enter --shell` or `remotree enter --agent <cmd>`")
    cfg = load_config(repo)
    _print_config_warnings(cfg)
    active = read_active(repo)
    if args.branch: branch = validate_branch(repo, args.branch)
    elif active: branch = active["branch"]
    else: raise UsageError("no active workspace and no branch given", hint="run `remotree open <branch>` first, or pass a branch: `remotree enter <branch>`", gate="workspace")
    if args.shell: agent_cmd = None
    elif args.agent is not None:
        agent_cmd = args.agent.strip()
        if not agent_cmd: raise UsageError("--agent needs a command", hint="pass e.g. `--agent claude` or use `--shell`")
    else: agent_cmd = cfg.agent
    sel = select_machine(cfg, active, args.machine, allow_active_fallback=False)
    machine = sel.machine
    session = session_name(cfg.repo_key, machine.id, branch)
    script = enter_script(cfg, machine.id, branch, session, _enter_session_cmd(agent_cmd), int(round(cfg.min_free_gb * 1048576)))
    recs = remote_records(machine, script, timeout=120.0, gate="enter")
    for warning in all_of(recs, "warning"): warn_line(warning)
    tty = False
    try:
        tty = bool(sys.stdin.isatty() and sys.stdout.isatty())
    except Exception:
        tty = False
    if tty and not args.print_only:
        out_line("machine: %s (source: %s)" % (machine.id, sel.source))
        out_line("branch: %s" % branch)
        out_line("attaching to tmux session %s (detach with Ctrl-b d)" % session)
        sys.stdout.flush()
        attach_argv = ["ssh", "-t"] + SSH_OPTIONS + [machine_target(machine), "tmux attach -t =" + session]
        try:
            proc = subprocess.run(attach_argv)
        except FileNotFoundError:
            raise RemotreeError("`ssh` was not found on PATH", hint="install an OpenSSH client and retry", gate="ssh")
        if proc.returncode != 0: err_line("remotree: attach exited with code %d; run `remotree enter --print` to copy the exact attach command" % proc.returncode)
        return int(proc.returncode)
    alias_ok = machine_target(machine) == machine.id
    cmd = _attach_command(machine, session)
    created = first(recs, "created") == "1"
    out_line("machine: %s (source: %s)" % (machine.id, sel.source))
    out_line("branch: %s" % branch)
    out_line("worktree: %s" % (first(recs, "worktree") or worktree_display(cfg, branch)))
    out_line("session: %s (%s)" % (session, "created" if created else "already existed"))
    out_line("attach: %s" % cmd)
    if alias_ok:
        out_line("next: copy the attach command, or run `remotree enter` in a terminal")
    else:
        out_line("next: run `remotree setup --apply` first so the ssh %s alias resolves, then copy the attach command (the address stays in .env and is not printed here)" % machine.id)
    return 0
def _stream_run(argv: Sequence[str], script: str, machine: Machine, timeout: Optional[float]) -> int:
    full_argv = ["ssh"] + SSH_OPTIONS + [machine_target(machine), "bash", "-s"]
    try:
        proc = subprocess.Popen(full_argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    except FileNotFoundError:
        raise RemotreeError("`ssh` was not found on PATH", hint="install an OpenSSH client and retry", gate="ssh")
    def feed() -> None:
        try:
            assert proc.stdin is not None
            proc.stdin.write(script.encode("utf-8"))
            proc.stdin.flush()
            proc.stdin.close()
        except (BrokenPipeError, OSError, ValueError):
            pass
    writer = threading.Thread(target=feed, daemon=True)
    writer.start()
    assert proc.stdout is not None
    fd = proc.stdout.fileno()
    deadline = time.monotonic() + timeout if timeout else None
    timed_out = False
    interrupted = False
    out_stream = getattr(sys.stdout, "buffer", None)
    try:
        while True:
            wait: Optional[float] = None
            if deadline is not None:
                wait = deadline - time.monotonic()
                if wait <= 0:
                    timed_out = True
                    break
            ready, _, _ = select.select([fd], [], [], wait)
            if not ready:
                if deadline is not None and time.monotonic() >= deadline:
                    timed_out = True
                    break
                continue
            chunk = os.read(fd, 65536)
            if not chunk: break
            if out_stream is not None:
                out_stream.write(chunk)
                out_stream.flush()
            else:
                sys.stdout.write(chunk.decode("utf-8", "replace"))
                sys.stdout.flush()
    except KeyboardInterrupt:
        interrupted = True
    finally:
        if timed_out: _kill_group(proc)
        try:
            proc.stdout.close()
        except OSError:
            pass
    if timed_out or interrupted:
        _kill_group(proc)
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            _kill_group(proc, force=True)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        writer.join(timeout=1)
        if interrupted:
            err_line("%s: interrupted; killed the local ssh process group (the remote command may still be running)" % PROG)
            err_line("next: check the remote (for example with `remotree enter`); no remote work was rolled back")
            return 130
        err_line("%s: error: [run] command timed out after %ss; the remote process may still be running" % (PROG, _format_gb(timeout or 0)))
        err_line("next: check the remote (e.g. `remotree enter`) or rerun with a longer --timeout")
        return 1
    return int(proc.wait())
def _kill_group(proc: subprocess.Popen, force: bool = False) -> None:
    try:
        os.killpg(proc.pid, signal_module().SIGKILL if force else signal_module().SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        pass
def signal_module():
    import signal
    return signal
def _cmd_run(args: Any, repo: Repo) -> int:
    cfg = load_config(repo)
    _print_config_warnings(cfg)
    active = read_active(repo)
    if args.branch: branch = validate_branch(repo, args.branch)
    elif active: branch = active["branch"]
    else: raise UsageError("no active workspace and no branch given", hint="run `remotree open <branch>` first, or pass a branch: `remotree run <branch> -- <argv>`", gate="workspace")
    if not args.argv: raise UsageError("run needs a command after `--`", hint="for example: `remotree run -- pnpm test`", gate="run")
    if args.timeout is not None and (not math.isfinite(args.timeout) or args.timeout <= 0): raise UsageError("--timeout must be a positive number of seconds", hint="for example: `--timeout 30`")
    sel = select_machine(cfg, active, args.machine, allow_active_fallback=False)
    machine = sel.machine
    err_line("machine: %s (source: %s)" % (machine.id, sel.source))
    sys.stderr.flush()
    script = run_script(cfg, machine.id, branch, args.argv, int(round(cfg.min_free_gb * 1048576)))
    return _stream_run(args.argv, script, machine, args.timeout)
# --- exec: local-first snapshot + warm remote runner + multi-machine fan-out ---
@dataclass
class ExecResult:
    machine_id: str
    status: str  # exit | timeout | error | interrupted
    code: Optional[int] = None
    error: Optional[RemotreeError] = None
    detail: str = ""
    setup_remote: bool = False
class _ExecPrinter:
    """Thread-safe output: raw/clean for one target, `[id] ` prefixes for fan-out."""
    def __init__(self, multi: bool) -> None:
        self.multi = multi
        self.lock = threading.Lock()
    def line(self, machine_id: str, text: str, stream: Any = None) -> None:
        target = stream if stream is not None else sys.stdout
        with self.lock:
            if self.multi:
                sys.stdout.write("[%s] %s\n" % (machine_id, text)); sys.stdout.flush()
            else:
                target.write(text + "\n"); target.flush()
    def error(self, machine_id: str, exc: RemotreeError) -> None:
        for line in format_error(exc).splitlines(): self.line(machine_id, line, sys.stderr)
    def warning(self, machine_id: str, text: str) -> None:
        if self.multi: self.line(machine_id, "%s: warning: %s" % (PROG, text))
        else: warn_line(text)
def _exec_timeout_lines(machine_id: str, timeout: float) -> List[str]:
    return [ "%s: error: [exec] command timed out after %ss on machine '%s'; the remote process may still be running" % (PROG, _format_gb(timeout), machine_id), "next: check the remote runner or rerun with a longer --timeout; nothing local was changed (the runner lock may stay held until the remote process exits)", ]
def _parse_exec_env(raw_values: Sequence[str]) -> List[Tuple[str, str]]:
    """Parse repeatable --env KEY=VALUE pairs; values are never echoed in errors."""
    pairs: Dict[str, str] = {}
    for raw in raw_values or []:
        if "=" not in raw: raise UsageError("`--env` expects KEY=VALUE", hint="for example: `--env CI=1` or `--env NODE_ENV=test`; values are passed only to the command and never echoed", gate="exec")
        key, value = raw.split("=", 1)
        if not ENV_KEY_RE.match(key): raise UsageError("`--env` has an invalid variable name", hint="use letters, digits and '_' (not starting with a digit), for example: `--env CI=1`; the value was not echoed", gate="exec")
        pairs[key] = value
    return list(pairs.items())
def _run_local_argv(argv: Sequence[str], repo: Repo, timeout: Optional[float], env_overrides: Optional[Sequence[Tuple[str, str]]] = None) -> int:
    env = os.environ.copy()
    if env_overrides:
        for key, value in env_overrides: env[key] = value
    try:
        proc = subprocess.Popen(list(argv), cwd=repo.toplevel, start_new_session=True, env=env)
    except FileNotFoundError:
        raise RemotreeError("`%s` was not found on PATH" % argv[0], hint="install %s, then retry `remotree exec --local -- %s`; nothing ran" % (argv[0], argv[0]), gate="local tools")
    try:
        code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        try: proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            _kill_group(proc, force=True)
            try: proc.wait(timeout=5)
            except subprocess.TimeoutExpired: pass
        err_line("%s: error: [exec] local command timed out after %ss; the local process group was killed" % (PROG, _format_gb(timeout or 0)))
        err_line("next: rerun with a longer --timeout or run the command directly")
        return 1
    except KeyboardInterrupt:
        _kill_group(proc)
        try: proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            _kill_group(proc, force=True)
            try: proc.wait(timeout=5)
            except subprocess.TimeoutExpired: pass
        raise
    if code < 0: return 128 + (-code)
    return int(code)
class _OutputPathRewriter:
    """Replace the canonical remote runner path with the local worktree path, per line."""
    def __init__(self, remote_runner: Optional[str], local_worktree: Optional[str]) -> None:
        self.remote = remote_runner.encode("utf-8") if remote_runner else b""
        self.local = local_worktree.encode("utf-8") if local_worktree else b""
    def line(self, raw_line: bytes) -> bytes:
        if not self.remote or self.remote == self.local: return raw_line
        return raw_line.replace(self.remote, self.local)
def _stream_exec(machine: Machine, script: str, timeout: Optional[float], printer: _ExecPrinter, active_procs: List[subprocess.Popen], proc_lock: Any, rewriter: Optional[_OutputPathRewriter] = None) -> Tuple[Optional[int], bool, bool, bool]:
    """Stream one remote exec script. Returns (exit_code, timed_out, setup_error, interrupted).

    Output is processed line by line so the remote runner path can be rewritten to
    the local worktree path without corrupting bytes: single-target mode preserves
    raw bytes/newlines; fan-out decodes each line with errors='replace' to add the
    `[id] ` prefix. Lines without a newline are flushed at EOF or timeout.
    """
    full_argv = ["ssh"] + SSH_OPTIONS + [machine_target(machine), "bash", "-s"]
    try:
        proc = subprocess.Popen(full_argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=(subprocess.STDOUT if printer.multi else subprocess.PIPE), start_new_session=True)
    except FileNotFoundError:
        raise RemotreeError("`ssh` was not found on PATH", hint="install an OpenSSH client and retry", gate="ssh")
    with proc_lock: active_procs.append(proc)
    def feed() -> None:
        try:
            assert proc.stdin is not None
            proc.stdin.write(script.encode("utf-8")); proc.stdin.flush(); proc.stdin.close()
        except (BrokenPipeError, OSError, ValueError): pass
    writer = threading.Thread(target=feed, daemon=True); writer.start()
    assert proc.stdout is not None
    out_fd = proc.stdout.fileno()
    err_fd = None
    if not printer.multi:
        assert proc.stderr is not None
        err_fd = proc.stderr.fileno()
    deadline = time.monotonic() + timeout if timeout else None
    timed_out = False; interrupted = False; setup_error = False
    out_buf = b""; err_buf = b""; merged_buf = b""
    def scan_error_line(raw_line: bytes) -> None:
        nonlocal setup_error
        if raw_line.startswith(b"remotree: error: ["): setup_error = True
    def rewrite_line(raw_line: bytes) -> bytes:
        return rewriter.line(raw_line) if rewriter is not None else raw_line
    def emit_merged_line(raw_line: bytes) -> None:
        scan_error_line(raw_line)
        printer.line(machine.id, rewrite_line(raw_line).decode("utf-8", "replace"))
    def consume_merged(chunk: bytes) -> None:
        nonlocal merged_buf
        merged_buf += chunk
        while b"\n" in merged_buf:
            raw_line, merged_buf = merged_buf.split(b"\n", 1)
            emit_merged_line(raw_line)
    out_stream = getattr(sys.stdout, "buffer", None)
    err_stream = getattr(sys.stderr, "buffer", None)
    def write_out(data: bytes) -> None:
        if out_stream is not None: out_stream.write(data); out_stream.flush()
        else: sys.stdout.write(data.decode("utf-8", "replace")); sys.stdout.flush()
    def write_err(data: bytes) -> None:
        if err_stream is not None: err_stream.write(data); err_stream.flush()
        else: sys.stderr.write(data.decode("utf-8", "replace")); sys.stderr.flush()
    def consume_single_out(chunk: bytes) -> None:
        nonlocal out_buf
        out_buf += chunk
        while b"\n" in out_buf:
            raw_line, out_buf = out_buf.split(b"\n", 1)
            write_out(rewrite_line(raw_line + b"\n"))
    def consume_single_err(chunk: bytes) -> None:
        nonlocal err_buf
        err_buf += chunk
        while b"\n" in err_buf:
            raw_line, err_buf = err_buf.split(b"\n", 1)
            scan_error_line(raw_line)
            write_err(rewrite_line(raw_line + b"\n"))
    def flush_partial() -> None:
        nonlocal out_buf, err_buf, merged_buf
        if printer.multi:
            if merged_buf: emit_merged_line(merged_buf); merged_buf = b""
        else:
            if out_buf: write_out(rewrite_line(out_buf)); out_buf = b""
            if err_buf:
                scan_error_line(err_buf)
                write_err(rewrite_line(err_buf)); err_buf = b""
    try:
        if printer.multi:
            while True:
                wait: Optional[float] = None
                if deadline is not None:
                    wait = deadline - time.monotonic()
                    if wait <= 0: timed_out = True; break
                ready, _, _ = select.select([out_fd], [], [], wait)
                if not ready:
                    if deadline is not None and time.monotonic() >= deadline: timed_out = True; break
                    continue
                chunk = os.read(out_fd, 65536)
                if not chunk: break
                consume_merged(chunk)
        else:
            fds = [out_fd, err_fd]
            while fds:
                wait = None
                if deadline is not None:
                    wait = deadline - time.monotonic()
                    if wait <= 0: timed_out = True; break
                ready, _, _ = select.select(fds, [], [], wait)
                if not ready:
                    if deadline is not None and time.monotonic() >= deadline: timed_out = True; break
                    continue
                for fd in ready:
                    chunk = os.read(fd, 65536)
                    if not chunk:
                        fds.remove(fd); continue
                    if fd == out_fd: consume_single_out(chunk)
                    else: consume_single_err(chunk)
    except KeyboardInterrupt:
        interrupted = True
    finally:
        if timed_out or interrupted: _kill_group(proc)
        try: proc.stdout.close()
        except OSError: pass
        if proc.stderr is not None:
            try: proc.stderr.close()
            except OSError: pass
    if timed_out or interrupted:
        _kill_group(proc)
        try: proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            _kill_group(proc, force=True)
            try: proc.wait(timeout=5)
            except subprocess.TimeoutExpired: pass
        flush_partial()
        writer.join(timeout=1)
        with proc_lock:
            try: active_procs.remove(proc)
            except ValueError: pass
        if interrupted: return None, False, False, True
        return None, True, False, False
    flush_partial()
    code = int(proc.wait())
    writer.join(timeout=1)
    with proc_lock:
        try: active_procs.remove(proc)
        except ValueError: pass
    if code == REMOTE_SETUP_EXIT and setup_error: return None, False, True, False
    return code, False, False, False
def _exec_target(machine: Machine, cfg: Config, repo: Repo, snapshot: Snapshot, argv: Sequence[str], timeout: Optional[float], printer: _ExecPrinter, active_procs: List[subprocess.Popen], proc_lock: Any, env_pairs: Sequence[Tuple[str, str]] = ()) -> ExecResult:
    deadline = time.monotonic() + timeout if timeout else None
    def remaining(limit: float) -> float:
        if deadline is None: return limit
        return max(0.0, min(limit, deadline - time.monotonic()))
    def timed_out_result() -> ExecResult:
        return ExecResult(machine.id, "timeout", detail="timeout")
    try:
        if deadline is not None and remaining(1.0) <= 0: return timed_out_result()
        prep_recs = remote_records(machine, exec_prep_script(cfg, snapshot.user_name, snapshot.user_email), timeout=remaining(120.0), gate="exec")
        disk_raw = (first(prep_recs, "disk_avail_kb") or "").strip()
        if disk_raw.isdigit() and (int(disk_raw) / 1048576.0) < cfg.min_free_gb:
            printer.warning(machine.id, "low disk space on machine '%s': %.2f GiB free, below REMOTREE_MIN_FREE_GB=%s (warning only)" % (machine.id, int(disk_raw) / 1048576.0, _format_gb(cfg.min_free_gb)))
        remote_home_abs = first(prep_recs, "home") or ""
        root_abs = first(prep_recs, "root") or ""
        if not remote_home_abs.startswith("/"): remote_home_abs = remote_home(machine)
        if not root_abs.startswith("/"): root_abs = expand_root_abs(cfg.root_raw, remote_home_abs)
        git_dir_abs = root_abs.rstrip("/") + "/" + cfg.repo_key + ".git"
        runner_abs = root_abs.rstrip("/") + "/runners/" + cfg.repo_key + "/" + snapshot.runner_key
        rewriter = _OutputPathRewriter(runner_abs, os.path.realpath(repo.toplevel))
        url = git_url(machine, git_dir_abs)
        refspec = "%s:%s%s" % (snapshot.sha, SNAPSHOT_REF_PREFIX, snapshot.sha)
        if deadline is not None and remaining(1.0) <= 0: return timed_out_result()
        try:
            push = run_local(["git", "-C", repo.toplevel, "push", url, refspec], env=git_ssh_env(), timeout=remaining(300.0))
        except subprocess.TimeoutExpired:
            if timeout is not None: return timed_out_result()
            raise RemotreeError("git push of snapshot %s to machine '%s' timed out" % (_short(snapshot.sha), machine.id), hint="check the connection (`remotree status`) and retry; nothing was run", gate="push")
        if push.returncode != 0:
            detail = _git_error_detail(machine, push.stderr or push.stdout) or "push rejected"
            raise RemotreeError("could not push snapshot %s to machine '%s': %s" % (_short(snapshot.sha), machine.id, detail), hint="check that SSH works and the remote hub is writable (`remotree status`), then retry; nothing was run and nothing was forced", gate="push")
        if deadline is not None and remaining(1.0) <= 0: return timed_out_result()
        script = exec_run_script(cfg, machine.id, snapshot.sha, snapshot.runner_key, argv, env_pairs)
        stream_timeout = remaining(10 ** 9) if deadline is not None else None
        code, timed_out, setup_error, interrupted = _stream_exec(machine, script, stream_timeout, printer, active_procs, proc_lock, rewriter=rewriter)
        if interrupted: return ExecResult(machine.id, "interrupted")
        if timed_out: return timed_out_result()
        if setup_error: return ExecResult(machine.id, "error", setup_remote=True, detail="remote setup failed; see output above")
        assert code is not None
        return ExecResult(machine.id, "exit", code=code)
    except RemotreeError as exc:
        if timeout is not None and deadline is not None and time.monotonic() >= deadline - 0.05: return timed_out_result()
        return ExecResult(machine.id, "error", error=exc, detail=_first_line(exc.message) or exc.message)
    except subprocess.TimeoutExpired:
        if timeout is not None: return timed_out_result()
        raise
def _finish_single_exec(result: ExecResult, timeout: Optional[float]) -> int:
    if result.status == "interrupted":
        err_line("%s: interrupted; killed the local ssh process group (the remote command may still be running)" % PROG)
        err_line("next: check the remote runner; no local worktree, index, branch or HEAD was changed")
        return 130
    if result.status == "timeout":
        for line in _exec_timeout_lines(result.machine_id, timeout or 0): err_line(line)
        return 1
    if result.status == "error":
        if result.setup_remote: return 1
        if result.error is not None: err_line(format_error(result.error))
        else:
            err_line("%s: error: [exec] %s" % (PROG, result.detail))
            err_line("next: inspect the output above and retry; nothing local was changed")
        return 1
    assert result.status == "exit" and result.code is not None
    if result.code != 0:
        err_line("%s: error: [exec] command on machine '%s' exited with code %d" % (PROG, result.machine_id, result.code))
        err_line("next: inspect the output above and retry; local index, branch and HEAD were not changed")
    return int(result.code) if 0 <= result.code <= 255 else 1
def _fallback_allowed_error(exc: RemotreeError) -> bool:
    if isinstance(exc, UsageError): return False
    if exc.gate in ("ssh", "push"): return True
    if exc.gate == "machine":
        if "no longer in REMOTREE_MACHINES" in exc.message: return False
        return ("not reachable" in exc.message) or ("no configured machine is reachable" in exc.message)
    return False
def _fallback_to_local(argv: Sequence[str], repo: Repo, timeout: Optional[float], env_pairs: Sequence[Tuple[str, str]], reason: str) -> int:
    reason = (reason or "remote execution is unavailable").replace("; not falling back to another machine", "")
    warn_line("fallback-local: %s; running the command locally in the worktree instead" % reason)
    sys.stderr.flush()
    return _run_local_argv(argv, repo, timeout, env_pairs)
def _cmd_exec(args: Any, repo: Repo) -> int:
    argv = list(getattr(args, "argv", None) or [])
    if not argv: raise UsageError("exec needs a command after `--`", hint="for example: `remotree exec -- pnpm test`", gate="exec")
    machines_arg = list(getattr(args, "machines", None) or [])
    if args.all and machines_arg: raise UsageError("--all and -m are mutually exclusive", hint="pass `-m <id>` (repeatable) or `--all`, not both", gate="exec")
    if args.local and (machines_arg or args.all): raise UsageError("--local cannot be combined with -m or --all", hint="run either `remotree exec --local -- <argv>` or remote targets without --local", gate="exec")
    fallback_local = bool(getattr(args, "fallback_local", False))
    if fallback_local:
        if args.all or len(machines_arg) > 1: raise UsageError("--fallback-local is only supported for a single remote target", hint="pass one -m <id> (or no -m) without --all; fan-out never falls back to local", gate="exec")
        if args.local: raise UsageError("--fallback-local cannot be combined with --local", hint="--local already runs locally; drop --fallback-local", gate="exec")
    if args.timeout is not None and (not math.isfinite(args.timeout) or args.timeout <= 0): raise UsageError("--timeout must be a positive number of seconds", hint="for example: `--timeout 30`")
    env_pairs = _parse_exec_env(getattr(args, "env", None) or [])
    if args.local: return _run_local_argv(argv, repo, args.timeout, env_pairs)
    cfg = load_config(repo)
    _print_config_warnings(cfg)
    active = read_active(repo)
    multi = False
    source = ""
    try:
        if args.all:
            machines = list(cfg.machines); multi = True
        elif machines_arg:
            seen = set(); machines = []
            for machine_id in machines_arg:
                machine = cfg.machine(machine_id)
                if machine.id in seen: continue
                seen.add(machine.id); machines.append(machine)
            multi = len(machines) > 1
        else:
            sel = select_machine(cfg, active, None, allow_active_fallback=False)
            machines = [sel.machine]; source = sel.source
    except RemotreeError as exc:
        if fallback_local and _fallback_allowed_error(exc):
            return _fallback_to_local(argv, repo, args.timeout, env_pairs, _first_line(exc.message) or exc.message)
        raise
    snapshot = create_snapshot(repo)
    if not multi:
        err_line("machine: %s (source: %s)" % (machines[0].id, "explicit" if (args.all or machines_arg) else source))
    err_line("snapshot: %s (runner %s)" % (snapshot.sha, snapshot.runner_key))
    if snapshot.excluded:
        warn_line("excluded %d untracked secret-like path(s) from the snapshot; tracked files are included" % len(snapshot.excluded))
    sys.stderr.flush()
    printer = _ExecPrinter(multi)
    if not multi:
        result = _exec_target(machines[0], cfg, repo, snapshot, argv, args.timeout, printer, [], threading.Lock(), env_pairs)
        if fallback_local and result.status == "error" and result.error is not None and _fallback_allowed_error(result.error):
            return _fallback_to_local(argv, repo, args.timeout, env_pairs, _first_line(result.error.message) or result.error.message)
        return _finish_single_exec(result, args.timeout)
    results: Dict[int, ExecResult] = {}
    active_procs: List[subprocess.Popen] = []
    proc_lock = threading.Lock()
    def report_multi(result: ExecResult) -> None:
        if result.status == "error":
            if result.error is not None: printer.error(result.machine_id, result.error)
            elif not result.setup_remote:
                printer.line(result.machine_id, "%s: error: [exec] %s" % (PROG, result.detail))
                printer.line(result.machine_id, "next: inspect the output above and retry; nothing local was changed")
        elif result.status == "timeout":
            for line in _exec_timeout_lines(result.machine_id, args.timeout or 0): printer.line(result.machine_id, line)
        elif result.status == "interrupted":
            printer.line(result.machine_id, "%s: interrupted; killed the local ssh process group (the remote command may still be running)" % PROG)
    def worker(index: int, machine: Machine) -> None:
        try:
            result = _exec_target(machine, cfg, repo, snapshot, argv, args.timeout, printer, active_procs, proc_lock, env_pairs)
        except BaseException as exc:  # keep other targets running; report as this target's failure
            result = ExecResult(machine.id, "error", detail="unexpected error: %s" % exc)
        report_multi(result)
        results[index] = result
    threads = []
    for index, machine in enumerate(machines):
        thread = threading.Thread(target=worker, args=(index, machine), daemon=True)
        threads.append(thread); thread.start()
    try:
        for thread in threads: thread.join()
    except KeyboardInterrupt:
        with proc_lock: procs = list(active_procs)
        for proc in procs: _kill_group(proc, force=True)
        for thread in threads: thread.join(timeout=2.0)
        err_line("%s: interrupted; killed local ssh process groups (remote commands may still be running)" % PROG)
        err_line("next: check the remote runners; no local worktree, index, branch or HEAD was changed")
        return 130
    ordered = [results.get(index) or ExecResult(machines[index].id, "error", detail="no result") for index in range(len(machines))]
    out_line("summary:")
    for result in ordered:
        if result.status == "exit": out_line("  %s: exit %d" % (result.machine_id, result.code if result.code is not None else 0))
        elif result.status == "timeout": out_line("  %s: timeout (%ss)" % (result.machine_id, _format_gb(args.timeout or 0)))
        elif result.status == "interrupted": out_line("  %s: interrupted" % result.machine_id)
        else:
            detail = result.detail
            if result.error is not None: detail = _first_line(result.error.message) or result.error.message
            out_line("  %s: error (%s)" % (result.machine_id, detail))
    return 0 if all(result.status == "exit" and result.code == 0 for result in ordered) else 1
def _git_non_ff_error(text: str) -> bool:
    lower = (text or "").lower()
    if "non-fast-forward" in lower or "fetch first" in lower: return True
    if "[remote rejected]" in lower or "hook declined" in lower or "pre-receive hook" in lower: return False
    return "[rejected]" in lower
def _git_error_detail(machine: Machine, text: Optional[str]) -> str:
    redacted = _redact(machine, text or "")
    lines = [line.strip() for line in redacted.splitlines() if line.strip()]
    for line in lines:
        if "[remote rejected]" in line or "[rejected]" in line or "hook declined" in line: return line
    for line in lines:
        if line.startswith(("fatal:", "error:", "remote:", "!")) or "rejected" in line.lower() or "couldn't find" in line.lower(): return line
    return lines[0] if lines else ""
def _cmd_send(args: Any, repo: Repo) -> int:
    cfg = load_config(repo)
    _print_config_warnings(cfg)
    active = read_active(repo)
    if not active: raise UsageError("no active workspace to send to", hint="run `remotree open <branch>` first, then `remotree send`", gate="workspace")
    branch = active["branch"]
    sel = select_machine(cfg, active, args.machine, allow_active_fallback=False)
    machine = sel.machine
    if args.ref:
        ref = args.ref
        if ref.startswith("-") or any(ord(ch) < 32 or ord(ch) == 127 for ch in ref): raise UsageError("invalid --ref %r" % ref, hint="pass a local branch name, tag or commit, e.g. --ref feat-x")
        ref_label = ref
    else:
        current = current_local_branch(repo)
        if not current: raise UsageError("detached HEAD and no --ref given", hint="pass `--ref <local-branch-or-sha>` naming the commit to send", gate="send")
        ref = current
        ref_label = current
    sha = resolve_commit(repo, ref)
    if not sha: raise RemotreeError("local ref %r does not resolve to a commit" % ref, hint="pass `--ref <local-branch-or-sha>` with a commit that exists locally", gate="local ref")
    if local_dirty(repo): warn_line("local checkout has uncommitted changes; only committed refs travel")
    if ref_label != branch and not ref_label.startswith("refs/heads/" + branch): warn_line("local ref %r is being sent to remote branch '%s'" % (ref_label, branch))
    pre = remote_records(machine, send_precheck_script(cfg, branch), timeout=90.0, gate="send")
    pre_head = first(pre, "head") or ""
    remote_home_abs = first(pre, "home") or remote_home(machine)
    root_abs = expand_root_abs(cfg.root_raw, remote_home_abs)
    git_dir_abs = root_abs.rstrip("/") + "/" + cfg.repo_key + ".git"
    url = git_url(machine, git_dir_abs)
    dest = "refs/remotes/origin/" + branch
    push_argv = ["git", "-C", repo.toplevel, "push", url, "%s:%s" % (sha, dest)]
    try:
        push = run_local(push_argv, env=git_ssh_env(), timeout=300.0)
    except RemotreeError:
        raise
    except subprocess.TimeoutExpired:
        raise RemotreeError("git push to machine '%s' timed out" % machine.id, hint="check the connection (`remotree status`) and retry; the worktree was not changed", gate="send")
    push_output = (push.stdout or "") + (push.stderr or "")
    if push.returncode != 0:
        detail = _git_error_detail(machine, push.stderr or push.stdout) or "push rejected"
        if _git_non_ff_error(push_output): raise RemotreeError( "push to %s on machine '%s' was rejected: not a fast-forward of the existing remote ref (%s)" % (dest, machine.id, detail), hint="run `remotree bring` to review the remote commits, reconcile (merge/rebase) locally, then " "`remotree send` again; nothing was forced and the remote worktree was not changed", gate="send", )
        raise RemotreeError( "could not push %s to machine '%s': %s" % (dest, machine.id, detail), hint="the remote rejected the push (for example a hook or permission rule); check the message above and retry; nothing was forced and the remote worktree was not changed", gate="send", )
    proc, merge_recs = ssh_exec(machine, send_merge_script(cfg, branch), timeout=180.0, gate="send")
    merge_status = first(merge_recs, "status") or "unknown"
    old_sha = first(merge_recs, "old") or ""
    new_sha = first(merge_recs, "new") or ""
    if proc.returncode != 0:
        error = first(merge_recs, "error") or "remote fast-forward failed"
        hint = first(merge_recs, "next") or "inspect the remote worktree; nothing was forced"
        detail_old = old_sha or pre_head
        raise RemotreeError( "%s (remote HEAD %s, target %s)" % (error, _short(detail_old), _short(new_sha or sha)), hint="%s; push updated %s to %s" % (hint, dest, _short(sha)), gate=first(merge_recs, "gate") or "send", )
    if merge_status == "up_to_date":
        out_line("machine: %s (source: %s)" % (machine.id, sel.source))
        out_line("branch: %s" % branch)
        out_line("pushed: %s -> %s (already up to date)" % (_short(sha), dest))
        out_line("remote: up to date at %s" % _short(new_sha or sha))
        out_line("worktree: %s" % worktree_display(cfg, branch))
        return 0
    out_line("machine: %s (source: %s)" % (machine.id, sel.source))
    out_line("branch: %s" % branch)
    out_line("pushed: %s -> %s" % (_short(sha), dest))
    out_line("remote: %s -> %s (fast-forwarded)" % (_short(old_sha or pre_head), _short(new_sha)))
    out_line("worktree: %s" % worktree_display(cfg, branch))
    return 0
def _cmd_bring(args: Any, repo: Repo) -> int:
    cfg = load_config(repo)
    _print_config_warnings(cfg)
    active = read_active(repo)
    if args.branch: branch = validate_branch(repo, args.branch)
    elif active: branch = active["branch"]
    else: raise UsageError("no active workspace and no branch given", hint="run `remotree open <branch>` first, or pass a branch: `remotree bring <branch>`", gate="workspace")
    sel = select_machine(cfg, active, args.machine, allow_active_fallback=False)
    machine = sel.machine
    remote_home_abs = remote_home(machine)
    root_abs = expand_root_abs(cfg.root_raw, remote_home_abs)
    git_dir_abs = root_abs.rstrip("/") + "/" + cfg.repo_key + ".git"
    url = git_url(machine, git_dir_abs)
    dest = "refs/remotes/%s/%s/%s" % (GIT_REFS_NAMESPACE, machine.id, branch)
    old = resolve_commit(repo, dest)
    fetch_argv = ["git", "-C", repo.toplevel, "fetch", "--no-tags", url, "refs/heads/%s:%s" % (branch, dest)]
    try:
        fetch = run_local(fetch_argv, env=git_ssh_env(), timeout=300.0)
    except RemotreeError:
        raise
    except subprocess.TimeoutExpired:
        raise RemotreeError("git fetch from machine '%s' timed out" % machine.id, hint="check the connection (`remotree status`) and retry; local branches were not touched", gate="bring")
    fetch_output = (fetch.stdout or "") + (fetch.stderr or "")
    if fetch.returncode != 0:
        lower = fetch_output.lower()
        detail = _git_error_detail(machine, fetch.stderr or fetch.stdout) or "fetch failed"
        if "couldn't find remote ref" in lower or "no such remote ref" in lower or "could not find remote ref" in lower: raise RemotreeError( "remote branch '%s' does not exist on machine '%s'" % (branch, machine.id), hint="check the branch name (`remotree status`) or open the workspace first; nothing local changed", gate="bring", )
        if _git_non_ff_error(fetch_output): raise RemotreeError( "local review ref %s would need a non-fast-forward update (remote branch '%s' history was rewritten)" % (dest, branch), hint="inspect with `git log --oneline %s`; move or delete that review ref yourself " "(e.g. `git update-ref -d %s`) and retry; remotree never force-fetches and no local branch was touched" % (dest, dest), gate="bring", )
        raise RemotreeError( "could not fetch branch '%s' from machine '%s': %s" % (branch, machine.id, detail), hint="check that the remote bare repo and branch exist (`remotree status`) and that SSH works; nothing local changed", gate="bring", )
    new = resolve_commit(repo, dest)
    if not new: raise RemotreeError("fetch reported success but %s does not resolve" % dest, hint="inspect the local repo refs and retry", gate="bring")
    status = "up to date" if old == new else ("updated" if old else "created")
    out_line("machine: %s (source: %s)" % (machine.id, sel.source))
    out_line("branch: %s" % branch)
    out_line("review ref: %s" % dest)
    out_line("old: %s" % (old or "(none)"))
    out_line("new: %s" % new)
    out_line("status: %s" % status)
    out_line("next: review with `git show %s` or `git log %s`; local branches were not merged, reset, checked out or deleted" % (dest, dest))
    return 0
def _cmd_close(args: Any, repo: Repo) -> int:
    state_file = state_display(repo)
    try:
        active = read_active(repo)
    except RemotreeError as exc:
        try:
            os.unlink(state_path(repo))
        except FileNotFoundError:
            pass
        except OSError as unlink_exc:
            out_line("closed: active state was unreadable and could NOT be removed (%s): %s" % (state_file, unlink_exc.strerror or unlink_exc))
            out_line("warning: %s" % exc.message)
            out_line("next: fix permissions or remove that file yourself, then rerun `remotree close`; nothing else was changed")
            return 1
        if os.path.exists(state_path(repo)):
            out_line("closed: active state was unreadable and could NOT be removed (%s)" % state_file)
            out_line("warning: %s" % exc.message)
            out_line("next: remove that file yourself, then rerun `remotree close`; nothing else was changed")
            return 1
        out_line("closed: active state was unreadable and was removed (%s)" % state_file)
        out_line("warning: %s" % exc.message)
        out_line("next: selection returns to default/auto; worktree, branch and remote repo were left in place")
        return 0
    if not active:
        out_line("close: nothing active (%s)" % state_file)
        out_line("next: run `remotree open <branch>` to create and select a workspace")
        return 0
    machine_id = active["machine"]
    branch = active["branch"]
    warnings: List[str] = []
    stopped: Optional[bool] = None
    session: Optional[str] = None
    if args.stop:
        cfg: Optional[Config] = None
        try:
            cfg = load_config(repo)
        except RemotreeError as exc:
            warnings.append("could not load configuration to stop the session (%s); cleared local state only" % exc.message)
        if cfg is not None:
            if not cfg.has_machine(machine_id): warnings.append("active machine '%s' is no longer in REMOTREE_MACHINES; cleared local state only" % machine_id)
            else:
                machine = cfg.machine(machine_id)
                repo_key = repo_key_from_state(active, branch, cfg.repo_key)
                session = session_name(repo_key, machine_id, branch)
                try:
                    recs = remote_records(machine, stop_session_script(session), timeout=60.0, gate="close")
                    stopped = first(recs, "stopped") == "1"
                    reason = first(recs, "reason") or ""
                    if not stopped: warnings.append("no tmux session was killed%s" % ((" (" + reason + ")") if reason else ""))
                except RemotreeError as exc:
                    warnings.append("could not reach machine '%s' to stop the session (%s); cleared local state only" % (machine_id, exc.message))
    cleared = clear_active(repo)
    out_line("closed: active workspace machine=%s branch=%s (%s)" % (machine_id, branch, state_file))
    if args.stop:
        if stopped: out_line("stop: killed tmux session %s (only that exact session)" % session)
        else: out_line("stop: no tmux session was killed")
    for warning in warnings: out_line("warning: %s" % warning)
    out_line("next: selection returns to default/auto; worktree, branch and remote repo were left in place")
    return 0
@dataclass
class CleanupPlan:
    targets: List[Dict[str, Any]] = field(default_factory=list)
    blockers: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    sessions: List[str] = field(default_factory=list)
    skip_notes: List[str] = field(default_factory=list)
    repo_exists: bool = False
    repo_bare: bool = False
    repo_managed: bool = False
    repo_path: str = ""
    repo_base: Optional[str] = None
    remove_repo: bool = False
    active_removed: bool = False
    state_display: str = ""
    root_display: str = ""
    tree_symlink: bool = False
    runners: List[Dict[str, Any]] = field(default_factory=list)
    runner_targets: List[Dict[str, Any]] = field(default_factory=list)
    foreign_runners: List[Dict[str, Any]] = field(default_factory=list)
    lock_entries: List[Dict[str, Any]] = field(default_factory=list)
def _cleanup_plan(cfg: Config, machine: Machine, active: Optional[Dict[str, Any]], branch: Optional[str], discard_dirty: bool, remove_repo: bool) -> Tuple[CleanupPlan, List[Tuple[str, str]]]:
    recs = remote_records(machine, cleanup_inspect_script(cfg, machine.id), timeout=120.0, gate="cleanup")
    plan = CleanupPlan( repo_path=first(recs, "git_dir") or "", repo_base=first(recs, "repo_base") or None, remove_repo=remove_repo, state_display=state_display(cfg.repo), root_display=first(recs, "root") or cfg.root_raw, )
    plan.repo_exists = first(recs, "repo_exists") == "1"
    plan.repo_bare = first(recs, "repo_bare") == "1"
    plan.repo_managed = first(recs, "repo_managed") == "1"
    plan.tree_symlink = first(recs, "tree_symlink") == "1"
    root_symlink = first(recs, "root_symlink") == "1"
    git_symlink = first(recs, "git_dir_symlink") == "1"
    if root_symlink: plan.blockers.append("remote root %s is a symlink; cleanup refuses symlinked roots" % plan.root_display)
    if plan.tree_symlink: plan.blockers.append("a worktree directory under the remote root is a symlink; cleanup refuses symlinks")
    if git_symlink: plan.blockers.append("remote repo path %s is a symlink; cleanup refuses symlinks" % plan.repo_path)
    if plan.repo_exists and not plan.repo_bare and not git_symlink: plan.blockers.append("remote path %s exists but is not a bare git repo; refusing to touch it" % plan.repo_path)
    if plan.repo_bare and not plan.repo_managed: plan.blockers.append("remote path %s is not managed by remotree (missing remotree.managed); refusing to touch it" % plan.repo_path)
    worktrees: List[Dict[str, Any]] = []
    for value in all_of(recs, "worktree"):
        parts = value.split(SEP)
        if len(parts) < 8 or ",bare," in parts[2]: continue
        dc_raw = parts[3]; ip_raw = parts[4]; ig_raw = parts[8] if len(parts) > 8 else "0"
        broken = (not dc_raw.isdigit()) or (not ig_raw.isdigit()) or ip_raw == "error"
        worktrees.append({ "path": parts[0], "branch": parts[1] or None, "flags": parts[2], "dirty": int(dc_raw) if dc_raw.isdigit() else 0, "in_progress": None if ip_raw in ("", "error") else ip_raw, "ignored": int(ig_raw) if ig_raw.isdigit() else 0, "broken": broken, "inroot": parts[5] == "1", "rel": parts[6], "link": parts[7] == "1", })
    branches = all_of(recs, "branch")
    sessions_present = set(all_of(recs, "session"))
    tmux_ok = first(recs, "tmux_ok") == "1"
    plan.tree_symlink = plan.tree_symlink or any(wt["link"] for wt in worktrees)
    if first(recs, "runner_tree_symlink") == "1": plan.blockers.append("a runner directory under the remote root is a symlink; cleanup refuses symlinked runner paths")
    if first(recs, "lock_tree_symlink") == "1": plan.blockers.append("a lock directory under the remote root is a symlink; cleanup refuses symlinked lock paths")
    for value in all_of(recs, "runner"):
        parts = value.split(SEP)
        if len(parts) < 6: continue
        plan.runners.append({"path": parts[0], "key": parts[1], "state": parts[2], "link": parts[3] == "1", "locked": parts[4] == "1", "reason": parts[5]})
    for value in all_of(recs, "foreign_runner"):
        parts = value.split(SEP)
        if len(parts) < 2: continue
        plan.foreign_runners.append({"path": parts[0], "key": parts[1], "link": (len(parts) > 2 and parts[2] == "1")})
    for value in all_of(recs, "lock"):
        parts = value.split(SEP)
        if len(parts) < 2: continue
        key = parts[1][:-len(".lock")] if parts[1].endswith(".lock") else parts[1]
        plan.lock_entries.append({"path": parts[0], "key": key})
    if branch is not None:
        found = [wt for wt in worktrees if wt["branch"] == branch]
        if not found:
            plan.skip_notes.append("branch '%s' is not checked out in a worktree; its branch (if it exists) stays" % branch)
            branch_exists = branch in branches
            if not branch_exists: plan.skip_notes.append("branch '%s' does not exist in the remote bare repo" % branch)
        else:
            wt = found[0]
            if not wt["inroot"] or wt["rel"] != branch: plan.blockers.append("branch '%s' is checked out at %s, which is not the tool-owned worktree path; refusing to touch it" % (branch, wt["path"]))
            elif wt["link"]: plan.blockers.append("worktree path %s contains a symlink; refusing to remove it" % wt["path"])
            else: _cleanup_add_target(plan, wt, discard_dirty)
        session_candidates = {session_name(cfg.repo_key, machine.id, branch)}
        if active and active.get("machine") == machine.id and active.get("branch") == branch: session_candidates.add(session_name(repo_key_from_state(active, branch, cfg.repo_key), machine.id, branch))
    else:
        for wt in worktrees:
            if not wt["inroot"] or (wt["branch"] and wt["rel"] != wt["branch"]):
                plan.skip_notes.append("worktree %s is not tool-owned (registered outside the expected path); leaving it alone" % wt["path"])
                continue
            if wt["link"]:
                plan.blockers.append("worktree path %s contains a symlink; refusing to remove it" % wt["path"])
                continue
            if wt["branch"] is None:
                plan.skip_notes.append("detached worktree %s is not tool-owned; leaving it alone" % wt["path"])
                continue
            _cleanup_add_target(plan, wt, discard_dirty)
        session_candidates = set()
        for b in set(branches + [wt["branch"] for wt in worktrees if wt["branch"]]): session_candidates.add(session_name(cfg.repo_key, machine.id, b))
        if active and active.get("machine") == machine.id:
            alt_key = repo_key_from_state(active, active["branch"], cfg.repo_key)
            session_candidates.add(session_name(alt_key, machine.id, active["branch"]))
            session_candidates.add(session_name(cfg.repo_key, machine.id, active["branch"]))
    target_branches = {wt["branch"] for wt in plan.targets}
    plan.sessions = sorted(s for s in sessions_present if s in session_candidates)
    if plan.sessions and not tmux_ok: plan.warnings.append("tmux is not installed; sessions cannot be running")
    scope_all = branch is None
    runner_candidates = list(plan.runners) if scope_all else [r for r in plan.runners if r["key"] == branch]
    candidate_keys = {r["key"] for r in runner_candidates}
    for runner in runner_candidates:
        if runner["link"] or runner["state"] != "owned":
            reason = runner["reason"] or ("symlink in path" if runner["link"] else runner["state"])
            plan.blockers.append("runner %s is not a safe tool-owned runner (%s); refusing to touch it" % (runner["path"], reason))
            continue
        if runner["locked"]:
            plan.blockers.append("runner %s is busy (its lock is held); wait for the running command to finish, then rerun cleanup" % runner["path"])
            continue
        plan.runner_targets.append(runner)
    for foreign in plan.foreign_runners:
        if not (scope_all or foreign["key"] == branch): continue
        if foreign["link"]:
            plan.blockers.append("runner path %s is a symlink; refusing cleanup" % foreign["path"])
        elif remove_repo:
            plan.blockers.append("path %s under the runner directory is not a tool-owned runner; refusing --remove-repo while it exists" % foreign["path"])
        else:
            plan.skip_notes.append("runner path %s is not tool-owned; leaving it alone" % foreign["path"])
    for lock in plan.lock_entries:
        if scope_all:
            if lock["key"] in candidate_keys: continue
            plan.blockers.append("runner lock %s exists (a command may be running, or a stale lock remains); wait or remove it manually before cleanup" % lock["path"])
        else:
            if lock["key"] != branch: continue
            if branch in candidate_keys: continue
            plan.blockers.append("runner lock %s exists for branch '%s' (a command may be running, or a stale lock remains); wait or remove it manually before cleanup" % (lock["path"], branch))
    if remove_repo:
        if plan.repo_exists and not plan.repo_bare and not git_symlink: plan.blockers.append("remote path %s is not a bare git repo; refusing --remove-repo" % plan.repo_path)
        remaining = [wt for wt in worktrees if wt["branch"] not in target_branches or not wt["inroot"] or wt["rel"] != wt["branch"]]
        for wt in remaining: plan.blockers.append("worktree %s remains and is not tool-owned; refusing --remove-repo while it exists" % wt["path"])
    if active and active.get("machine") == machine.id and (branch is None or active.get("branch") == branch): plan.active_removed = True
    for wt in plan.targets:
        if wt["state"] == "dirty":
            if wt.get("dirty"): plan.warnings.append("--discard-dirty: uncommitted work in %s will be lost" % wt["path"])
            if wt.get("ignored"): plan.warnings.append("--discard-dirty: %d ignored entries in %s will be removed" % (wt["ignored"], wt["path"]))
    return plan, recs
def _cleanup_add_target(plan: CleanupPlan, wt: Dict[str, Any], discard_dirty: bool) -> None:
    flags = wt["flags"]
    locked = ",locked," in flags
    missing = ",prunable," in flags or False
    dirty = wt["dirty"] > 0 or bool(wt["in_progress"])
    ignored = int(wt.get("ignored") or 0)
    if locked:
        plan.blockers.append("worktree %s is locked; unlock it manually (git worktree unlock) before cleanup" % wt["path"])
        return
    if wt["branch"] is None:
        plan.blockers.append("worktree %s is detached; refusing to remove it" % wt["path"])
        return
    if wt.get("broken"):
        plan.blockers.append("worktree %s is broken (git cannot read its state); repair it (git worktree repair) or inspect/remove it manually" % wt["path"])
        return
    if missing:
        plan.targets.append({"branch": wt["branch"], "path": wt["path"], "state": "missing", "dirty": False, "ignored": 0})
        return
    if dirty or ignored:
        if discard_dirty:
            plan.targets.append({"branch": wt["branch"], "path": wt["path"], "state": "dirty", "dirty": dirty, "ignored": ignored})
        else:
            if dirty:
                if wt["in_progress"]: reason = "in progress (%s)" % wt["in_progress"]
                else: reason = "dirty (%d uncommitted entries)" % wt["dirty"]
                plan.blockers.append( "worktree %s is %s; commit or stash the work, or pass --discard-dirty with --apply (uncommitted work is lost)" % (wt["path"], reason))
            if ignored:
                plan.blockers.append("worktree %s has %d ignored entries (for example .env or caches) that cleanup would delete; move them out of the worktree, or pass --discard-dirty with --apply (ignored work is lost)" % (wt["path"], ignored))
        return
    plan.targets.append({"branch": wt["branch"], "path": wt["path"], "state": "clean", "dirty": False, "ignored": 0})
def _cleanup_next_step(machine: Machine, branch: Optional[str], remove_repo: bool) -> str:
    parts = ["remotree cleanup"]
    if branch: parts.append(branch)
    parts.extend(["-m", machine.id])
    if remove_repo: parts.append("--remove-repo")
    parts.append("--apply")
    return "rerun `%s` to apply" % " ".join(parts)
def _cmd_cleanup(args: Any, repo: Repo) -> int:
    cfg = load_config(repo)
    branch: Optional[str] = None
    if args.branch:
        branch = validate_branch(repo, args.branch)
        if args.remove_repo: raise UsageError("--remove-repo cannot be combined with a branch", hint="use `remotree cleanup -m <id> --apply --remove-repo` to remove all worktrees and the bare repo, " "or `remotree cleanup <branch> --apply` for one workspace", gate="cleanup")
    active = read_active(repo)
    if args.machine:
        machine = cfg.machine(args.machine)
        source = "explicit"
    elif active and active.get("machine"):
        active_id = active["machine"]
        if not cfg.has_machine(active_id): raise RemotreeError( "active machine '%s' is no longer in REMOTREE_MACHINES" % active_id, hint="pass -m <id> for a configured machine; cleanup never auto-selects", gate="cleanup", )
        machine = cfg.machine(active_id)
        source = "active"
    else: raise UsageError( "cleanup needs an explicit machine or an active workspace", hint="pass -m <id> (for example `remotree cleanup -m dev-1 --apply`), or run `remotree open <branch>` first; " "cleanup never auto-selects", gate="cleanup", )
    plan, _recs = _cleanup_plan(cfg, machine, active, branch, bool(args.discard_dirty), bool(args.remove_repo))
    mode = "apply" if args.apply else "preview; no changes made; pass --apply to remove"
    out_line("machine: %s (source: %s)" % (machine.id, source))
    out_line("%s cleanup (%s)" % (PROG, mode))
    _print_config_warnings(cfg, "stdout")
    out_line("repo: %s (root %s)" % (cfg.repo_key, plan.root_display))
    if not plan.repo_exists and branch is None: out_line("remote repo: missing (%s)" % plan.repo_path)
    elif plan.repo_bare and plan.repo_managed: out_line("remote repo: %s (bare, managed, base %s)" % (plan.repo_path, plan.repo_base or "unset"))
    elif plan.repo_bare: out_line("remote repo: %s (bare, NOT managed by remotree)" % plan.repo_path)
    else: out_line("remote repo: %s (not a bare repo)" % plan.repo_path)
    for note in plan.skip_notes: out_line("note: %s" % note)
    plan_lines: List[str] = []
    for wt in plan.targets:
        if wt["state"] == "missing": plan_lines.append("prune stale worktree registration %s (branch %s)" % (wt["path"], wt["branch"]))
        elif wt["state"] == "dirty":
            detail = "; uncommitted work is lost" if wt.get("dirty") else "; ignored work is lost"
            if wt.get("ignored"): detail += "; %d ignored entries removed" % wt["ignored"]
            plan_lines.append("force-remove dirty worktree %s (branch %s%s)" % (wt["path"], wt["branch"], detail))
        else: plan_lines.append("remove worktree %s (branch %s)" % (wt["path"], wt["branch"]))
    for runner in plan.runner_targets: plan_lines.append("remove runner %s (disposable cache; ignored build caches are lost)" % runner["path"])
    for session in plan.sessions: plan_lines.append("kill tmux session %s (only that exact session)" % session)
    if plan.targets:
        plan_lines.append("prune stale worktree metadata in the bare repo")
        plan_lines.append("remove the empty worktree directory for this repo if it becomes empty")
    if plan.runner_targets: plan_lines.append("remove empty runner and lock parent directories for this repo if they become empty")
    if args.remove_repo:
        if plan.repo_exists: plan_lines.append("remove bare repo %s" % plan.repo_path)
        else: plan_lines.append("bare repo already absent (%s)" % plan.repo_path)
    if plan.active_removed: plan_lines.append("remove local active state %s" % plan.state_display)
    if plan.blockers:
        out_line("blockers:")
        for blocker in plan.blockers: out_line("  - %s" % blocker)
        for warning in plan.warnings: out_line("warning: %s" % warning)
        out_line("blockers: %d; nothing was removed" % len(plan.blockers))
        out_line("next: resolve the blocker(s) above and rerun `remotree cleanup`; no worktree, session, runner, repo or state was changed")
        return 1
    for warning in plan.warnings: out_line("warning: %s" % warning)
    if not args.apply:
        out_line("plan:")
        if plan_lines:
            for item in plan_lines: out_line("  " + item)
        else: out_line("  nothing to remove")
        out_line("next: %s" % _cleanup_next_step(machine, branch, bool(args.remove_repo)))
        return 0
    if not plan_lines:
        out_line("cleaned: nothing to remove on machine '%s' for repo '%s'" % (machine.id, cfg.repo_key))
        if plan.active_removed:
            removed = clear_active(repo)
            out_line("local state: %s" % ("removed (%s)" % plan.state_display if removed else "already absent"))
        elif active: out_line("local state: kept (%s; active workspace is %s on %s)" % (plan.state_display, active["branch"], active["machine"]))
        else: out_line("local state: no active state (%s)" % plan.state_display)
        out_line("next: selection returns to default/auto when a workspace is closed; nothing was changed")
        return 0
    target_branches = [wt["branch"] for wt in plan.targets]
    target_runners = [runner["key"] for runner in plan.runner_targets]
    apply_script = cleanup_apply_script(cfg, machine.id, target_branches, plan.sessions, bool(args.discard_dirty), bool(args.remove_repo), target_runners=target_runners, scope_branch=branch)
    proc, recs = ssh_exec(machine, apply_script, timeout=300.0, gate="cleanup")
    if proc.returncode != 0:
        err = first(recs, "error")
        if err: raise RemotreeError(err, hint=first(recs, "next"), gate=first(recs, "gate") or "cleanup")
        detail = _first_line(_redact(machine, proc.stderr or proc.stdout)) or ("exit %d" % proc.returncode)
        raise RemotreeError("cleanup failed on machine '%s': %s" % (machine.id, detail), hint="run `remotree cleanup` again to see what remains; rerunning is safe and idempotent", gate="cleanup")
    status = first(recs, "status") or "unknown"
    if status == "blocked":
        out_line("blockers:")
        for blocker in all_of(recs, "blocker"): out_line("  - %s" % blocker)
        out_line("nothing was removed")
        out_line("next: resolve the blocker(s) above and rerun `remotree cleanup`")
        return 1
    out_line("cleaned: machine=%s repo=%s" % (machine.id, cfg.repo_key))
    for warning in all_of(recs, "warning"): out_line("warning: %s" % warning)
    for wt in plan.targets:
        if wt["state"] == "missing": out_line("pruned: stale registration for %s" % wt["path"])
        else:
            out_line("removed worktree: %s (branch %s)" % (wt["path"], wt["branch"]))
            if wt["state"] == "dirty":
                if wt.get("dirty"): out_line("discarded: uncommitted work in %s was lost" % wt["path"])
                if wt.get("ignored"): out_line("discarded: %d ignored entries in %s were lost" % (wt["ignored"], wt["path"]))
    for name in all_of(recs, "session_killed"): out_line("killed session: %s" % name)
    for name in all_of(recs, "session_absent"): out_line("session already gone: %s" % name)
    for name in all_of(recs, "runner_removed"): out_line("removed runner: %s (disposable cache; ignored build caches were lost)" % name)
    for gone in all_of(recs, "dir_removed"): out_line("removed empty directory: %s" % gone)
    for gone in all_of(recs, "repo_removed"): out_line("removed bare repo: %s" % gone)
    for gone in all_of(recs, "repo_absent"): out_line("bare repo already absent: %s" % gone)
    out_line("branches: not deleted (worktree removal never deletes a branch%s)" % ("" if not args.remove_repo else "; --remove-repo removes the whole bare repo"))
    if plan.active_removed:
        try:
            removed = clear_active(repo)
        except RemotreeError:
            raise
        out_line("local state: %s" % ("removed (%s)" % plan.state_display if removed else "already absent"))
    elif active: out_line("local state: kept (%s; active workspace is %s on %s)" % (plan.state_display, active["branch"], active["machine"]))
    else: out_line("local state: no active state (%s)" % plan.state_display)
    out_line("next: nothing else was touched; rerunning cleanup is safe")
    return 0
# --- CLI ---
class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.print_usage(sys.stderr)
        sys.stderr.write("%s: error: [usage] %s\n" % (self.prog, message))
        sys.stderr.write("next: run `remotree --help` or `remotree <command> --help` for usage\n")
        raise SystemExit(2)
def _add_machine(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("-m", "--machine", metavar="ID", help="machine ID from REMOTREE_MACHINES (overrides active/default/auto)")
def build_parser() -> argparse.ArgumentParser:
    parser = _Parser( prog=PROG, description="Git worktrees on any SSH box - no daemon, no containers, no runtime.", epilog="Laptop needs python3, git and ssh. Remote needs sshd, git and bash; tmux is optional, only for `enter`. " "Machine addresses live in a gitignored .env at the repository root. Exit codes: 0 ok, 1 blocker/failure, 2 usage.", formatter_class=argparse.RawDescriptionHelpFormatter, )
    parser.add_argument("--version", action="version", version="%s %s" % (PROG, __version__))
    sub = parser.add_subparsers(dest="command", metavar="<command>")
    sub.required = True
    p = sub.add_parser("setup", help="local: generate managed SSH aliases from .env (preview; --apply writes)", description="Validate .env and generate ~/.config/remotree/ssh_config with one concrete Host block per " "machine plus a top-level Include in ~/.ssh/config. Previews by default; needs --apply to write. " "Removing a machine from .env removes its alias; conflicts under ssh -G stop the whole run.")
    p.add_argument("--apply", action="store_true", help="write the managed ssh_config and the top-level Include")
    p.set_defaults(handler=_cmd_setup)
    p = sub.add_parser("status", help="local + remote readiness (read-only)", description="Show configured machines, the active workspace, and remote readiness: ssh, disk, git, tmux, " "agent binary, bare repo, worktrees and tmux sessions. --json emits one JSON document (errors too).")
    _add_machine(p)
    p.add_argument("--json", action="store_true", help="emit one JSON document on stdout")
    p.set_defaults(handler=_cmd_status)
    p = sub.add_parser("open", help="make a workspace current: seed/update base, create or attach worktree, write state", description="Ensure the remote bare repo, seed/update the base with a fast-forward-only push, create or " "attach worktrees/<repo>/<branch>, and write .git/remotree/active.json. Idempotent; never " "resets, forces, prunes or removes. Branch defaults to the current local branch.")
    p.add_argument("branch", nargs="?", help="branch/workspace name (default: current local branch)")
    _add_machine(p)
    p.add_argument("--from", dest="from_ref", metavar="REF", default=None, help="local ref to seed/update the base from (default: current local branch on first use, " "else local refs/heads/<base>)")
    p.add_argument("--base", metavar="NAME", default=None, help="base branch name on the remote (default: recorded base, " "seed branch, or main)")
    p.set_defaults(handler=_cmd_open)
    p = sub.add_parser("enter", help="start/attach the workspace tmux session (shell or agent command)", description="Ensure a tmux session in the workspace worktree and attach on a TTY via ssh -t. On a " "non-TTY (or with --print) it ensures the detached session and prints the exact attach command " "instead of hanging. Default command: REMOTREE_AGENT if set, else a login shell.")
    p.add_argument("branch", nargs="?", help="branch/workspace name (default: active workspace)")
    _add_machine(p)
    group = p.add_argument_group("session command (mutually exclusive)")
    group.add_argument("--shell", action="store_true", help="force a login shell even if REMOTREE_AGENT is set")
    group.add_argument("--agent", metavar="CMD", default=None, help="command string to run in a remote login shell (overrides REMOTREE_AGENT)")
    p.add_argument("--print", dest="print_only", action="store_true", help="ensure the session but only print the attach command, even on a TTY")
    p.set_defaults(handler=_cmd_enter)
    p = sub.add_parser("run", usage="%(prog)s [branch] [-m ID] [--timeout N] -- ARGV...", help="run explicit argv in the workspace and stream output", description="Execute explicit argv over SSH in the workspace worktree, stream combined output, propagate " "the remote exit code, and optionally enforce a local timeout. No shell interpolation; no tmux. " "The command runs under a non-login bash in the worktree: tools on a login-only PATH " "(~/.local/bin, nvm, ...) need an absolute path or `remotree enter`.")
    p.add_argument("branch", nargs="?", help="branch/workspace name (default: active workspace)")
    _add_machine(p)
    p.add_argument("--timeout", metavar="N", type=float, default=None, help="local timeout in seconds (exit 1 if exceeded)")
    p.set_defaults(handler=_cmd_run)
    p = sub.add_parser("exec", usage="%(prog)s [-m ID ...] [--all] [--local] [--timeout N] [--env KEY=VALUE ...] [--fallback-local] -- ARGV...", help="run argv on a snapshot of the local worktree (remote runners or --local)", description="Local-first remote execution. Snapshot the LOCAL working tree as a root commit without touching your index, branch or HEAD: tracked changes/deletions and untracked non-ignored files are included; ignored files and untracked secret-like files are excluded. The snapshot is pushed to the managed remote hub under refs/remotree/snapshots/<sha> and run in a warm per-branch runner (~/.remotree/runners/<repo>/<branch>) that is reset to the snapshot (ignored build caches persist). Streamed output rewrites the canonical remote runner path to the local worktree path (line-buffered) so file:line references point at local files. -m is repeatable; --all fans out to every configured machine in parallel with [id] prefixes and a summary; --local runs argv locally without a snapshot or SSH; --timeout applies per target; --env passes explicit variables to the command only (never forwarded by default, values never echoed); --fallback-local runs locally once if a single target is unreachable or the snapshot push fails before the command starts. No shell interpolation; no remote Python or daemon.")
    p.add_argument("-m", "--machine", dest="machines", action="append", metavar="ID", default=None, help="target machine ID from REMOTREE_MACHINES (repeatable; overrides active/default/auto)")
    p.add_argument("--all", action="store_true", help="run on every configured machine in parallel (fan-out with [id] prefixes and a summary)")
    p.add_argument("--local", action="store_true", help="run argv locally in the worktree; no snapshot and no SSH (propagates the exact exit code)")
    p.add_argument("--timeout", metavar="N", type=float, default=None, help="per-target timeout in seconds (exit 1 if exceeded; kills the local ssh process group)")
    p.add_argument("--env", dest="env", action="append", metavar="KEY=VALUE", default=None, help="set an environment variable for the command only (repeatable; validated KEY; values are never echoed; applies to --local too)")
    p.add_argument("--fallback-local", dest="fallback_local", action="store_true", help="single remote target only: if the machine is unreachable or the snapshot push fails before the command runs, run argv locally once with a warning")
    p.set_defaults(handler=_cmd_exec)
    p = sub.add_parser("send", help="push a local ref to the remote tracking ref, then fast-forward the remote worktree", description="Requires the active workspace. Prechecks that the remote worktree is registered, on the " "workspace branch, clean and has no merge/rebase/cherry-pick/revert/bisect in progress. Pushes " "the local ref to refs/remotes/origin/<branch> (non-force, no delete/tags/prune), then runs " "merge --ff-only in the worktree. Never writes refs/heads/<branch> directly and never forces.")
    p.add_argument("--ref", metavar="REF", default=None, help="local ref to send (default: current local branch)")
    _add_machine(p)
    p.set_defaults(handler=_cmd_send)
    p = sub.add_parser("bring", help="fetch remote commits to a local review ref (never touches local branches)", description="Fetch the remote branch to refs/remotes/remotree/<machine>/<branch> (non-force, explicit " "refspec). Nothing is merged, reset, checked out or deleted locally; review the ref and integrate " "it yourself with your normal git.")
    p.add_argument("branch", nargs="?", help="branch/workspace name (default: active workspace)")
    _add_machine(p)
    p.set_defaults(handler=_cmd_bring)
    p = sub.add_parser("close", help="clear the active workspace; --stop kills only its tmux session", description="Clear .git/remotree/active.json. --stop also kills only the exact tmux session of the active " "workspace. Offline-safe and idempotent; the worktree, branch and remote repo are left in place.")
    p.add_argument("--stop", action="store_true", help="also kill the exact tmux session of the active workspace")
    p.set_defaults(handler=_cmd_close)
    p = sub.add_parser("cleanup", help="remove tool-owned remote state for this repo (preview; --apply removes)", description="Remove tool-owned worktrees, tmux sessions and local active state for this repo on the " "chosen machine, or one workspace when [branch] is given. Previews by default; --apply removes. " "Requires -m or an active workspace (never auto-selects). Dirty/in-progress/locked worktrees are " "blockers unless --discard-dirty with --apply. --remove-repo requires no branch and removes the " "exact bare repo only after all worktrees are gone. Only paths under REMOTREE_ROOT are touched.")
    p.add_argument("branch", nargs="?", help="clean only this workspace (default: all tool-owned worktrees for this repo)")
    _add_machine(p)
    p.add_argument("--remove-repo", action="store_true", help="also remove the bare repo (only without a branch; only with --apply)")
    p.add_argument("--discard-dirty", action="store_true", help="force-remove dirty/in-progress worktrees, losing uncommitted work (only with --apply)")
    p.add_argument("--apply", action="store_true", help="perform the removal; without it cleanup only previews the plan")
    p.set_defaults(handler=_cmd_cleanup)
    return parser
def main(argv: Optional[Sequence[str]] = None) -> int:
    if argv is None: argv = sys.argv[1:]
    argv = list(argv)
    run_argv: Optional[List[str]] = None
    parse_argv = argv
    verb = argv[0] if argv else ""
    if verb in ("run", "exec") and "--" in argv:
        index = argv.index("--")
        parse_argv = argv[:index]
        run_argv = argv[index + 1:]
    if verb in ("run", "exec") and "--" not in argv and "-h" not in argv and "--help" not in argv:
        if verb == "run": sys.stderr.write("%s: error: [usage] run needs `--` before the command argv\n" "next: for example `remotree run -- pnpm test` or `remotree run feat-x -m dev-1 -- npm test`\n" % PROG)
        else: sys.stderr.write("%s: error: [usage] exec needs `--` before the command argv\nnext: for example `remotree exec -- pnpm test` or `remotree exec -m dev-1 -- cargo test`\n" % PROG)
        return 2
    parser = build_parser()
    try:
        args = parser.parse_args(parse_argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 0
    command = args.command
    if command in ("run", "exec"):
        if run_argv is None:
            if command == "run": usage = ("%s: error: [usage] run needs `--` before the command argv\n" "next: for example `remotree run -- pnpm test` or `remotree run feat-x -m dev-1 -- npm test`\n" % PROG)
            else: usage = ("%s: error: [usage] exec needs `--` before the command argv\nnext: for example `remotree exec -- pnpm test` or `remotree exec -m dev-1 -- cargo test`\n" % PROG)
            sys.stderr.write(usage)
            return 2
        args.argv = run_argv
        if not args.argv:
            if command == "run": sys.stderr.write("%s: error: [usage] run needs a command after `--`\nnext: for example `remotree run -- pnpm test`\n" % PROG)
            else: sys.stderr.write("%s: error: [usage] exec needs a command after `--`\nnext: for example `remotree exec -- pnpm test`\n" % PROG)
            return 2
    repo: Optional[Repo] = None
    try:
        repo = discover_repo()
        return int(args.handler(args, repo))
    except RemotreeError as exc:
        if command == "status" and getattr(args, "json", False):
            doc: Dict[str, Any] = { "ok": False, "command": "status", "version": __version__, "repo": ({"name": _sanitize_repo_key(os.path.basename(repo.main_root.rstrip("/"))), "root": repo.main_root, "state_file": state_display(repo)} if repo is not None else None), "error": exc.message, "gate": exc.gate, "next": exc.hint, }
            _emit_json(doc)
            return exc.code
        err_line(format_error(exc))
        return exc.code
    except KeyboardInterrupt:
        err_line("%s: interrupted" % PROG)
        return 130
if __name__ == "__main__": sys.exit(main())
