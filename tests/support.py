"""Test harness: temp HOME, temp remote HOME, fake ssh/tmux, real local git.

Every "remote" operation in these tests runs through tests/fake_ssh.py, which
executes the remote bash script locally against a temporary remote HOME and
real bare repositories. No network and no real ssh/tmux are used.
"""

import json
import os
import pty
import select
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(TESTS_DIR)
REMOTREE_PY = os.path.join(REPO_ROOT, "remotree.py")
FAKE_SSH = os.path.join(TESTS_DIR, "fake_ssh.py")
FAKE_TMUX = os.path.join(TESTS_DIR, "fake_tmux.py")

DEFAULT_ENV = {
    "REMOTREE_MACHINES": "dev-1=owner@dev-1.example.invalid",
    "REMOTREE_DEFAULT": "dev-1",
}


def _run_git(args, cwd=None, env=None, check=True):
    base = os.environ.copy()
    base["LC_ALL"] = "C"
    base["GIT_TERMINAL_PROMPT"] = "0"
    if env:
        base.update(env)
    proc = subprocess.run(["git"] + list(args), cwd=cwd, env=base,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if check and proc.returncode != 0:
        raise AssertionError("git %s failed (%d): %s" % (args, proc.returncode, proc.stderr or proc.stdout))
    return proc


def write_wrapper(directory, name, target, python):
    path = os.path.join(directory, name)
    body = "#!/bin/sh\nexec %s -S -B %s \"$@\"\n" % (shlex.quote(python), shlex.quote(target))
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(body)
    os.chmod(path, 0o755)
    return path


class Harness:
    def __init__(self, repo_name="demo", env=None, remote_home_name="remote home@box", symlink_remote_home=False):
        self.repo_name = repo_name
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="remotree-test-"))
        self.main = os.path.join(self.tmp, repo_name)
        self.local_home = os.path.join(self.tmp, "local-home")
        self.remote_home = os.path.join(self.tmp, remote_home_name)
        self.remote_homes = {}
        self.bin_dir = os.path.join(self.tmp, "bin")
        for path in (self.main, self.local_home, self.remote_home, self.bin_dir, os.path.join(self.local_home, ".ssh")):
            os.makedirs(path, exist_ok=True)
        write_wrapper(self.bin_dir, "ssh", FAKE_SSH, sys.executable)
        write_wrapper(self.bin_dir, "tmux", FAKE_TMUX, sys.executable)
        fake_remote_home = self.remote_home
        if symlink_remote_home:
            # The remote "HOME" is reached through a symlinked ancestor; remotree must
            # canonicalize it, while helpers/assertions keep using the real path.
            self.remote_home_link = os.path.join(self.tmp, "remote-home-link")
            os.symlink(self.remote_home, self.remote_home_link)
            fake_remote_home = self.remote_home_link
        self.ssh_log_path = os.path.join(self.tmp, "ssh.log")
        self.tmux_log_path = os.path.join(self.tmp, "tmux.log")
        self.tmux_state_path = os.path.join(self.tmp, "tmux-state.json")
        self.env = os.environ.copy()
        for key in list(self.env):
            if key.startswith("REMOTREE_"):
                del self.env[key]
        self.env.update({
            "HOME": self.local_home,
            "PATH": self.bin_dir + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "FAKE_SSH_LOG": self.ssh_log_path,
            "FAKE_TMUX_LOG": self.tmux_log_path,
            "FAKE_TMUX_STATE": self.tmux_state_path,
            "FAKE_REMOTE_HOME": fake_remote_home,
        })
        for key in ("GIT_DIR", "GIT_WORK_TREE", "FAKE_UNREACHABLE", "FAKE_REMOTE_HOMES"):
            self.env.pop(key, None)
        # local repo
        _run_git(["init", "-q", "-b", "main"], cwd=self.main)
        _run_git(["config", "user.name", "Owner"], cwd=self.main)
        _run_git(["config", "user.email", "owner@example.invalid"], cwd=self.main)
        with open(os.path.join(self.main, ".gitignore"), "w", encoding="utf-8") as handle:
            handle.write(".env\n")
        with open(os.path.join(self.main, "README.md"), "w", encoding="utf-8") as handle:
            handle.write("demo\n")
        _run_git(["add", "-A"], cwd=self.main)
        _run_git(["commit", "-q", "-m", "initial"], cwd=self.main)
        self.write_env(env if env is not None else DEFAULT_ENV)

    # --- env / files ---------------------------------------------------------
    def write_env(self, values):
        path = os.path.join(self.main, ".env")
        if isinstance(values, str):
            text = values
        else:
            text = "".join("%s=%s\n" % (key, value) for key, value in values.items())
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)

    def add_env(self, **values):
        path = os.path.join(self.main, ".env")
        existing = {}
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as handle:
                for line in handle:
                    if "=" in line and not line.strip().startswith("#"):
                        key, value = line.rstrip("\n").split("=", 1)
                        existing[key] = value
        existing.update(values)
        self.write_env(existing)

    def remote_wt(self, branch):
        return os.path.join(self.remote_home, ".remotree", "worktrees", self.repo_name, branch)

    def add_machine_home(self, machine_id):
        """Give a machine ID its own fake remote HOME (for multi-machine fan-out)."""
        path = os.path.join(self.tmp, "remote-home-" + machine_id)
        os.makedirs(path, exist_ok=True)
        self.remote_homes[machine_id] = path
        self.env["FAKE_REMOTE_HOMES"] = json.dumps(self.remote_homes)
        return path

    def remote_home_for(self, machine="dev-1"):
        return self.remote_homes.get(machine, self.remote_home)

    def remote_git_dir(self, machine="dev-1"):
        return os.path.join(self.remote_home_for(machine), ".remotree", self.repo_name + ".git")

    def runner_dir(self, key, machine="dev-1"):
        return os.path.join(self.remote_home_for(machine), ".remotree", "runners", self.repo_name, key)

    def lock_dir(self, key, machine="dev-1"):
        return os.path.join(self.remote_home_for(machine), ".remotree", "locks", self.repo_name, key + ".lock")

    def remote_wt_for(self, branch, machine="dev-1"):
        return os.path.join(self.remote_home_for(machine), ".remotree", "worktrees", self.repo_name, branch)

    def state_file(self):
        return os.path.join(self.main, ".git", "remotree", "active.json")

    # --- running -------------------------------------------------------------
    def run(self, *args, cwd=None, env=None, timeout=40, input=None):
        merged = self.env.copy()
        if env:
            merged.update(env)
        return subprocess.run([sys.executable, "-S", "-B", REMOTREE_PY] + list(args),
                              cwd=cwd or self.main, env=merged, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=timeout, input=input)

    def run_tty(self, *args, timeout=20):
        master, slave = pty.openpty()
        proc = subprocess.Popen([sys.executable, "-S", "-B", REMOTREE_PY] + list(args),
                                cwd=self.main, env=self.env, stdin=slave, stdout=slave,
                                stderr=slave, close_fds=True)
        os.close(slave)
        chunks = []
        deadline = time.time() + timeout
        try:
            while True:
                ready, _, _ = select.select([master], [], [], 0.2)
                if ready:
                    try:
                        data = os.read(master, 65536)
                    except OSError:
                        data = b""
                    if not data:
                        break
                    chunks.append(data)
                else:
                    if proc.poll() is not None:
                        break
                    if time.time() > deadline:
                        proc.kill()
                        raise AssertionError("timed out waiting for TTY command")
            rc = proc.wait(timeout=5)
        finally:
            try:
                os.close(master)
            except OSError:
                pass
        return rc, b"".join(chunks).decode("utf-8", "replace")

    def git(self, *args, cwd=None):
        return _run_git(args, cwd=cwd or self.main)

    def remote_git(self, cwd, *args, home=None):
        env = {"HOME": home or self.remote_home}
        return _run_git(args, cwd=cwd, env=env)

    def local_commit(self, branch, name="file.txt", content="change\n", message="change"):
        """Create/checkout local branch at main and commit a file."""
        existing = _run_git(["show-ref", "--verify", "--quiet", "refs/heads/" + branch], cwd=self.main, check=False)
        if existing.returncode != 0:
            self.git("checkout", "-q", "-b", branch)
        else:
            self.git("checkout", "-q", branch)
        with open(os.path.join(self.main, name), "w", encoding="utf-8") as handle:
            handle.write(content)
        self.git("add", name)
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD").stdout.strip()

    def remote_commit(self, worktree, name="remote.txt", content="remote\n", message="remote change"):
        with open(os.path.join(worktree, name), "w", encoding="utf-8") as handle:
            handle.write(content)
        self.remote_git(worktree, "add", name)
        self.remote_git(worktree, "commit", "-q", "-m", message)
        return self.remote_git(worktree, "rev-parse", "HEAD").stdout.strip()

    def local_branch_exists(self, branch):
        proc = _run_git(["show-ref", "--verify", "--quiet", "refs/heads/" + branch], cwd=self.main, check=False)
        return proc.returncode == 0

    def ref_sha(self, ref, cwd=None, remote=False, home=None):
        env = {"HOME": home or self.remote_home} if remote else None
        proc = _run_git(["rev-parse", "--verify", "--quiet", ref], cwd=cwd or self.main, env=env, check=False)
        return proc.stdout.strip() if proc.returncode == 0 else None

    # --- inspection ----------------------------------------------------------
    def ssh_calls(self):
        if not os.path.exists(self.ssh_log_path):
            return []
        with open(self.ssh_log_path, "r", encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    def clear_ssh_log(self):
        if os.path.exists(self.ssh_log_path):
            os.unlink(self.ssh_log_path)

    def tmux_sessions(self):
        if not os.path.exists(self.tmux_state_path):
            return {}
        with open(self.tmux_state_path, "r", encoding="utf-8") as handle:
            return json.load(handle)

    def put_tmux_session(self, name, cwd=None, command=None):
        state = self.tmux_sessions()
        state[name] = {"cwd": cwd, "command": command}
        with open(self.tmux_state_path, "w", encoding="utf-8") as handle:
            json.dump(state, handle)

    def forget_tmux_session(self, name):
        state = self.tmux_sessions()
        state.pop(name, None)
        with open(self.tmux_state_path, "w", encoding="utf-8") as handle:
            json.dump(state, handle)

    def cleanup(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class RemotreeTest(unittest.TestCase):
    harness_kwargs = {}

    def setUp(self):
        self.h = Harness(**self.harness_kwargs)

    def tearDown(self):
        self.h.cleanup()

    # helpers shared by tests
    def open_ws(self, branch="feat-x", *extra):
        result = self.h.run("open", branch, "--from", "main", *extra)
        self.assertEqual(result.returncode, 0, "open failed:\nstdout: %s\nstderr: %s" % (result.stdout, result.stderr))
        return result

    def assert_ok(self, result):
        self.assertEqual(result.returncode, 0, "command failed:\nstdout: %s\nstderr: %s" % (result.stdout, result.stderr))

    def assert_fail(self, result, code=1):
        self.assertEqual(result.returncode, code, "expected exit %s:\nstdout: %s\nstderr: %s"
                         % (code, result.stdout, result.stderr))

    def assert_gate(self, result, gate=None, next_step=True):
        text = (result.stdout or "") + "\n" + (result.stderr or "")
        self.assertIn("error:", text)
        if gate:
            self.assertIn("[%s]" % gate, text)
        if next_step:
            self.assertIn("next:", text)
