#!/usr/bin/env python3
"""Black-box tests for `remotree exec`: local snapshot + warm remote runner + fan-out."""

import json
import os
import re
import select
import shutil
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import support  # noqa: E402
from support import REMOTREE_PY, RemotreeTest  # noqa: E402

MACHINES_TWO = "REMOTREE_MACHINES=dev-1=owner@dev-1.example.invalid,dev-2=owner@dev-2.example.invalid"


def read_text(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def snapshot_of(result):
    match = re.search(r"^snapshot: ([0-9a-f]{40,64}) \(runner (.+)\)$", result.stderr or "", re.M)
    if not match:
        raise AssertionError("no snapshot line in stderr:\nstdout: %s\nstderr: %s" % (result.stdout, result.stderr))
    return match.group(1), match.group(2)


class ExecTest(RemotreeTest):
    def linked_worktree(self, name, branch):
        path = os.path.join(self.h.tmp, name)
        self.h.git("worktree", "add", "-q", path, "-b", branch)
        return path

    def configure_two_machines(self, default="dev-1"):
        self.h.write_env("%s\nREMOTREE_DEFAULT=%s\n" % (MACHINES_TWO, default))
        self.h.add_machine_home("dev-2")

    def remote_git_for(self, machine, cwd, *args):
        return self.h.remote_git(cwd, *args, home=self.h.remote_home_for(machine))

    def wait_until(self, predicate, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.05)
        return predicate()


    def _setup_repo(self):
        h = self.h
        with open(os.path.join(h.main, ".gitignore"), "w", encoding="utf-8") as handle:
            handle.write(".env\ncache/\nignored.log\n")
        with open(os.path.join(h.main, "tracked.txt"), "w", encoding="utf-8") as handle:
            handle.write("tracked v1\n")
        h.git("add", ".gitignore", "tracked.txt")
        h.git("commit", "-q", "-m", "setup gitignore")


class TestExecCLI(ExecTest):
    def test_help_version_usage_and_flag_conflicts(self):
        self.h.clear_ssh_log()
        help_main = self.h.run("--help")
        self.assert_ok(help_main)
        for verb in ("setup", "status", "open", "enter", "run", "exec", "send", "bring", "close", "cleanup"):
            self.assertIn(verb, help_main.stdout)
        version = self.h.run("--version")
        self.assert_ok(version)
        self.assertEqual(version.stdout.strip(), "remotree 0.2.0")
        helptext = self.h.run("exec", "--help").stdout
        self.assertIn("exec [-m ID ...] [--all] [--local] [--timeout N] [--env KEY=VALUE ...] [--fallback-local] -- ARGV...", helptext)
        for needle in ("--all", "--local", "--timeout", "--machine", "--env", "--fallback-local", "refs/remotree/snapshots/", "runners"):
            self.assertIn(needle, helptext)
        # `exec` requires the explicit argv separator, and a command after it
        no_sep = self.h.run("exec", "echo", "hi")
        self.assertEqual(no_sep.returncode, 2)
        self.assertIn("`--`", no_sep.stderr)
        self.assertIn("next:", no_sep.stderr)
        empty = self.h.run("exec", "--")
        self.assertEqual(empty.returncode, 2)
        self.assertIn("after `--`", empty.stderr)
        self.assertIn("next:", empty.stderr)
        local_no_sep = self.h.run("exec", "--local")
        self.assertEqual(local_no_sep.returncode, 2)
        self.assertIn("`--`", local_no_sep.stderr)
        cases = [
            (("exec", "--json", "--", "echo", "hi"), "unrecognized arguments"),
            (("exec", "-m", "dev-1", "--all", "--", "echo", "hi"), "mutually exclusive"),
            (("exec", "--local", "-m", "dev-1", "--", "echo", "hi"), "--local cannot be combined"),
            (("exec", "--local", "--all", "--", "echo", "hi"), "--local cannot be combined"),
            (("exec", "-m", "nope", "--", "echo", "hi"), "unknown machine"),
            (("exec", "--timeout", "0", "--", "echo", "hi"), "--timeout must be a positive"),
            (("exec", "--timeout", "nan", "--", "echo", "hi"), "--timeout must be a positive"),
            (("exec", "--timeout", "abc", "--", "echo", "hi"), "invalid float value"),
            (("exec", "--fallback-local", "--all", "--", "echo", "hi"), "--fallback-local is only supported"),
            (("exec", "--fallback-local", "-m", "dev-1", "-m", "dev-2", "--", "echo", "hi"), "--fallback-local is only supported"),
            (("exec", "--fallback-local", "--local", "--", "echo", "hi"), "--fallback-local cannot be combined"),
            (("exec", "--env", "NOEQUALS", "--", "echo", "hi"), "expects KEY=VALUE"),
            (("exec", "--env", "BAD-NAME=secret-value", "--", "echo", "hi"), "invalid variable name"),
        ]
        for args, needle in cases:
            with self.subTest(args=args):
                result = self.h.run(*args)
                self.assertEqual(result.returncode, 2, "stdout: %s\nstderr: %s" % (result.stdout, result.stderr))
                self.assertIn(needle, result.stdout + result.stderr)
        self.assertEqual(self.h.ssh_calls(), [], "usage errors must not contact a machine")
        # --all is the fan-out format even when only one machine is configured
        all_one = self.h.run("exec", "--all", "--", "bash", "-c", "echo only")
        self.assert_ok(all_one)
        self.assertEqual(all_one.stdout, "[dev-1] only\nsummary:\n  dev-1: exit 0\n")
        self.assertNotIn("machine:", all_one.stderr)
        snapshot_of(all_one)
        # repeated -m for the same ID is deduped to a single clean-output target
        dedupe = self.h.run("exec", "-m", "dev-1", "-m", "dev-1", "--", "bash", "-c", "echo dedupe")
        self.assert_ok(dedupe)
        self.assertEqual(dedupe.stdout, "dedupe\n")
        self.assertIn("machine: dev-1 (source: explicit)", dedupe.stderr)

    def test_local_mode(self):
        self.h.clear_ssh_log()
        os.unlink(os.path.join(self.h.main, ".env"))
        with open(os.path.join(self.h.main, "local.txt"), "w", encoding="utf-8") as handle:
            handle.write("local value\n")
        snap_tmp = os.path.join(self.h.tmp, "local-tmp")
        os.makedirs(snap_tmp, exist_ok=True)
        ran = self.h.run("exec", "--local", "--", "bash", "-c", "pwd; cat local.txt; exit 7", env={"TMPDIR": snap_tmp})
        self.assertEqual(ran.returncode, 7, "stdout: %s\nstderr: %s" % (ran.stdout, ran.stderr))
        lines = ran.stdout.splitlines()
        self.assertEqual(os.path.realpath(lines[0]), os.path.realpath(self.h.main))
        self.assertEqual(lines[1], "local value")
        self.assertEqual(ran.stderr, "")
        self.assertEqual(self.h.ssh_calls(), [])
        self.assertEqual(os.listdir(snap_tmp), [])
        self.assertFalse(os.path.exists(self.h.remote_git_dir()))
        self.assertFalse(os.path.exists(self.h.state_file()))
        # local mode runs without a snapshot or config; a missing local tool is a clear error
        missing = self.h.run("exec", "--local", "--", "remotree-no-such-local-tool-xyz")
        self.assert_fail(missing)
        self.assertIn("[local tools]", missing.stderr)
        self.assertIn("not found on PATH", missing.stderr)
        self.assertIn("next:", missing.stderr)
        started = time.monotonic()
        timed = self.h.run("exec", "--local", "--timeout", "0.4", "--", "bash", "-c", "echo started; sleep 3")
        self.assert_fail(timed)
        self.assertLess(time.monotonic() - started, 2.5)
        self.assertIn("started", timed.stdout)
        self.assertIn("timed out after 0.4s", timed.stderr)
        self.assertIn("local process group was killed", timed.stderr)
        self.assertIn("next:", timed.stderr)
        self.assertEqual(self.h.ssh_calls(), [])


class TestExecSnapshot(ExecTest):
    SECRET_PATHS = [
        ".envrc", ".netrc", ".npmrc", "certs/server.pem", "keys/other.key", "k/id_rsa_backup",
        "x.p12", "y.pfx", ".ssh/id_rsa", ".aws/credentials", ".env.local",
    ]

    def _prepare_repo(self):
        m = self.h.main
        for name, content in (("delete-me.txt", "bye\n"), ("deploy.key", "tracked secret original\n"),
                              ("staged-mod.txt", "base\n")):
            with open(os.path.join(m, name), "w", encoding="utf-8") as handle:
                handle.write(content)
        self.h.git("add", "-f", "delete-me.txt", "deploy.key", "staged-mod.txt")
        self.h.git("commit", "-q", "-m", "add files")
        with open(os.path.join(m, "README.md"), "w", encoding="utf-8") as handle:
            handle.write("unstaged change\n")
        with open(os.path.join(m, "staged-mod.txt"), "w", encoding="utf-8") as handle:
            handle.write("staged change\n")
        self.h.git("add", "staged-mod.txt")
        with open(os.path.join(m, "staged-new.txt"), "w", encoding="utf-8") as handle:
            handle.write("new staged\n")
        self.h.git("add", "staged-new.txt")
        os.remove(os.path.join(m, "delete-me.txt"))
        with open(os.path.join(m, "untracked.txt"), "w", encoding="utf-8") as handle:
            handle.write("untracked\n")
        with open(os.path.join(m, "deploy.key"), "w", encoding="utf-8") as handle:
            handle.write("tracked secret modified\n")
        with open(os.path.join(m, ".gitignore"), "w", encoding="utf-8") as handle:
            handle.write(".env\nignored.log\ncache/\n")
        with open(os.path.join(m, "ignored.log"), "w", encoding="utf-8") as handle:
            handle.write("ignore me\n")
        os.makedirs(os.path.join(m, "cache"), exist_ok=True)
        with open(os.path.join(m, "cache", "x"), "w", encoding="utf-8") as handle:
            handle.write("cache\n")
        for path in self.SECRET_PATHS:
            full = os.path.join(m, path)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w", encoding="utf-8") as handle:
                handle.write("SECRET\n")

    def test_snapshot_contents_invariance_temp_and_secrets(self):
        h = self.h
        self._prepare_repo()
        status_before = h.git("status", "--porcelain").stdout
        diff_before = h.git("diff").stdout
        cached_before = h.git("diff", "--cached").stdout
        index_before = h.git("ls-files", "--stage").stdout
        head_before = h.git("rev-parse", "HEAD").stdout.strip()
        branch_before = h.git("symbolic-ref", "--short", "HEAD").stdout.strip()
        snap_tmp = os.path.join(h.tmp, "snapshot-tmp")
        os.makedirs(snap_tmp, exist_ok=True)
        result = h.run("exec", "--", "bash", "-c", "echo remote-ok", env={"TMPDIR": snap_tmp})
        self.assert_ok(result)
        self.assertEqual(result.stdout, "remote-ok\n", "single-target output must be clean")
        sha, runner_key = snapshot_of(result)
        self.assertEqual(runner_key, "main")
        self.assertIn("machine: dev-1 (source: default)", result.stderr)
        self.assertIn("excluded 11 untracked secret-like path(s)", result.stderr)
        self.assertEqual(os.listdir(snap_tmp), [], "temporary index directory must be removed")
        # root commit with a branch/time-only message and no local paths
        self.assertEqual(h.git("cat-file", "-t", sha).stdout.strip(), "commit")
        self.assertEqual(h.git("log", "-1", "--format=%P", sha).stdout.strip(), "")
        subject = h.git("log", "-1", "--format=%s", sha).stdout.strip()
        self.assertRegex(subject, r"^remotree snapshot: branch main at \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        body = h.git("log", "-1", "--format=%B", sha).stdout
        self.assertNotIn(h.tmp, body)
        self.assertNotIn(h.main, body)
        # snapshot tree contents
        paths = set(h.git("ls-tree", "-r", "--name-only", sha).stdout.split())
        for included in ("README.md", "untracked.txt", "staged-new.txt", "staged-mod.txt", "deploy.key", ".gitignore"):
            self.assertIn(included, paths)
        for excluded in ["delete-me.txt", "ignored.log", "cache/x", ".env"] + self.SECRET_PATHS:
            self.assertNotIn(excluded, paths)
        self.assertEqual(h.git("show", "%s:README.md" % sha).stdout, "unstaged change\n")
        self.assertEqual(h.git("show", "%s:staged-mod.txt" % sha).stdout, "staged change\n")
        self.assertEqual(h.git("show", "%s:deploy.key" % sha).stdout, "tracked secret modified\n")
        self.assertIn("cache/", h.git("show", "%s:.gitignore" % sha).stdout)
        # local index, staged state, working tree, branch and HEAD are untouched
        self.assertEqual(h.git("status", "--porcelain").stdout, status_before)
        self.assertEqual(h.git("diff").stdout, diff_before)
        self.assertEqual(h.git("diff", "--cached").stdout, cached_before)
        self.assertEqual(h.git("ls-files", "--stage").stdout, index_before)
        self.assertEqual(h.git("rev-parse", "HEAD").stdout.strip(), head_before)
        self.assertEqual(h.git("symbolic-ref", "--short", "HEAD").stdout.strip(), branch_before)
        self.assertEqual(h.git("for-each-ref", "refs/remotree").stdout.strip(), "", "snapshot must not create local refs")
        self.assertFalse(os.path.exists(self.h.state_file()))
        self.assertFalse(os.path.exists(os.path.join(h.remote_home, ".remotree", "worktrees")), "exec must not create worktrees")
        # untracked secret-like paths stay out; a staged-new secret is not in HEAD, so still excluded
        with open(os.path.join(h.main, "staged-secret.pem"), "w", encoding="utf-8") as handle:
            handle.write("SECRET\n")
        with open(os.path.join(h.main, "extra.txt"), "w", encoding="utf-8") as handle:
            handle.write("extra non-secret file\n")
        h.git("add", "-f", "staged-secret.pem")
        status_before2 = h.git("status", "--porcelain").stdout
        second = h.run("exec", "--", "bash", "-c", "echo ok2", env={"TMPDIR": snap_tmp})
        self.assert_ok(second)
        sha2, _ = snapshot_of(second)
        self.assertNotEqual(sha, sha2)
        self.assertIn("excluded 12 untracked secret-like path(s)", second.stderr)
        paths2 = set(h.git("ls-tree", "-r", "--name-only", sha2).stdout.split())
        self.assertNotIn("staged-secret.pem", paths2)
        self.assertIn("deploy.key", paths2)
        self.assertEqual(h.git("status", "--porcelain").stdout, status_before2)
        self.assertEqual(os.listdir(snap_tmp), [])

    def test_snapshot_failure_cleanup_and_identity(self):
        h = self.h
        snap_tmp = os.path.join(h.tmp, "failure-tmp")
        os.makedirs(snap_tmp, exist_ok=True)
        h.git("config", "--unset", "user.name")
        h.git("config", "--unset", "user.email")
        missing = h.run("exec", "--", "echo", "hi", env={"TMPDIR": snap_tmp})
        self.assert_fail(missing)
        self.assertIn("[local git identity]", missing.stderr)
        self.assertIn("next:", missing.stderr)
        self.assertNotIn("snapshot:", missing.stderr)
        self.assertEqual(os.listdir(snap_tmp), [])
        self.assertFalse(os.path.exists(h.remote_git_dir()), "identity failure happens before any remote work")
        h.git("config", "user.name", "Owner")
        h.git("config", "user.email", "owner@example.invalid")
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("running as root: chmod 000 cannot force an unreadable tracked file")
        with open(os.path.join(h.main, "locked.txt"), "w", encoding="utf-8") as handle:
            handle.write("base\n")
        h.git("add", "locked.txt")
        h.git("commit", "-q", "-m", "add locked file")
        locked_path = os.path.join(h.main, "locked.txt")
        with open(locked_path, "w", encoding="utf-8") as handle:
            handle.write("modified\n")
        os.chmod(locked_path, 0)
        try:
            failed = h.run("exec", "--", "echo", "hi", env={"TMPDIR": snap_tmp})
        finally:
            os.chmod(locked_path, 0o644)
        self.assert_fail(failed)
        self.assertIn("[snapshot]", failed.stderr)
        self.assertIn("next:", failed.stderr)
        self.assertIn("not changed", failed.stderr)
        self.assertEqual(os.listdir(snap_tmp), [], "temporary index directory must be removed on failure")
        self.assertFalse(os.path.exists(h.remote_git_dir()))
        self.assertFalse(os.path.exists(h.runner_dir("main")))

    def test_unborn_detached_and_linked_worktree(self):
        h = self.h
        unborn = os.path.join(h.tmp, "unborn")
        os.makedirs(unborn, exist_ok=True)
        support._run_git(["init", "-q", "-b", "main"], cwd=unborn, env={"HOME": h.local_home})
        support._run_git(["config", "user.name", "Owner"], cwd=unborn, env={"HOME": h.local_home})
        support._run_git(["config", "user.email", "owner@example.invalid"], cwd=unborn, env={"HOME": h.local_home})
        with open(os.path.join(unborn, ".gitignore"), "w", encoding="utf-8") as handle:
            handle.write(".env\n")
        with open(os.path.join(unborn, ".env"), "w", encoding="utf-8") as handle:
            handle.write("REMOTREE_MACHINES=dev-1=owner@dev-1.example.invalid\nREMOTREE_DEFAULT=dev-1\nREMOTREE_REPO_NAME=unborn\n")
        with open(os.path.join(unborn, "hello.txt"), "w", encoding="utf-8") as handle:
            handle.write("unborn hello\n")
        first = h.run("exec", "--", "bash", "-c", "cat hello.txt; git rev-list --count HEAD; test -f .env && echo env-leaked || echo env-absent", cwd=unborn)
        self.assert_ok(first)
        self.assertEqual(first.stdout.splitlines(), ["unborn hello", "1", "env-absent"])
        sha, runner_key = snapshot_of(first)
        self.assertEqual(runner_key, "main")
        self.assertTrue(os.path.isdir(os.path.join(h.remote_home, ".remotree", "runners", "unborn", "main")))
        self.assertEqual(h.ref_sha("refs/remotree/snapshots/" + sha, cwd=os.path.join(h.remote_home, ".remotree", "unborn.git"), remote=True), sha)
        self.assertNotEqual(support._run_git(["rev-parse", "--verify", "--quiet", "HEAD"], cwd=unborn, check=False).returncode, 0)
        self.assertEqual(support._run_git(["symbolic-ref", "--short", "HEAD"], cwd=unborn).stdout.strip(), "main")
        self.assertEqual(support._run_git(["ls-files"], cwd=unborn).stdout.strip(), "", "local index stays unborn/empty")
        # detached HEAD: runner key detached-<short>, no branch touched
        head = h.git("rev-parse", "HEAD").stdout.strip()
        h.git("checkout", "-q", "--detach")
        detached = h.run("exec", "--", "bash", "-c", "echo detached-ok; git rev-parse --short HEAD")
        self.assert_ok(detached)
        dsha, dkey = snapshot_of(detached)
        self.assertEqual(dkey, "detached-" + head[:7])
        self.assertIn("detached-ok", detached.stdout)
        self.assertTrue(os.path.isdir(h.runner_dir(dkey)))
        self.assertRegex(h.git("log", "-1", "--format=%s", dsha).stdout.strip(), r"^remotree snapshot: detached HEAD at \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        self.assertNotEqual(support._run_git(["symbolic-ref", "--quiet", "HEAD"], cwd=h.main, check=False).returncode, 0)
        h.git("checkout", "-q", "main")
        # linked worktree: snapshot the linked worktree, runner keyed by its nested branch
        linked = self.linked_worktree("linked-side", "feat/nested")
        with open(os.path.join(linked, "side.txt"), "w", encoding="utf-8") as handle:
            handle.write("from linked\n")
        side = h.run("exec", "--", "bash", "-c", "cat side.txt; git rev-parse --abbrev-ref HEAD", cwd=linked)
        self.assert_ok(side)
        ssha, skey = snapshot_of(side)
        self.assertEqual(skey, "feat/nested")
        self.assertEqual(side.stdout.splitlines(), ["from linked", "HEAD"])
        self.assertTrue(os.path.isdir(h.runner_dir("feat/nested")))
        self.assertIn("side.txt", h.git("ls-tree", "-r", "--name-only", ssha).stdout.split())
        self.assertIn("?? side.txt", h.git("status", "--porcelain", cwd=linked).stdout)
        self.assertEqual(h.git("status", "--porcelain").stdout, "", "main worktree is untouched by a linked snapshot")


class TestExecSingle(ExecTest):
    def test_single_machine_exec_runner_and_warm_update(self):
        h = self.h
        self._setup_repo()
        with open(os.path.join(h.main, "README.md"), "w", encoding="utf-8") as handle:
            handle.write("hello local\n")
        with open(os.path.join(h.main, "untracked.txt"), "w", encoding="utf-8") as handle:
            handle.write("untracked local\n")
        with open(os.path.join(h.main, ".envrc"), "w", encoding="utf-8") as handle:
            handle.write("SECRET=1\n")
        status_before = h.git("status", "--porcelain").stdout
        head_before = h.git("rev-parse", "HEAD").stdout.strip()
        branch_before = h.git("symbolic-ref", "--short", "HEAD").stdout.strip()
        first = h.run("exec", "--", "bash", "-c", "pwd; cat README.md; cat untracked.txt; mkdir -p cache; echo warm > cache/data; echo junk > junk.txt; rm tracked.txt; echo run1")
        self.assert_ok(first)
        sha1, runner_key = snapshot_of(first)
        self.assertEqual(runner_key, "main")
        lines = first.stdout.splitlines()
        self.assertEqual(os.path.realpath(lines[0]), os.path.realpath(h.main), "runner path in output is rewritten to the local worktree")
        self.assertNotEqual(os.path.realpath(lines[0]), os.path.realpath(h.runner_dir("main")))
        self.assertEqual(lines[1:], ["hello local", "untracked local", "run1"])
        self.assertIn("machine: dev-1 (source: default)", first.stderr)
        self.assertIn("excluded 1 untracked secret-like path(s)", first.stderr)
        # managed hub, unique snapshot ref, no base/worktree refs
        hub = h.remote_git_dir()
        runner = h.runner_dir("main")
        self.assertEqual(h.remote_git(hub, "config", "--get", "remotree.managed").stdout.strip(), "true")
        self.assertEqual(h.remote_git(hub, "config", "--get", "user.name").stdout.strip(), "Owner")
        self.assertEqual(h.ref_sha("refs/remotree/snapshots/" + sha1, cwd=hub, remote=True), sha1)
        self.assertEqual(h.remote_git(hub, "for-each-ref", "refs/heads", "refs/remotes").stdout.strip(), "")
        self.assertFalse(os.path.exists(os.path.join(h.remote_home, ".remotree", "worktrees")))
        # runner: marker + origin + snapshot checkout, clean, secret absent, ignored cache present
        self.assertEqual(h.remote_git(runner, "config", "--get", "remote.origin.url").stdout.strip(), hub)
        self.assertEqual(h.remote_git(runner, "rev-parse", "HEAD").stdout.strip(), sha1)
        marker = h.remote_git(runner, "rev-parse", "--git-path", "info/exclude").stdout.strip()
        self.assertIn(".remotree-runner", read_text(os.path.join(runner, marker)))
        self.assertEqual(read_text(os.path.join(runner, ".remotree-runner")), "remotree-runner\nrepo=%s\n" % h.repo_name)
        self.assertTrue(os.path.exists(os.path.join(runner, "cache", "data")))
        self.assertFalse(os.path.exists(os.path.join(runner, ".envrc")))
        self.assertFalse(os.path.exists(os.path.join(runner, ".env")))
        self.assertFalse(os.path.exists(h.lock_dir("main")))
        # local state untouched
        self.assertEqual(h.git("status", "--porcelain").stdout, status_before)
        self.assertEqual(h.git("rev-parse", "HEAD").stdout.strip(), head_before)
        self.assertEqual(h.git("symbolic-ref", "--short", "HEAD").stdout.strip(), branch_before)
        self.assertEqual(h.git("for-each-ref", "refs/remotree").stdout.strip(), "")
        self.assertFalse(os.path.exists(self.h.state_file()))
        # second run: tracked/untracked non-ignored state resets to the new snapshot; ignored cache persists
        with open(os.path.join(h.main, "README.md"), "w", encoding="utf-8") as handle:
            handle.write("second local\n")
        with open(os.path.join(h.main, "new.txt"), "w", encoding="utf-8") as handle:
            handle.write("new content\n")
        os.remove(os.path.join(h.main, "untracked.txt"))
        status_before2 = h.git("status", "--porcelain").stdout
        second = h.run("exec", "--", "bash", "-c", "cat README.md; cat new.txt; echo cache=$(cat cache/data); echo junk=$(cat junk.txt 2>/dev/null || echo gone); echo tracked=$(test -f tracked.txt && echo yes || echo no); echo untracked=$(cat untracked.txt 2>/dev/null || echo gone); git status --porcelain")
        self.assert_ok(second)
        sha2, _ = snapshot_of(second)
        self.assertNotEqual(sha1, sha2)
        out = second.stdout.splitlines()
        self.assertEqual(out[:2], ["second local", "new content"])
        self.assertIn("cache=warm", out)
        self.assertIn("junk=gone", out, "untracked non-ignored files are removed by clean -fd")
        self.assertIn("tracked=yes", out, "deleted tracked files are restored by reset --hard")
        self.assertIn("untracked=gone", out)
        self.assertEqual(h.remote_git(runner, "rev-parse", "HEAD").stdout.strip(), sha2)
        self.assertEqual(h.remote_git(runner, "status", "--porcelain").stdout.strip(), "", "runner is reset/cleaned to the snapshot before the command")
        self.assertEqual(h.ref_sha("refs/remotree/snapshots/" + sha1, cwd=hub, remote=True), sha1)
        self.assertEqual(h.ref_sha("refs/remotree/snapshots/" + sha2, cwd=hub, remote=True), sha2)
        self.assertTrue(os.path.exists(os.path.join(runner, ".remotree-runner")))
        self.assertTrue(os.path.exists(os.path.join(runner, "cache", "data")))
        self.assertEqual(h.remote_git(runner, "config", "--get", "remote.origin.url").stdout.strip(), hub)
        self.assertEqual(h.git("status", "--porcelain").stdout, status_before2)
        self.assertEqual(h.git("for-each-ref", "refs/remotree").stdout.strip(), "")
        self.assertEqual(sha2, h.remote_git(runner, "rev-parse", "HEAD").stdout.strip())
        # snapshot objects remain local; only the remote refs carry them
        self.assertEqual(h.git("cat-file", "-t", sha1).stdout.strip(), "commit")
        self.assertEqual(h.git("cat-file", "-t", sha2).stdout.strip(), "commit")

    def test_single_target_exit_code_and_argv(self):
        h = self.h
        self._setup_repo()
        failed = h.run("exec", "--", "bash", "-c", "echo out; echo err >&2; exit 42")
        self.assertEqual(failed.returncode, 42, "single-target remote exec must propagate the exact command exit code")
        self.assertEqual(failed.stdout, "out\n")
        self.assertIn("err", failed.stderr)
        self.assertIn("remotree: error: [exec] command on machine 'dev-1' exited with code 42", failed.stderr)
        self.assertIn("next:", failed.stderr)
        snapshot_of(failed)
        status_after = h.git("status", "--porcelain").stdout
        quoted = h.run("exec", "--", "bash", "-c", 'printf "<%s>\\n" "$@"', "_", "a b", "c'd", "$HOME", "; echo PWNED", "")
        self.assert_ok(quoted)
        self.assertEqual(quoted.stdout.splitlines(), ["<a b>", "<c'd>", "<$HOME>", "<; echo PWNED>", "<>"])
        self.assertNotIn("PWNED\n", quoted.stdout.replace("<; echo PWNED>", ""))
        explicit = h.run("exec", "-m", "dev-1", "--", "bash", "-c", "echo explicit")
        self.assert_ok(explicit)
        self.assertEqual(explicit.stdout, "explicit\n")
        self.assertIn("machine: dev-1 (source: explicit)", explicit.stderr)
        self.assertEqual(h.git("status", "--porcelain").stdout, status_after, "exec never changes the local worktree")
        quick = h.run("exec", "--timeout", "5", "--", "bash", "-c", "echo quick")
        self.assert_ok(quick)
        self.assertEqual(quick.stdout, "quick\n")

    def test_local_edits_after_snapshot_not_seen(self):
        h = self.h
        self._setup_repo()
        readme = os.path.join(h.main, "README.md")
        with open(readme, "w", encoding="utf-8") as handle:
            handle.write("snapshot-value\n")
        proc = subprocess.Popen([sys.executable, "-S", "-B", REMOTREE_PY, "exec", "--", "bash", "-c", "echo started; sleep 0.8; cat README.md"],
                                cwd=h.main, env=h.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
        ready, _, _ = select.select([proc.stdout], [], [], 10)
        self.assertTrue(ready, "exec did not start in time")
        first_line = proc.stdout.readline()
        self.assertIn("started", first_line)
        with open(readme, "w", encoding="utf-8") as handle:
            handle.write("local-after-snapshot\n")
        rest, err = proc.communicate(timeout=15)
        self.assertEqual(proc.returncode, 0, "stdout=%r stderr=%r" % (rest, err))
        self.assertEqual(rest.strip(), "snapshot-value")
        self.assertIn("snapshot:", err)
        self.assertEqual(read_text(readme), "local-after-snapshot\n")
        self.assertEqual(read_text(os.path.join(h.runner_dir("main"), "README.md")), "snapshot-value\n")

    def test_runner_refusals_lock_unmanaged_foreign_and_origin(self):
        h = self.h
        self._setup_repo()
        # unmanaged bare hub is refused, never adopted
        unmanaged_hub = os.path.join(h.remote_home, ".remotree", "unmanaged.git")
        os.makedirs(os.path.dirname(unmanaged_hub), exist_ok=True)
        h.remote_git(h.remote_home, "init", "--bare", "-q", unmanaged_hub)
        unmanaged = h.run("exec", "--", "bash", "-c", "echo RAN", env={"REMOTREE_REPO_NAME": "unmanaged"})
        self.assert_fail(unmanaged)
        self.assertIn("[repo]", unmanaged.stderr)
        self.assertIn("did not create", unmanaged.stderr)
        self.assertIn("remotree.managed", unmanaged.stderr)
        self.assertEqual(unmanaged.stdout, "")
        self.assertEqual(h.remote_git(unmanaged_hub, "for-each-ref").stdout.strip(), "")
        self.assertFalse(os.path.exists(os.path.join(h.remote_home, ".remotree", "runners", "unmanaged")))
        # non-bare hub path is refused and left intact
        nonbare = os.path.join(h.remote_home, ".remotree", "nonbare.git")
        os.makedirs(nonbare, exist_ok=True)
        with open(os.path.join(nonbare, "keep.txt"), "w", encoding="utf-8") as handle:
            handle.write("keep\n")
        nonbare_result = h.run("exec", "--", "bash", "-c", "echo RAN", env={"REMOTREE_REPO_NAME": "nonbare"})
        self.assert_fail(nonbare_result)
        self.assertIn("[repo]", nonbare_result.stderr)
        self.assertIn("not a bare git repo", nonbare_result.stderr)
        self.assertEqual(unmanaged.stdout, "")
        self.assertEqual(read_text(os.path.join(nonbare, "keep.txt")), "keep\n")
        # symlinked hub path is refused and the target is untouched
        outside = os.path.join(h.tmp, "outside-hub")
        os.makedirs(outside, exist_ok=True)
        with open(os.path.join(outside, "keep.txt"), "w", encoding="utf-8") as handle:
            handle.write("outside\n")
        os.symlink(outside, os.path.join(h.remote_home, ".remotree", "linked.git"))
        linked_result = h.run("exec", "--", "bash", "-c", "echo RAN", env={"REMOTREE_REPO_NAME": "linked"})
        self.assert_fail(linked_result)
        self.assertIn("symlink", linked_result.stderr)
        self.assertEqual(linked_result.stdout, "")
        self.assertEqual(read_text(os.path.join(outside, "keep.txt")), "outside\n")
        # runner lock busy: clear refusal, no takeover, command not run, release on success
        self.assert_ok(h.run("exec", "--", "bash", "-c", "echo first"))
        runner = h.runner_dir("main")
        lock = h.lock_dir("main")
        os.makedirs(lock, exist_ok=True)
        try:
            busy = h.run("exec", "--", "bash", "-c", "echo RAN-LOCK")
            self.assert_fail(busy)
            self.assertNotIn("RAN-LOCK", busy.stdout)
            self.assertIn("[runner]", busy.stderr)
            self.assertIn("busy", busy.stderr)
            self.assertIn("try another machine or wait", busy.stderr)
            self.assertIn("next:", busy.stderr)
            self.assertTrue(os.path.isdir(lock), "a busy lock must not be taken over")
            self.assertTrue(os.path.isdir(runner))
        finally:
            shutil.rmtree(lock, ignore_errors=True)
        after = h.run("exec", "--", "bash", "-c", "echo after-unlock")
        self.assert_ok(after)
        self.assertEqual(after.stdout, "after-unlock\n")
        self.assertFalse(os.path.exists(lock), "lock is released on exit")
        # foreign runner directory (no marker) is refused and left intact
        foreign_parent = os.path.join(h.remote_home, ".remotree", "runners", "foreignkey", "main")
        os.makedirs(foreign_parent, exist_ok=True)
        with open(os.path.join(foreign_parent, "keep.txt"), "w", encoding="utf-8") as handle:
            handle.write("not a runner\n")
        foreign = h.run("exec", "--", "bash", "-c", "echo RAN-FOREIGN", env={"REMOTREE_REPO_NAME": "foreignkey"})
        self.assert_fail(foreign)
        self.assertIn("[runner]", foreign.stderr)
        self.assertIn("not a remotree runner", foreign.stderr)
        self.assertNotIn("RAN-FOREIGN", foreign.stdout)
        self.assertEqual(read_text(os.path.join(foreign_parent, "keep.txt")), "not a runner\n")
        # a runner whose origin was moved away from the hub is refused
        origin_runner = os.path.join(h.remote_home, ".remotree", "runners", "originkey", "main")
        self.assert_ok(h.run("exec", "--", "bash", "-c", "echo origin-first", env={"REMOTREE_REPO_NAME": "originkey"}))
        h.remote_git(origin_runner, "remote", "set-url", "origin", "https://example.invalid/other.git")
        moved_origin = h.run("exec", "--", "bash", "-c", "echo RAN-ORIGIN", env={"REMOTREE_REPO_NAME": "originkey"})
        self.assert_fail(moved_origin)
        self.assertIn("[runner]", moved_origin.stderr)
        self.assertIn("does not point at the managed hub", moved_origin.stderr)
        self.assertNotIn("RAN-ORIGIN", moved_origin.stdout)
        self.assertEqual(h.remote_git(origin_runner, "config", "--get", "remote.origin.url").stdout.strip(), "https://example.invalid/other.git")
        # a symlinked runner path is refused without touching the target
        symlink_runner = os.path.join(h.remote_home, ".remotree", "runners", "symlinkkey", "main")
        self.assert_ok(h.run("exec", "--", "bash", "-c", "echo symlink-first", env={"REMOTREE_REPO_NAME": "symlinkkey"}))
        moved_runner = os.path.join(h.tmp, "moved-runner")
        shutil.move(symlink_runner, moved_runner)
        with open(os.path.join(moved_runner, "keep.txt"), "w", encoding="utf-8") as handle:
            handle.write("moved\n")
        os.symlink(moved_runner, symlink_runner)
        symlinked = h.run("exec", "--", "bash", "-c", "echo RAN-SYMLINK", env={"REMOTREE_REPO_NAME": "symlinkkey"})
        self.assert_fail(symlinked)
        self.assertIn("symlink", symlinked.stderr)
        self.assertNotIn("RAN-SYMLINK", symlinked.stdout)
        self.assertEqual(read_text(os.path.join(moved_runner, "keep.txt")), "moved\n")
        self.assertTrue(os.path.islink(symlink_runner))

    def test_selection_active_removed_and_explicit_targets(self):
        h = self.h
        self._setup_repo()
        self.configure_two_machines()
        default = h.run("exec", "--", "bash", "-c", "echo default")
        self.assert_ok(default)
        self.assertIn("machine: dev-1 (source: default)", default.stderr)
        self.assertTrue(os.path.isdir(h.runner_dir("main", "dev-1")))
        self.assertFalse(os.path.exists(os.path.join(h.remote_home_for("dev-2"), ".remotree", "runners")))
        # open an active workspace: exec selects the active machine and leaves everything active-bound alone
        self.open_ws("feat-x")
        state_before = read_text(self.h.state_file())
        wt = h.remote_wt("feat-x")
        wt_head = h.remote_git(wt, "rev-parse", "HEAD").stdout.strip()
        base_head = h.ref_sha("refs/heads/main", cwd=h.remote_git_dir(), remote=True)
        origin_base = h.ref_sha("refs/remotes/origin/main", cwd=h.remote_git_dir(), remote=True)
        h.write_env("%s\nREMOTREE_DEFAULT=dev-2\n" % MACHINES_TWO)
        active = h.run("exec", "--", "bash", "-c", "echo active-run")
        self.assert_ok(active)
        self.assertIn("machine: dev-1 (source: active)", active.stderr)
        self.assertEqual(active.stdout, "active-run\n")
        self.assertEqual(read_text(self.h.state_file()), state_before)
        self.assertEqual(h.remote_git(wt, "rev-parse", "HEAD").stdout.strip(), wt_head)
        self.assertEqual(h.ref_sha("refs/heads/main", cwd=h.remote_git_dir(), remote=True), base_head)
        self.assertEqual(h.ref_sha("refs/remotes/origin/main", cwd=h.remote_git_dir(), remote=True), origin_base)
        worktree_branches = [line.split(" ", 1)[1].strip() for line in h.remote_git(h.remote_git_dir(), "worktree", "list", "--porcelain").stdout.splitlines() if line.startswith("branch ")]
        self.assertEqual(worktree_branches, ["refs/heads/feat-x"])
        self.assertFalse(os.path.exists(os.path.join(h.remote_home, ".remotree", "runners", "demo", "feat-x")), "exec must not touch worktree runners")
        # M5: active machine removed from .env refuses without -m and makes no remote contact
        h.write_env("REMOTREE_MACHINES=dev-2=owner@dev-2.example.invalid\nREMOTREE_DEFAULT=dev-2\n")
        h.clear_ssh_log()
        removed = h.run("exec", "--", "bash", "-c", "echo should-not-run")
        self.assert_fail(removed)
        self.assertIn("[machine]", removed.stderr)
        self.assertIn("no longer in REMOTREE_MACHINES", removed.stderr)
        self.assertIn("-m", removed.stderr)
        self.assertIn("left unchanged", removed.stderr)
        self.assertNotIn("should-not-run", removed.stdout)
        self.assertEqual(h.ssh_calls(), [])
        self.assertEqual(read_text(self.h.state_file()), state_before)
        # --fallback-local does not mask a removed active machine (a state/config error, not unreachability)
        no_fallback = h.run("exec", "--fallback-local", "--", "bash", "-c", "echo LOCAL-NO")
        self.assert_fail(no_fallback)
        self.assertIn("[machine]", no_fallback.stderr)
        self.assertIn("no longer in REMOTREE_MACHINES", no_fallback.stderr)
        self.assertNotIn("LOCAL-NO", no_fallback.stdout)
        self.assertNotIn("fallback-local", no_fallback.stderr)
        # explicit -m runs on dev-2 while the active state stays on dev-1
        explicit = h.run("exec", "-m", "dev-2", "--", "bash", "-c", "echo two")
        self.assert_ok(explicit)
        self.assertEqual(explicit.stdout, "two\n")
        self.assertIn("machine: dev-2 (source: explicit)", explicit.stderr)
        self.assertEqual(read_text(self.h.state_file()), state_before)
        self.assertTrue(os.path.isdir(h.runner_dir("main", "dev-2")))
        self.assertEqual(h.ref_sha("refs/heads/main", cwd=h.remote_git_dir("dev-2"), remote=True), None)
        # default unreachable does not silently fall back; auto picks the first reachable
        self.assert_ok(h.run("close"))
        self.configure_two_machines(default="dev-1")
        down = h.run("exec", "--", "bash", "-c", "echo down", env={"FAKE_UNREACHABLE": "dev-1"})
        self.assert_fail(down)
        self.assertIn("default machine 'dev-1' is not reachable", down.stderr)
        self.assertIn("not falling back", down.stderr)
        self.assertNotIn("down", down.stdout)
        h.write_env("%s\n" % MACHINES_TWO)
        auto = h.run("exec", "--", "bash", "-c", "echo auto", env={"FAKE_UNREACHABLE": "dev-1"})
        self.assert_ok(auto)
        self.assertIn("machine: dev-2 (source: auto)", auto.stderr)
        self.assertEqual(auto.stdout, "auto\n")

    def test_output_path_rewrite_and_bytes(self):
        h = self.h
        self._setup_repo()
        local_path = os.path.realpath(h.main)
        runner_real = os.path.realpath(h.runner_dir("main"))
        result = h.run("exec", "--", "bash", "-c",
                       'echo "$PWD"; echo "$PWD/src/main.rs:7: error"; echo "stderr $PWD" >&2; printf "partial $PWD"')
        self.assert_ok(result)
        self.assertEqual(result.stdout, local_path + "\n" + local_path + "/src/main.rs:7: error\n" + "partial " + local_path)
        self.assertIn("stderr " + local_path, result.stderr)
        self.assertNotIn(runner_real, result.stdout + result.stderr, "the canonical remote runner path is rewritten in stdout and stderr")
        self.assertIn("snapshot:", result.stderr, "remotree's own lines are untouched")
        # a final line without a newline is preserved byte-for-byte (no added newline)
        partial = h.run("exec", "--", "bash", "-c", 'printf "%s" "$PWD"')
        self.assert_ok(partial)
        self.assertEqual(partial.stdout, local_path)
        self.assertFalse(partial.stdout.endswith("\n"))
        # stderr-only output is rewritten as well
        err_only = h.run("exec", "--", "bash", "-c", 'echo "$PWD/err.txt:3: warning" >&2')
        self.assert_ok(err_only)
        self.assertEqual(err_only.stdout, "")
        self.assertIn(local_path + "/err.txt:3: warning", err_only.stderr)
        self.assertNotIn(runner_real, err_only.stderr)
        # CRLF and arbitrary bytes/newlines are preserved exactly (read as bytes: text mode would normalize CRLF)
        raw = subprocess.run([sys.executable, "-S", "-B", REMOTREE_PY, "exec", "--", "bash", "-c", 'printf "a\\r\\nb\\n"'],
                             cwd=h.main, env=h.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=40)
        self.assertEqual(raw.returncode, 0, raw.stderr.decode("utf-8", "replace"))
        self.assertEqual(raw.stdout, b"a\r\nb\n")

    def test_env_passing_and_validation(self):
        h = self.h
        self._setup_repo()
        h.clear_ssh_log()
        script = ('printf "foo=%s\\n" "${FOO:-unset}"; printf "weird=<%s>\\n" "$WEIRD"; '
                  '[ -n "${EMPTY+x}" ] && [ -z "$EMPTY" ] && echo empty-set; '
                  'printf "multi=<%s>\\n" "$MULTI"; echo "forward=${FORWARD_ME:-unset}"')
        result = h.run("exec", "--env", "FOO=bar", "--env", "WEIRD=a b$c=d", "--env", "EMPTY=", "--env", "MULTI=line1\nline2",
                       "--", "bash", "-c", script, env={"FORWARD_ME": "local-only"})
        self.assert_ok(result)
        self.assertIn("foo=bar", result.stdout)
        self.assertIn("weird=<a b$c=d>", result.stdout)
        self.assertIn("empty-set", result.stdout)
        self.assertIn("multi=<line1\nline2>", result.stdout)
        self.assertIn("forward=unset", result.stdout, "local environment variables are not forwarded by default")
        self.assertNotIn("local-only", result.stderr)
        # values are not echoed by remotree and do not enter the snapshot or runner files
        secret = h.run("exec", "--env", "TOKEN=topsecret-value", "--", "bash", "-c", 'test "$TOKEN" = topsecret-value && echo token-ok')
        self.assert_ok(secret)
        self.assertEqual(secret.stdout, "token-ok\n")
        self.assertNotIn("topsecret-value", secret.stderr)
        self.assertNotIn("TOKEN", secret.stderr)
        # duplicate keys: last one wins; an env key that matches an internal shell variable cannot hijack the command
        dup = h.run("exec", "--env", "DUP=one", "--env", "DUP=two", "--env", "argv=clobber", "--", "bash", "-c", 'echo "dup=$DUP argv=${argv:-unset}"')
        self.assert_ok(dup)
        self.assertEqual(dup.stdout, "dup=two argv=clobber\n")
        # invalid --env is a usage error, never echoes the value, and never contacts a machine
        h.clear_ssh_log()
        bad = h.run("exec", "--env", "BAD-NAME=super-secret-value", "--", "echo", "hi")
        self.assertEqual(bad.returncode, 2)
        self.assertIn("invalid variable name", bad.stderr)
        self.assertIn("next:", bad.stderr)
        self.assertNotIn("super-secret-value", bad.stdout + bad.stderr)
        noeq = h.run("exec", "--env", "NOEQUALS", "--", "echo", "hi")
        self.assertEqual(noeq.returncode, 2)
        self.assertIn("expects KEY=VALUE", noeq.stderr)
        self.assertNotIn("NOEQUALS", noeq.stdout + noeq.stderr)
        self.assertEqual(h.ssh_calls(), [])
        # --env also applies to --local (explicit overrides only; other local env is inherited as usual)
        local = h.run("exec", "--local", "--env", "LOCAL_VAR=from-flag", "--", "bash", "-c", 'echo "$LOCAL_VAR"; echo "forward=${FORWARD_ME:-unset}"',
                      env={"FORWARD_ME": "local-inherited"})
        self.assert_ok(local)
        self.assertEqual(local.stdout.splitlines(), ["from-flag", "forward=local-inherited"])

    def test_fallback_local(self):
        h = self.h
        self._setup_repo()
        self.configure_two_machines()
        # explicit unreachable single target -> local fallback with the local exit code and no remote state
        fb = h.run("exec", "--fallback-local", "-m", "dev-2", "--env", "FB=1", "--", "bash", "-c", 'pwd; echo "fb=$FB"; exit 7', env={"FAKE_UNREACHABLE": "dev-2"})
        self.assertEqual(fb.returncode, 7, "stdout: %s\nstderr: %s" % (fb.stdout, fb.stderr))
        lines = fb.stdout.splitlines()
        self.assertEqual(os.path.realpath(lines[0]), os.path.realpath(h.main))
        self.assertEqual(lines[1], "fb=1")
        self.assertIn("fallback-local", fb.stderr)
        self.assertIn("running the command locally in the worktree instead", fb.stderr)
        self.assertIn("ssh to machine 'dev-2' failed", fb.stderr)
        self.assertNotIn("owner@dev-2.example.invalid", fb.stdout + fb.stderr)
        self.assertFalse(os.path.exists(h.runner_dir("main", "dev-2")))
        # selection finds no reachable machine: fallback runs locally without a snapshot or any remote line
        fb2 = h.run("exec", "--fallback-local", "--", "bash", "-c", "echo local-default; exit 3", env={"FAKE_UNREACHABLE": "dev-1"})
        self.assertEqual(fb2.returncode, 3)
        self.assertIn("local-default", fb2.stdout)
        self.assertIn("fallback-local", fb2.stderr)
        self.assertIn("running the command locally in the worktree instead", fb2.stderr)
        self.assertNotIn("snapshot:", fb2.stderr)
        self.assertFalse(os.path.exists(os.path.join(h.remote_home, ".remotree")))
        # snapshot push failure falls back once, locally; the remote hub stays untouched
        hub = h.remote_git_dir("dev-1")
        os.makedirs(os.path.dirname(hub), exist_ok=True)
        h.remote_git(h.remote_home, "init", "--bare", "-q", hub)
        h.remote_git(hub, "config", "remotree.managed", "true")
        hooks = os.path.join(hub, "hooks")
        os.makedirs(hooks, exist_ok=True)
        hook = os.path.join(hooks, "pre-receive")
        with open(hook, "w", encoding="utf-8") as handle:
            handle.write("#!/bin/sh\necho rejected-by-test >&2\nexit 1\n")
        os.chmod(hook, 0o755)
        pushed = h.run("exec", "--fallback-local", "-m", "dev-1", "--", "bash", "-c", "echo local-push-fallback; exit 5")
        self.assertEqual(pushed.returncode, 5, "stdout: %s\nstderr: %s" % (pushed.stdout, pushed.stderr))
        self.assertEqual(pushed.stdout, "local-push-fallback\n")
        self.assertIn("fallback-local", pushed.stderr)
        self.assertIn("could not push snapshot", pushed.stderr)
        self.assertIn("running the command locally in the worktree instead", pushed.stderr)
        self.assertEqual(h.remote_git(hub, "for-each-ref").stdout.strip(), "")
        self.assertFalse(os.path.exists(h.runner_dir("main", "dev-1")))
        os.unlink(hook)
        # when the machine works, --fallback-local runs remotely with no warning
        remote_ok = h.run("exec", "--fallback-local", "-m", "dev-1", "--", "bash", "-c", "echo remote-ok")
        self.assert_ok(remote_ok)
        self.assertEqual(remote_ok.stdout, "remote-ok\n")
        self.assertNotIn("fallback-local", remote_ok.stderr)
        self.assertTrue(os.path.isdir(h.runner_dir("main", "dev-1")))
        # runner errors are not fallback cases: the machine is reachable and the command must not also run locally
        lock = h.lock_dir("main", "dev-1")
        os.makedirs(lock, exist_ok=True)
        try:
            busy = h.run("exec", "--fallback-local", "-m", "dev-1", "--", "bash", "-c", "echo RAN-LOCAL")
            self.assert_fail(busy)
            self.assertNotIn("RAN-LOCAL", busy.stdout)
            self.assertNotIn("fallback-local", busy.stderr)
            self.assertIn("busy", busy.stderr)
        finally:
            shutil.rmtree(lock, ignore_errors=True)

    def test_remote_timeout(self):
        h = self.h
        self._setup_repo()
        started = time.monotonic()
        timed = h.run("exec", "--timeout", "1.0", "--", "bash", "-c", "echo started; sleep 4")
        self.assert_fail(timed)
        self.assertLess(time.monotonic() - started, 3.0)
        self.assertEqual(timed.stdout, "started\n")
        self.assertIn("timed out after 1s on machine 'dev-1'", timed.stderr)
        self.assertIn("remote process may still be running", timed.stderr)
        self.assertIn("[exec]", timed.stderr)
        self.assertIn("next:", timed.stderr)
        snapshot_of(timed)
        self.assertTrue(os.path.isdir(h.runner_dir("main")), "snapshot/runner were created before the timeout")
        # the local ssh process group was killed; in the fake backend the remote shell gets TERM and releases the lock
        self.assertTrue(self.wait_until(lambda: not os.path.exists(h.lock_dir("main"))), "runner lock was not released after the fake remote exited")
        quick = h.run("exec", "--timeout", "5", "--", "bash", "-c", "echo quick")
        self.assert_ok(quick)
        self.assertEqual(quick.stdout, "quick\n")


class TestExecFanout(ExecTest):
    def test_fanout_parallel_prefix_summary_and_single_machine_all(self):
        h = self.h
        self._setup_repo()
        all_one = h.run("exec", "--all", "--", "bash", "-c", "echo only")
        self.assert_ok(all_one)
        self.assertEqual(all_one.stdout, "[dev-1] only\nsummary:\n  dev-1: exit 0\n")
        self.assertNotIn("machine:", all_one.stderr)
        snapshot_of(all_one)
        self.configure_two_machines()
        shared = os.path.join(h.tmp, "fanout-shared")
        os.makedirs(shared, exist_ok=True)
        coord = ('case "$PWD" in *remote-home-dev-2*) me=dev-2; other=dev-1;; *) me=dev-1; other=dev-2;; esac; '
                 'touch "$1/$me.ready"; i=0; while [ "$i" -lt 100 ]; do [ -f "$1/$other.ready" ] && { pwd; echo "tag=${FAN_ENV:-unset} $me saw $other"; exit 0; }; sleep 0.05; i=$((i+1)); done; echo "$me alone"; exit 9')
        result = h.run("exec", "-m", "dev-1", "-m", "dev-2", "--timeout", "10", "--env", "FAN_ENV=fan", "--", "bash", "-c", coord, "_", shared)
        self.assert_ok(result)
        lines = result.stdout.splitlines()
        local_worktree = os.path.realpath(h.main)
        self.assertIn("[dev-1] " + local_worktree, lines)
        self.assertIn("[dev-2] " + local_worktree, lines)
        for machine in ("dev-1", "dev-2"):
            runner = os.path.realpath(h.runner_dir("main", machine))
            self.assertNotIn(runner, result.stdout, "fan-out output rewrites the runner path to the local worktree")
        self.assertIn("[dev-1] tag=fan dev-1 saw dev-2", lines)
        self.assertIn("[dev-2] tag=fan dev-2 saw dev-1", lines)
        self.assertEqual(lines[-3:], ["summary:", "  dev-1: exit 0", "  dev-2: exit 0"])
        self.assertNotIn("machine:", result.stderr)
        sha, runner_key = snapshot_of(result)
        self.assertEqual(runner_key, "main")
        for machine in ("dev-1", "dev-2"):
            hub = h.remote_git_dir(machine)
            runner = h.runner_dir("main", machine)
            self.assertEqual(h.ref_sha("refs/remotree/snapshots/" + sha, cwd=hub, remote=True, home=h.remote_home_for(machine)), sha)
            self.assertEqual(self.remote_git_for(machine, runner, "rev-parse", "HEAD").stdout.strip(), sha)
            self.assertEqual(self.remote_git_for(machine, runner, "config", "--get", "remote.origin.url").stdout.strip(), hub)
        self.assertEqual(sorted(os.listdir(shared)), ["dev-1.ready", "dev-2.ready"])

    def test_fanout_one_failure_and_unreachable(self):
        h = self.h
        self._setup_repo()
        self.configure_two_machines()
        # unreachable target: reported, other target still runs, overall exit 1, no address printed, no remote state created
        unreachable = h.run("exec", "--all", "--", "bash", "-c", "echo reachable-ok", env={"FAKE_UNREACHABLE": "dev-2"})
        self.assert_fail(unreachable)
        text = unreachable.stdout
        self.assertIn("[dev-1] reachable-ok", text)
        self.assertIn("[dev-2] remotree: error: [ssh]", text)
        self.assertIn("[dev-2] next:", text)
        self.assertIn("summary:", text)
        self.assertIn("  dev-1: exit 0", text)
        self.assertRegex(text, r"  dev-2: error \(ssh to machine 'dev-2' failed: ")
        self.assertNotIn("owner@dev-2.example.invalid", text + unreachable.stderr)
        self.assertNotIn("dev-2.example.invalid", text + unreachable.stderr)
        snapshot_of(unreachable)
        self.assertTrue(os.path.isdir(h.runner_dir("main", "dev-1")))
        self.assertFalse(os.path.exists(os.path.join(h.remote_home_for("dev-2"), ".remotree")))
        # one target exits nonzero: summary carries each code, overall exit 1
        command = 'case "$PWD" in *remote-home-dev-2*) echo failing; exit 3;; esac; echo passing'
        result = h.run("exec", "-m", "dev-1", "-m", "dev-2", "--", "bash", "-c", command)
        self.assert_fail(result)
        lines = result.stdout.splitlines()
        self.assertIn("[dev-1] passing", lines)
        self.assertIn("[dev-2] failing", lines)
        self.assertEqual(lines[-3:], ["summary:", "  dev-1: exit 0", "  dev-2: exit 3"])
        self.assertNotIn("[dev-2] remotree: error:", result.stdout, "command nonzero is reported in the summary")
        snapshot_of(result)

    def test_fanout_timeout(self):
        h = self.h
        self._setup_repo()
        self.configure_two_machines()
        command = 'case "$PWD" in *remote-home-dev-2*) echo slow; sleep 5;; esac; echo fast'
        started = time.monotonic()
        result = h.run("exec", "-m", "dev-1", "-m", "dev-2", "--timeout", "1.5", "--", "bash", "-c", command)
        self.assert_fail(result)
        self.assertLess(time.monotonic() - started, 3.5)
        lines = result.stdout.splitlines()
        self.assertIn("[dev-1] fast", lines)
        self.assertIn("[dev-2] slow", lines)
        self.assertIn("[dev-2] remotree: error: [exec] command timed out after 1.5s on machine 'dev-2'; the remote process may still be running", lines)
        self.assertEqual(lines[-3:], ["summary:", "  dev-1: exit 0", "  dev-2: timeout (1.5s)"])
        snapshot_of(result)


class TestExecCleanupStatus(ExecTest):
    def test_status_reports_runners(self):
        h = self.h
        self.assert_ok(h.run("exec", "--", "bash", "-c", "echo status-run"))
        doc = json.loads(self.h.run("status", "--json").stdout)
        self.assertEqual(doc["remote"]["runners"], [{"path": "~/.remotree/runners/demo/main", "key": "main", "locked": False}])
        for key in ("ok", "command", "version", "repo", "env", "machines", "active", "machine", "selected", "remote", "warnings"):
            self.assertIn(key, doc)
        human = h.run("status")
        self.assert_ok(human)
        self.assertIn("  runners:\n    ~/.remotree/runners/demo/main", human.stdout)
        self.assertNotIn("dev-1.example.invalid", human.stdout)
        lock = h.lock_dir("main")
        os.makedirs(lock, exist_ok=True)
        try:
            locked = json.loads(h.run("status", "--json").stdout)
            self.assertTrue(locked["remote"]["runners"][0]["locked"])
            human_locked = h.run("status")
            self.assertIn("    ~/.remotree/runners/demo/main (locked)", human_locked.stdout)
        finally:
            shutil.rmtree(lock, ignore_errors=True)
        foreign = os.path.join(h.remote_home, ".remotree", "runners", "demo", "foreign.txt")
        with open(foreign, "w", encoding="utf-8") as handle:
            handle.write("left alone\n")
        warned = json.loads(h.run("status", "--json").stdout)
        self.assertTrue(any("non-tool-owned" in warning for warning in warned["warnings"]))

    def test_cleanup_removes_runners_worktrees_and_remove_repo(self):
        h = self.h
        self.open_ws("feat-x")
        linked = self.linked_worktree("side-x", "feat-x")
        nested = self.linked_worktree("side-nested", "feat/nested")
        self.assert_ok(h.run("exec", "--", "bash", "-c", "echo main run"))
        self.assert_ok(h.run("exec", "--", "bash", "-c", "echo featx run", cwd=linked))
        self.assert_ok(h.run("exec", "--", "bash", "-c", "echo nested run", cwd=nested))
        hub = h.remote_git_dir()
        wt = h.remote_wt("feat-x")
        snapshots = []
        for ref in h.remote_git(hub, "for-each-ref", "--format=%(refname)", "refs/remotree/snapshots").stdout.splitlines():
            ref = ref.strip()
            if ref:
                snapshots.append((ref, h.ref_sha(ref, cwd=hub, remote=True)))
        self.assertEqual(len(snapshots), 3)
        for key in ("main", "feat-x", "feat/nested"):
            self.assertTrue(os.path.isdir(h.runner_dir(key)), "runner %s missing" % key)
        # dirty worktree gate still blocks cleanup, and nothing (including runners) is removed
        dirty = os.path.join(wt, "dirty.txt")
        with open(dirty, "w", encoding="utf-8") as handle:
            handle.write("uncommitted\n")
        blocked = h.run("cleanup", "-m", "dev-1", "--apply")
        self.assert_fail(blocked)
        self.assertIn("blockers:", blocked.stdout)
        self.assertIn("dirty", blocked.stdout)
        self.assertIn("nothing was removed", blocked.stdout)
        for key in ("main", "feat-x", "feat/nested"):
            self.assertTrue(os.path.isdir(h.runner_dir(key)))
        self.assertTrue(os.path.isdir(wt))
        self.assertTrue(os.path.exists(self.h.state_file()))
        os.remove(dirty)
        # a held runner lock is a blocker: nothing is removed, including worktrees
        lock = h.lock_dir("feat-x")
        os.makedirs(lock, exist_ok=True)
        try:
            busy = h.run("cleanup", "-m", "dev-1", "--apply")
            self.assert_fail(busy)
            self.assertIn("blockers:", busy.stdout)
            self.assertIn("busy", busy.stdout)
            self.assertIn("lock", busy.stdout)
            self.assertIn("nothing was removed", busy.stdout)
            self.assertTrue(os.path.isdir(wt))
            for key in ("main", "feat-x", "feat/nested"):
                self.assertTrue(os.path.isdir(h.runner_dir(key)))
            self.assertTrue(os.path.exists(self.h.state_file()))
        finally:
            shutil.rmtree(lock, ignore_errors=True)
        # branch cleanup removes only that branch's runner (no worktree for feat/nested)
        branch_clean = h.run("cleanup", "feat/nested", "-m", "dev-1", "--apply")
        self.assert_ok(branch_clean)
        self.assertIn("removed runner: ~/.remotree/runners/demo/feat/nested", branch_clean.stdout)
        self.assertFalse(os.path.exists(h.runner_dir("feat/nested")))
        self.assertFalse(os.path.exists(os.path.join(h.remote_home, ".remotree", "runners", "demo", "feat")), "empty nested runner parent must be pruned")
        self.assertTrue(os.path.isdir(h.runner_dir("main")))
        self.assertTrue(os.path.isdir(h.runner_dir("feat-x")))
        self.assertTrue(os.path.isdir(wt))
        self.assertTrue(os.path.exists(self.h.state_file()))
        # recreate the nested runner, then preview the full cleanup
        self.assert_ok(h.run("exec", "--", "bash", "-c", "echo nested run", cwd=nested))
        preview = h.run("cleanup", "-m", "dev-1")
        self.assert_ok(preview)
        for needle in ("remove worktree ~/.remotree/worktrees/demo/feat-x (branch feat-x)",
                       "remove runner ~/.remotree/runners/demo/main (disposable cache; ignored build caches are lost)",
                       "remove runner ~/.remotree/runners/demo/feat-x (disposable cache; ignored build caches are lost)",
                       "remove runner ~/.remotree/runners/demo/feat/nested (disposable cache; ignored build caches are lost)",
                       "remove local active state .git/remotree/active.json"):
            self.assertIn(needle, preview.stdout)
        self.assertTrue(os.path.isdir(wt))
        self.assertTrue(os.path.isdir(h.runner_dir("main")))
        applied = h.run("cleanup", "-m", "dev-1", "--apply")
        self.assert_ok(applied)
        for needle in ("removed worktree: ~/.remotree/worktrees/demo/feat-x (branch feat-x)",
                       "removed runner: ~/.remotree/runners/demo/main (disposable cache; ignored build caches were lost)",
                       "removed runner: ~/.remotree/runners/demo/feat-x (disposable cache; ignored build caches were lost)",
                       "removed runner: ~/.remotree/runners/demo/feat/nested (disposable cache; ignored build caches were lost)",
                       "removed empty directory: ~/.remotree/runners/demo/feat"):
            self.assertIn(needle, applied.stdout)
        self.assertFalse(os.path.exists(wt))
        self.assertFalse(os.path.exists(os.path.join(h.remote_home, ".remotree", "runners")))
        self.assertFalse(os.path.exists(os.path.join(h.remote_home, ".remotree", "locks")))
        self.assertFalse(os.path.exists(self.h.state_file()))
        self.assertTrue(os.path.isdir(hub), "plain cleanup keeps the hub (and its snapshot refs) until --remove-repo")
        self.assertEqual(h.ref_sha("refs/heads/feat-x", cwd=hub, remote=True), h.git("rev-parse", "main").stdout.strip())
        for ref, sha in snapshots:
            self.assertEqual(h.ref_sha(ref, cwd=hub, remote=True), sha, "snapshot refs remain in the hub until --remove-repo")
        removed = h.run("cleanup", "-m", "dev-1", "--apply", "--remove-repo")
        self.assert_ok(removed)
        self.assertIn("removed bare repo: ~/.remotree/demo.git", removed.stdout)
        self.assertFalse(os.path.exists(hub))
        self.assertFalse(os.path.exists(os.path.join(h.remote_home, ".remotree", "runners")))
        self.assertFalse(os.path.exists(os.path.join(h.remote_home, ".remotree", "locks")))

    def test_cleanup_refuses_busy_lock_foreign_and_symlink_paths(self):
        h = self.h
        self.open_ws("feat-x")
        linked = self.linked_worktree("side-x", "feat-x")
        self.assert_ok(h.run("exec", "--", "bash", "-c", "echo main run"))
        self.assert_ok(h.run("exec", "--", "bash", "-c", "echo featx run", cwd=linked))
        self.assertTrue(os.path.isdir(h.runner_dir("main")))
        self.assertTrue(os.path.isdir(h.runner_dir("feat-x")))
        foreign = os.path.join(h.remote_home, ".remotree", "runners", "demo", "foreign")
        os.makedirs(foreign, exist_ok=True)
        with open(os.path.join(foreign, "keep.txt"), "w", encoding="utf-8") as handle:
            handle.write("foreign\n")
        # branch cleanup removes that branch's worktree+runner, leaving other runners and foreign paths alone
        scoped = h.run("cleanup", "feat-x", "-m", "dev-1", "--apply")
        self.assert_ok(scoped)
        self.assertIn("removed worktree: ~/.remotree/worktrees/demo/feat-x (branch feat-x)", scoped.stdout)
        self.assertIn("removed runner: ~/.remotree/runners/demo/feat-x (disposable cache; ignored build caches were lost)", scoped.stdout)
        self.assertFalse(os.path.exists(h.remote_wt("feat-x")))
        self.assertFalse(os.path.exists(h.runner_dir("feat-x")))
        self.assertTrue(os.path.isdir(h.runner_dir("main")))
        self.assertEqual(read_text(os.path.join(foreign, "keep.txt")), "foreign\n")
        self.assertFalse(os.path.exists(self.h.state_file()))
        hub = h.remote_git_dir()
        # a symlinked runner path blocks cleanup and is never followed
        runner = h.runner_dir("main")
        moved = os.path.join(h.tmp, "moved-main-runner")
        shutil.move(runner, moved)
        with open(os.path.join(moved, "keep.txt"), "w", encoding="utf-8") as handle:
            handle.write("moved\n")
        os.symlink(moved, runner)
        try:
            symlinked = h.run("cleanup", "-m", "dev-1", "--remove-repo")
            self.assert_fail(symlinked)
            self.assertIn("blockers:", symlinked.stdout)
            self.assertIn("symlink", symlinked.stdout)
            self.assertTrue(os.path.isdir(hub))
            self.assertEqual(read_text(os.path.join(moved, "keep.txt")), "moved\n")
            self.assertTrue(os.path.islink(runner))
        finally:
            os.unlink(runner)
            shutil.move(moved, runner)
        # held runner lock blocks cleanup and --remove-repo; nothing removed
        lock = h.lock_dir("main")
        os.makedirs(lock, exist_ok=True)
        try:
            busy = h.run("cleanup", "-m", "dev-1", "--remove-repo", "--apply")
            self.assert_fail(busy)
            self.assertIn("blockers:", busy.stdout)
            self.assertIn("busy", busy.stdout)
            self.assertTrue(os.path.isdir(runner))
            self.assertTrue(os.path.isdir(hub))
        finally:
            shutil.rmtree(lock, ignore_errors=True)
        # foreign paths under runners/<repo> block --remove-repo but not plain cleanup
        blocked = h.run("cleanup", "-m", "dev-1", "--remove-repo", "--apply")
        self.assert_fail(blocked)
        self.assertIn("blockers:", blocked.stdout)
        self.assertIn("not a tool-owned runner", blocked.stdout)
        self.assertTrue(os.path.isdir(hub))
        self.assertTrue(os.path.isdir(runner))
        self.assertTrue(os.path.isdir(foreign))
        plain = h.run("cleanup", "-m", "dev-1", "--apply")
        self.assert_ok(plain)
        self.assertIn("note: runner path ~/.remotree/runners/demo/foreign/keep.txt is not tool-owned; leaving it alone", plain.stdout)
        self.assertIn("removed runner: ~/.remotree/runners/demo/main (disposable cache; ignored build caches were lost)", plain.stdout)
        self.assertFalse(os.path.exists(runner))
        self.assertEqual(read_text(os.path.join(foreign, "keep.txt")), "foreign\n")
        self.assertTrue(os.path.isdir(hub))
        still_blocked = h.run("cleanup", "-m", "dev-1", "--remove-repo", "--apply")
        self.assert_fail(still_blocked)
        self.assertIn("not a tool-owned runner", still_blocked.stdout)
        self.assertTrue(os.path.isdir(hub))
        shutil.rmtree(foreign)
        removed = h.run("cleanup", "-m", "dev-1", "--remove-repo", "--apply")
        self.assert_ok(removed)
        self.assertFalse(os.path.exists(hub))
        self.assertFalse(os.path.exists(os.path.join(h.remote_home, ".remotree", "runners")))
        # runners are removable even when the hub is already missing
        self._setup_repo_for_cleanup()
        self.assert_ok(h.run("exec", "--", "bash", "-c", "echo recreate"))
        self.assertTrue(os.path.isdir(h.runner_dir("main")))
        shutil.rmtree(hub)
        orphan = h.run("cleanup", "-m", "dev-1", "--apply")
        self.assert_ok(orphan)
        self.assertIn("remote repo: missing", orphan.stdout)
        self.assertIn("removed runner: ~/.remotree/runners/demo/main", orphan.stdout)
        self.assertFalse(os.path.exists(h.runner_dir("main")))

    def _setup_repo_for_cleanup(self):
        h = self.h
        with open(os.path.join(h.main, ".gitignore"), "w", encoding="utf-8") as handle:
            handle.write(".env\ncache/\n")
        with open(os.path.join(h.main, "tracked.txt"), "w", encoding="utf-8") as handle:
            handle.write("tracked\n")
        h.git("add", ".gitignore", "tracked.txt")
        h.git("commit", "-q", "-m", "cleanup setup")


if __name__ == "__main__":
    unittest.main()
