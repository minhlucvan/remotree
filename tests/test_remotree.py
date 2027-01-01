#!/usr/bin/env python3
"""Black-box tests for remotree: fake ssh/tmux, real local git, temp HOMEs.

Run with: PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest discover -s tests -v
"""

import json
import os
import select
import shutil
import signal
import stat
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from support import (  # noqa: E402
    REMOTREE_PY,
    REPO_ROOT,
    TESTS_DIR,
    RemotreeTest,
    write_wrapper,
)


def read_text(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


class TestCLISurface(RemotreeTest):
    def test_help_version_and_usage_errors(self):
        result = self.h.run("--help")
        self.assertEqual(result.returncode, 0)
        for verb in ("setup", "status", "open", "enter", "run", "exec", "send", "bring", "close", "cleanup"):
            self.assertIn(verb, result.stdout)
        self.assertIn("--version", result.stdout)
        version = self.h.run("--version")
        self.assertEqual(version.returncode, 0)
        self.assertEqual(version.stdout.strip(), "remotree 0.2.0")
        self.assertIn("--apply", self.h.run("setup", "--help").stdout)
        self.assertIn("--json", self.h.run("status", "--help").stdout)
        self.assertIn("--from", self.h.run("open", "--help").stdout)
        self.assertIn("--timeout", self.h.run("run", "--help").stdout)
        exec_help = self.h.run("exec", "--help").stdout
        self.assertIn("--all", exec_help)
        self.assertIn("--local", exec_help)
        self.assertIn("--timeout", exec_help)
        self.assertIn("--env", exec_help)
        self.assertIn("--fallback-local", exec_help)
        self.assertIn("--remove-repo", self.h.run("cleanup", "--help").stdout)
        self.assertIn("--discard-dirty", self.h.run("cleanup", "--help").stdout)
        # --json only on status; --apply only on setup/cleanup
        self.assertEqual(self.h.run("open", "--json").returncode, 2)
        self.assertEqual(self.h.run("send", "--apply").returncode, 2)
        self.assertEqual(self.h.run("setup", "-m", "dev-1").returncode, 2)
        # `run` needs the explicit argv separator
        no_sep = self.h.run("run", "echo", "hi")
        self.assertEqual(no_sep.returncode, 2)
        self.assertIn("`--`", no_sep.stderr)
        self.assertIn("next:", no_sep.stderr)
        empty = self.h.run("run", "--")
        self.assertEqual(empty.returncode, 2)
        self.assertIn("next:", empty.stderr)


class TestConfig(RemotreeTest):
    def test_config_keys_overrides_errors_and_gitignore(self):
        self.h.write_env(
            "SOME_APP_SECRET=must-never-be-printed\n"
            "REMOTREE_MACHINES=dev-1=owner@dev-1.example.invalid\n"
            "REMOTREE_DEFAULT=dev-1\n"
            "REMOTREE_AGENT=claude --model x\n"
        )
        preview = self.h.run("setup")
        self.assert_ok(preview)
        self.assertIn("owner@dev-1.example.invalid", preview.stdout)
        self.assertNotIn("must-never-be-printed", preview.stdout + preview.stderr)
        self.assertNotIn("SOME_APP_SECRET", preview.stdout + preview.stderr)
        # process env wins over .env
        opened = self.h.run(
            "open", "feat-x",
            env={"REMOTREE_MACHINES": "dev-2=owner@dev-2.example.invalid",
                 "REMOTREE_DEFAULT": "dev-2", "REMOTREE_REPO_NAME": "override-key"},
        )
        self.assert_ok(opened)
        self.assertIn("machine: dev-2 (source: default)", opened.stdout)
        self.assertNotIn("must-never-be-printed", opened.stdout + opened.stderr)
        self.assertTrue(os.path.isdir(os.path.join(self.h.remote_home, ".remotree", "override-key.git")))
        self.assertTrue(os.path.isdir(os.path.join(self.h.remote_home, ".remotree", "worktrees", "override-key", "feat-x")))
        # configuration errors name the gate and the next step, and never contact a remote
        self.h.clear_ssh_log()
        cases = [
            ("REMOTREE_MACHINES=Dev=owner@host.example.invalid\n", "invalid machine ID"),
            ("REMOTREE_MACHINES=local=owner@host.example.invalid\n", "reserved"),
            ("REMOTREE_MACHINES=dev-1=owner@a.example.invalid,dev-1=owner@b.example.invalid\n", "duplicate"),
            ("REMOTREE_MACHINES=dev-1=owner@a.example.invalid,\n", "empty entry"),
            ("REMOTREE_MACHINES=dev-1=host.example.invalid\n", "user@host"),
            ("REMOTREE_MACHINES=dev-1=owner@a.example.invalid\nREMOTREE_DEFAULT=nope\n", "unknown machine"),
            ("REMOTREE_MACHINES=\n", "empty or missing"),
            ("REMOTREE_MACHINES=dev-1=owner@a.example.invalid\nREMOTREE_ROOT=/\n", "must not be /"),
            ("REMOTREE_MACHINES=dev-1=owner@a.example.invalid\nREMOTREE_ROOT=/srv\n", "too shallow"),
            ("REMOTREE_MACHINES=dev-1=owner@a.example.invalid\nREMOTREE_MIN_FREE_GB=lots\n", "not a number"),
        ]
        for text, needle in cases:
            with self.subTest(text=text.strip().splitlines()[-1]):
                self.h.write_env(text)
                result = self.h.run("setup")
                self.assert_fail(result)
                self.assert_gate(result, gate="config")
                self.assertIn(needle, result.stderr)
        self.assertEqual(self.h.ssh_calls(), [])
        # .env not gitignored -> warning; restoring .gitignore silences it
        self.h.write_env({"REMOTREE_MACHINES": "dev-1=owner@dev-1.example.invalid"})
        gitignore = os.path.join(self.h.main, ".gitignore")
        with open(gitignore, "w", encoding="utf-8") as handle:
            handle.write("*.tmp\n")
        warned = self.h.run("setup")
        self.assert_ok(warned)
        self.assertIn("warning:", warned.stdout)
        self.assertIn("not gitignored", warned.stdout)
        with open(gitignore, "w", encoding="utf-8") as handle:
            handle.write(".env\n")
        quiet = self.h.run("setup")
        self.assert_ok(quiet)
        self.assertNotIn("warning:", quiet.stdout)


class TestMachineSelection(RemotreeTest):
    def test_selection_rules(self):
        both = "REMOTREE_MACHINES=dev-1=owner@dev-1.example.invalid,dev-2=owner@dev-2.example.invalid\n"
        self.h.write_env(both + "REMOTREE_DEFAULT=dev-1\n")
        unreach1 = {"FAKE_UNREACHABLE": "dev-1"}
        failed = self.h.run("open", "feat-x", "--from", "main", env=unreach1)
        self.assert_fail(failed)
        self.assertIn("default machine 'dev-1' is not reachable", failed.stderr)
        self.assertIn("not falling back", failed.stderr)
        self.assertFalse(os.path.exists(self.h.remote_git_dir()))
        chosen = self.h.run("open", "feat-x", "--from", "main", "-m", "dev-2", env=unreach1)
        self.assert_ok(chosen)
        self.assertIn("machine: dev-2 (source: explicit)", chosen.stdout)
        human = self.h.run("status", "-m", "nope")
        self.assertEqual(human.returncode, 2)
        self.assertIn("unknown machine", human.stderr)
        self.assertIn("next:", human.stderr)
        unknown_json = self.h.run("status", "-m", "nope", "--json")
        self.assertEqual(unknown_json.returncode, 2)
        self.assertFalse(json.loads(unknown_json.stdout)["ok"])
        # active machine removed from .env: warn and continue with default/auto
        self.h.write_env("REMOTREE_MACHINES=dev-1=owner@dev-1.example.invalid\n")
        removed = self.h.run("status", "--json")
        self.assert_ok(removed)
        doc = json.loads(removed.stdout)
        self.assertEqual((doc["machine"], doc["selected"]), ("dev-1", "auto"))
        self.assertTrue(any("no longer in REMOTREE_MACHINES" in w for w in doc["warnings"]))
        # active machine configured but unreachable: fail with a hint, never fall back
        self.h.write_env(both + "REMOTREE_DEFAULT=dev-1\n")
        down = self.h.run("status", "--json", env={"FAKE_UNREACHABLE": "dev-2"})
        self.assert_fail(down)
        doc = json.loads(down.stdout)
        self.assertFalse(doc["ok"])
        self.assertEqual(doc["gate"], "machine")
        self.assertIn("not reachable", doc["error"])
        self.assertIn("next", doc)
        # with no active workspace and no default, the first reachable machine in list order wins
        self.assert_ok(self.h.run("close"))
        self.h.write_env(both)
        auto = self.h.run("status", "--json", env=unreach1)
        self.assert_ok(auto)
        doc = json.loads(auto.stdout)
        self.assertEqual((doc["machine"], doc["selected"]), ("dev-2", "auto"))


    def test_base_branch_refused_and_removed_active_machine_refuses_mutations(self):
        # M2: a workspace must not check out the base branch; the default open workflow stays safe
        refused = self.h.run("open", "main")
        self.assert_fail(refused)
        self.assertIn("[workspace]", refused.stderr)
        self.assertIn("base branch", refused.stderr)
        self.assertIn("--base", refused.stderr)
        self.assertFalse(os.path.exists(self.h.remote_wt("main")))
        self.assertFalse(os.path.exists(self.h.state_file()))
        opened = self.open_ws("feat-x")  # --from main
        self.assertIn("base: main", opened.stdout)
        self.assertIn("worktree: ~/.remotree/worktrees/demo/feat-x (created", opened.stdout)
        # a different base lets the base-named branch be a workspace (the hint's --base path)
        alternative = self.h.run("open", "main", "--base", "develop", "--from", "main")
        self.assert_ok(alternative)
        self.assertIn("base: develop", alternative.stdout)
        self.assertIn("worktree: ~/.remotree/worktrees/demo/main (attached", alternative.stdout)
        # M5: active machine removed from .env -> active-bound mutations refuse unless -m is given
        self.h.write_env("REMOTREE_MACHINES=dev-2=owner@dev-2.example.invalid\nREMOTREE_DEFAULT=dev-2\n")
        for args in (("send",), ("enter",), ("run", "--", "echo", "hi"), ("bring",), ("open", "feat-y")):
            with self.subTest(args=args):
                result = self.h.run(*args)
                self.assert_fail(result)
                self.assertIn("[machine]", result.stderr)
                self.assertIn("no longer in REMOTREE_MACHINES", result.stderr)
                self.assertIn("-m", result.stderr)
                self.assertIn("left unchanged", result.stderr)
        self.assertEqual(json.loads(read_text(self.h.state_file()))["machine"], "dev-1")
        # explicit -m is accepted by the gates
        explicit = self.h.run("enter", "-m", "dev-2", "--print")
        self.assert_ok(explicit)
        self.assertIn("machine: dev-2 (source: explicit)", explicit.stdout)
        # non-mutating status keeps the warn-and-fallback behaviour
        status = self.h.run("status", "--json")
        self.assert_ok(status)
        doc = json.loads(status.stdout)
        self.assertEqual((doc["machine"], doc["selected"]), ("dev-2", "default"))
        self.assertTrue(any("no longer in REMOTREE_MACHINES" in w for w in doc["warnings"]))


class TestSetup(RemotreeTest):
    def _user_config(self):
        return os.path.join(self.h.local_home, ".ssh", "config")

    def _managed(self):
        return os.path.join(self.h.local_home, ".config", "remotree", "ssh_config")

    def test_preview_apply_idempotent_and_backup(self):
        original = "# my ssh config\nHost *\n    ServerAliveInterval 10\n"
        with open(self._user_config(), "w", encoding="utf-8") as handle:
            handle.write(original)
        preview = self.h.run("setup")
        self.assert_ok(preview)
        self.assertIn("preview", preview.stdout)
        self.assertIn("will write", preview.stdout)
        self.assertIn("will create", preview.stdout)
        self.assertFalse(os.path.exists(self._managed()))
        self.assertEqual(read_text(self._user_config()), original)
        first = self.h.run("setup", "--apply")
        self.assert_ok(first)
        managed = read_text(self._managed())
        for line in ("Host dev-1", "HostName dev-1.example.invalid", "User owner",
                     "ServerAliveInterval 30", "ServerAliveCountMax 4"):
            self.assertIn(line, managed)
        option_lines = [line.strip() for line in managed.splitlines() if line.strip() and not line.strip().startswith("#")]
        self.assertFalse(any(line.startswith("IdentityFile") for line in option_lines))
        self.assertFalse(any(line.startswith("ForwardAgent") for line in option_lines))
        self.assertNotIn(" -A", managed)
        self.assertEqual(stat.S_IMODE(os.stat(self._managed()).st_mode), 0o600)
        config = read_text(self._user_config())
        self.assertIn("Include ~/.config/remotree/ssh_config", config)
        self.assertLess(config.index("Include "), config.index("Host *"))
        for line in original.splitlines():
            self.assertIn(line, config.splitlines())
        self.assertTrue(config.endswith("Host *\n    ServerAliveInterval 10\n"))
        backup = self._user_config() + ".remotree.bak"
        self.assertEqual(read_text(backup), original)
        resolved = subprocess.run(["ssh", "-G", "dev-1"], env=self.h.env, text=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(resolved.returncode, 0)
        self.assertIn("hostname dev-1.example.invalid", resolved.stdout)
        self.assertIn("user owner", resolved.stdout)
        second = self.h.run("setup", "--apply")
        self.assert_ok(second)
        self.assertIn("no changes", second.stdout)
        self.assertIn("ssh dev-1", second.stdout)
        self.assertEqual(read_text(self._user_config()).count("remotree/ssh_config"), 1)
        self.assertEqual(read_text(backup), original)
        self.assertEqual(read_text(self._managed()), managed)

    def test_conflict_and_regeneration(self):
        conflict_text = "Host dev-1\n    HostName other.example.invalid\n    User someone\n"
        with open(self._user_config(), "w", encoding="utf-8") as handle:
            handle.write(conflict_text)
        for args in (("setup",), ("setup", "--apply")):
            with self.subTest(args=args):
                result = self.h.run(*args)
                self.assert_fail(result)
                self.assertIn("conflict", (result.stdout + result.stderr).lower())
                self.assertIn("nothing was written", result.stdout)
                self.assertFalse(os.path.exists(self._managed()))
                self.assertFalse(os.path.exists(self._user_config() + ".remotree.bak"))
                self.assertEqual(read_text(self._user_config()), conflict_text)
        original = "# my config\nHost *\n    ServerAliveInterval 10\n"
        with open(self._user_config(), "w", encoding="utf-8") as handle:
            handle.write(original)
        self.h.write_env("REMOTREE_MACHINES=dev-1=owner@dev-1.example.invalid,dev-2=owner@dev-2.example.invalid\n"
                         "REMOTREE_DEFAULT=dev-1\n")
        self.assert_ok(self.h.run("setup", "--apply"))
        self.assertIn("Host dev-2", read_text(self._managed()))
        # removed machine -> alias removed; changed address -> managed block rewritten; stale mapping is not a conflict
        self.h.write_env("REMOTREE_MACHINES=dev-1=owner@dev-1-new.example.invalid,dev-3=owner@dev-3.example.invalid\n"
                         "REMOTREE_DEFAULT=dev-3\n")
        result = self.h.run("setup", "--apply")
        self.assert_ok(result)
        managed = read_text(self._managed())
        self.assertIn("HostName dev-1-new.example.invalid", managed)
        self.assertIn("Host dev-3", managed)
        self.assertNotIn("Host dev-2", managed)
        resolved = subprocess.run(["ssh", "-G", "dev-1"], env=self.h.env, text=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertIn("hostname dev-1-new.example.invalid", resolved.stdout)
        self.assertEqual(read_text(self._user_config()).count("remotree/ssh_config"), 1)
        self.assertEqual(read_text(self._user_config() + ".remotree.bak"), original)


    def test_host_star_defaults_equals_syntax_and_alias_transport(self):
        user_config = self._user_config()
        managed = self._managed()
        # M6: generic Host * defaults are not a conflict; the managed Host block is prepended and wins
        with open(user_config, "w", encoding="utf-8") as handle:
            handle.write("Host *\n    User some-default\n    ServerAliveInterval 10\n")
        first = self.h.run("setup", "--apply")
        self.assert_ok(first)
        self.assertIn("Host dev-1", read_text(managed))
        resolved = subprocess.run(["ssh", "-G", "dev-1"], env=self.h.env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertIn("hostname dev-1.example.invalid", resolved.stdout)
        self.assertIn("user owner", resolved.stdout)
        # L9: Host=name / HostName=value / User=value equals syntax is parsed for conflict detection
        with open(user_config, "w", encoding="utf-8") as handle:
            handle.write("Host=dev-1\n    HostName=other.example.invalid\n    User=someone\n")
        conflict = self.h.run("setup", "--apply")
        self.assert_fail(conflict)
        self.assertIn("conflict", (conflict.stdout + conflict.stderr).lower())
        self.assertIn("Host dev-1", read_text(managed))
        # HIGH4 + L9 + user-owned alias: an explicit matching Host dev-1 with Port/ProxyJump is kept,
        # setup does not shadow it (managed excludes dev-1), Include= is recognised, and transport uses
        # the alias target so those SSH options are honoured.
        original = ("Include=~/.config/remotree/ssh_config\n"
                    "Host dev-1\n"
                    "    HostName=dev-1.example.invalid\n"
                    "    User=owner\n"
                    "    Port=2222\n"
                    "    ProxyJump=jump.example.invalid\n"
                    "Host *\n"
                    "    ServerAliveInterval=10\n")
        with open(user_config, "w", encoding="utf-8") as handle:
            handle.write(original)
        second = self.h.run("setup", "--apply")
        self.assert_ok(second)
        self.assertNotIn("Host dev-1", read_text(managed))
        self.assertEqual(read_text(user_config), original)
        resolved = subprocess.run(["ssh", "-G", "dev-1"], env=self.h.env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        for needle in ("hostname dev-1.example.invalid", "user owner", "port 2222", "proxyjump jump.example.invalid"):
            self.assertIn(needle, resolved.stdout)
        self.h.clear_ssh_log()
        status = self.h.run("status", "--json")
        self.assert_ok(status)
        self.open_ws("feat-x")
        self.assert_ok(self.h.run("run", "--", "bash", "-c", "echo alias-ok"))
        self.assert_ok(self.h.run("enter", "--print"))
        self.h.local_commit("feat-x", name="local.txt", content="one\n")
        self.assert_ok(self.h.run("send", "--ref", "feat-x"))
        self.assert_ok(self.h.run("bring", "feat-x"))
        self.assert_ok(self.h.run("close", "--stop"))
        transport = [call for call in self.h.ssh_calls() if call.get("kind") in ("probe", "script", "git", "attach")]
        self.assertTrue(transport)
        for call in transport:
            self.assertEqual(call["target"], "dev-1", "expected alias target for %s, got %r" % (call.get("kind"), call["target"]))
        # fallback: without a matching alias, transport uses the .env address, which status never prints
        self.h.clear_ssh_log()
        clean_home = os.path.join(self.h.tmp, "clean-home")
        os.makedirs(clean_home, exist_ok=True)
        fallback = self.h.run("status", "--json", env={"HOME": clean_home})
        self.assert_ok(fallback)
        self.assertNotIn("owner@dev-1.example.invalid", fallback.stdout)
        transport = [call for call in self.h.ssh_calls() if call.get("kind") in ("probe", "script", "git", "attach")]
        self.assertTrue(transport)
        for call in transport:
            self.assertEqual(call["target"], "owner@dev-1.example.invalid")


class TestOpen(RemotreeTest):
    def _config(self, key):
        return self.h.remote_git(self.h.remote_git_dir(), "config", "--get", key).stdout.strip()

    def test_open_seed_idempotent_and_refusals(self):
        main_sha = self.h.git("rev-parse", "main").stdout.strip()
        result = self.open_ws("feat-x")
        self.assertIn("machine: dev-1 (source: default)", result.stdout)
        self.assertIn("base: main (updated from main", result.stdout)
        self.assertIn("worktree: ~/.remotree/worktrees/demo/feat-x (created", result.stdout)
        self.assertIn("state: .git/remotree/active.json", result.stdout)
        self.assertIn("remotree enter", result.stdout)
        git_dir = self.h.remote_git_dir()
        self.assertEqual(self.h.remote_git(git_dir, "rev-parse", "--is-bare-repository").stdout.strip(), "true")
        self.assertEqual(self._config("user.name"), "Owner")
        self.assertEqual(self._config("user.email"), "owner@example.invalid")
        self.assertEqual(self._config("remotree.base"), "main")
        self.assertEqual(self.h.ref_sha("refs/heads/main", cwd=git_dir, remote=True), main_sha)
        self.assertEqual(self.h.ref_sha("refs/remotes/origin/main", cwd=git_dir, remote=True), main_sha)
        wt = self.h.remote_wt("feat-x")
        self.assertEqual(self.h.remote_git(wt, "symbolic-ref", "--short", "HEAD").stdout.strip(), "feat-x")
        self.assertEqual(self.h.ref_sha("refs/heads/feat-x", cwd=git_dir, remote=True), main_sha)
        self.assertEqual(self.h.remote_git(wt, "for-each-ref", "--format=%(upstream)", "refs/heads/feat-x").stdout.strip(), "")
        state = json.loads(read_text(self.h.state_file()))
        self.assertEqual(set(state), {"machine", "branch", "worktree", "base", "opened_at"})
        self.assertEqual(state["machine"], "dev-1")
        self.assertEqual(state["branch"], "feat-x")
        self.assertEqual(state["worktree"], "~/.remotree/worktrees/demo/feat-x")
        self.assertEqual(state["base"], "main")
        self.assertTrue(state["opened_at"].endswith("Z"))
        self.assertEqual(stat.S_IMODE(os.stat(self.h.state_file()).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(self.h.state_file())).st_mode), 0o700)
        # idempotent re-open: existing worktree reused, remote commit preserved, base up to date
        remote_tip = self.h.remote_commit(wt)
        again = self.h.run("open", "feat-x")
        self.assert_ok(again)
        self.assertIn("worktree: ~/.remotree/worktrees/demo/feat-x (existing", again.stdout)
        self.assertIn("base: main (up to date", again.stdout)
        self.assertEqual(self.h.ref_sha("refs/heads/feat-x", cwd=git_dir, remote=True), remote_tip)
        self.assertEqual(self.h.remote_git(wt, "rev-parse", "HEAD").stdout.strip(), remote_tip)
        # M3: if refs/remotes/origin/<base> is missing, the atomic base push recreates both refs
        self.h.remote_git(git_dir, "update-ref", "-d", "refs/remotes/origin/main")
        self.assertIsNone(self.h.ref_sha("refs/remotes/origin/main", cwd=git_dir, remote=True))
        repaired = self.h.run("open", "feat-x")
        self.assert_ok(repaired)
        self.assertEqual(self.h.ref_sha("refs/remotes/origin/main", cwd=git_dir, remote=True), main_sha)
        self.assertEqual(self.h.ref_sha("refs/heads/main", cwd=git_dir, remote=True), main_sha)
        # branch with '/' creates a nested worktree directory
        nested = self.h.run("open", "feat/nested", "--from", "main", env={"REMOTREE_MIN_FREE_GB": "999999999"})
        self.assert_ok(nested)
        self.assertIn("worktree: ~/.remotree/worktrees/demo/feat/nested (created", nested.stdout)
        self.assertIn("low disk space", nested.stderr)
        self.assertTrue(os.path.isdir(self.h.remote_wt("feat/nested")))
        # branch/base validation is a usage error; a missing seed ref is a blocker
        for bad in ("bad branch", "bad..branch", "@{-1}"):
            with self.subTest(bad=bad):
                invalid = self.h.run("open", bad, "--from", "main")
                self.assertEqual(invalid.returncode, 2)
                self.assertIn("[branch]", invalid.stderr)
                self.assertIn("next:", invalid.stderr)
        self.assertEqual(self.h.run("open", "-bad", "--from", "main").returncode, 2)
        bad_base = self.h.run("open", "feat-y", "--from", "main", "--base", "bad..base")
        self.assertEqual(bad_base.returncode, 2)
        self.assertIn("[base]", bad_base.stderr)
        missing_seed = self.h.run("open", "feat-z", "--from", "does-not-exist")
        self.assert_fail(missing_seed)
        self.assertIn("[seed ref]", missing_seed.stderr)
        self.assertFalse(os.path.exists(self.h.remote_wt("feat-z")))
        # an existing path that is not a registered worktree is refused and left untouched
        taken = os.path.join(self.h.remote_home, ".remotree", "worktrees", "demo", "taken")
        os.makedirs(taken, exist_ok=True)
        keep = os.path.join(taken, "keep.txt")
        with open(keep, "w", encoding="utf-8") as handle:
            handle.write("do not touch\n")
        taken_result = self.h.run("open", "taken", "--from", "main")
        self.assert_fail(taken_result)
        self.assertIn("[worktree]", taken_result.stderr)
        self.assertIn("not a registered worktree", taken_result.stderr)
        self.assertEqual(read_text(keep), "do not touch\n")
        # a base checked out in a worktree is never updated
        checked = self.h.run("open", "feat-y", "--from", "main", "--base", "feat/nested")
        self.assert_fail(checked)
        self.assertIn("[base update]", checked.stderr)
        self.assertIn("checked out", checked.stderr)
        self.assertIn("cleanup feat/nested", checked.stderr)
        self.assertFalse(os.path.exists(self.h.remote_wt("feat-y")))
        self.assertFalse(os.path.exists(self.h.state_file()) and json.loads(read_text(self.h.state_file()))["branch"] == "feat-y")
        # a non-fast-forward base update is refused without force, and the atomic push updates neither ref:
        # refs/heads/main is advanced out of band (C) while refs/remotes/origin/main stays at A; local main is
        # rewritten to B (a descendant of A, not of C), so without --atomic origin/main would move to B.
        old_main = self.h.ref_sha("refs/heads/main", cwd=git_dir, remote=True)
        self.h.git("checkout", "-q", "-b", "oob", old_main)
        with open(os.path.join(self.h.main, "oob.txt"), "w", encoding="utf-8") as handle:
            handle.write("out of band\n")
        self.h.git("add", "oob.txt")
        self.h.git("commit", "-q", "-m", "out-of-band base move")
        oob = self.h.git("rev-parse", "HEAD").stdout.strip()
        self.h.git("push", "-q", git_dir, "%s:refs/heads/main" % oob)
        self.h.git("checkout", "-q", "main")
        self.h.git("reset", "-q", "--hard", old_main)
        with open(os.path.join(self.h.main, "rewrite.txt"), "w", encoding="utf-8") as handle:
            handle.write("rewritten\n")
        self.h.git("add", "rewrite.txt")
        self.h.git("commit", "-q", "-m", "local base rewrite")
        self.assertNotEqual(self.h.git("rev-parse", "main").stdout.strip(), old_main)
        non_ff = self.h.run("open", "feat-w")
        self.assert_fail(non_ff)
        self.assertIn("[base update]", non_ff.stderr)
        self.assertIn("not a fast-forward", non_ff.stderr)
        self.assertIn("open never force-pushes", non_ff.stderr)
        self.assertIn("atomic", non_ff.stderr)
        self.assertFalse(os.path.exists(self.h.remote_wt("feat-w")))
        self.assertEqual(self.h.ref_sha("refs/heads/main", cwd=git_dir, remote=True), oob)
        self.assertEqual(self.h.ref_sha("refs/remotes/origin/main", cwd=git_dir, remote=True), old_main)
        # L2: --from refs/heads/foo/bar records the full branch name as base (fresh repo key)
        self.h.git("checkout", "-q", "-b", "topic/l2")
        self.h.write_env({"REMOTREE_MACHINES": "dev-1=owner@dev-1.example.invalid", "REMOTREE_REPO_NAME": "l2key"})
        l2 = self.h.run("open", "feat-from-ref", "--from", "refs/heads/topic/l2")
        self.assert_ok(l2)
        self.assertIn("base: topic/l2", l2.stdout)
        l2_git_dir = os.path.join(self.h.remote_home, ".remotree", "l2key.git")
        self.assertEqual(self.h.remote_git(l2_git_dir, "config", "--get", "remotree.base").stdout.strip(), "topic/l2")
        self.assertTrue(os.path.isdir(os.path.join(self.h.remote_home, ".remotree", "worktrees", "l2key", "feat-from-ref")))
        # a symlinked bare-repo path is refused before any clobber
        outside = os.path.join(self.h.tmp, "outside")
        os.makedirs(outside, exist_ok=True)
        with open(os.path.join(outside, "keep.txt"), "w", encoding="utf-8") as handle:
            handle.write("outside\n")
        self.h.write_env({"REMOTREE_MACHINES": "dev-1=owner@dev-1.example.invalid", "REMOTREE_REPO_NAME": "linked"})
        os.symlink(outside, os.path.join(self.h.remote_home, ".remotree", "linked.git"))
        linked = self.h.run("open", "feat-x", "--from", "main")
        self.assert_fail(linked)
        self.assertIn("symlink", linked.stderr)
        self.assertEqual(read_text(os.path.join(outside, "keep.txt")), "outside\n")

    def test_open_attaches_existing_branch_and_works_from_linked_worktree(self):
        self.open_ws("feat-x")
        wt = self.h.remote_wt("feat-x")
        remote_tip = self.h.remote_commit(wt)
        git_dir = self.h.remote_git_dir()
        cleaned = self.h.run("cleanup", "feat-x", "-m", "dev-1", "--apply")
        self.assert_ok(cleaned)
        self.assertFalse(os.path.exists(wt))
        self.assertEqual(self.h.ref_sha("refs/heads/feat-x", cwd=git_dir, remote=True), remote_tip)
        # branch already exists in the bare repo: attach it without resetting or forcing
        again = self.h.run("open", "feat-x", "--from", "main")
        self.assert_ok(again)
        self.assertIn("(attached", again.stdout)
        self.assertEqual(self.h.ref_sha("refs/heads/feat-x", cwd=git_dir, remote=True), remote_tip)
        self.assertEqual(self.h.remote_git(wt, "rev-parse", "HEAD").stdout.strip(), remote_tip)
        self.assertEqual(self.h.remote_git(wt, "status", "--porcelain").stdout.strip(), "")
        # linked worktree: main repo .env and shared state; current branch is the default workspace
        linked = os.path.join(self.h.tmp, "demo-side")
        self.h.git("worktree", "add", "-q", linked, "-b", "side")
        side = self.h.run("open", "--from", "main", cwd=linked)
        self.assert_ok(side)
        self.assertIn("branch: side", side.stdout)
        state = json.loads(read_text(self.h.state_file()))
        self.assertEqual((state["branch"], state["machine"]), ("side", "dev-1"))
        self.assertTrue(os.path.isdir(self.h.remote_wt("side")))
        self.h.clear_ssh_log()
        closed = self.h.run("close", cwd=linked)
        self.assert_ok(closed)
        self.assertFalse(os.path.exists(self.h.state_file()))
        self.assertEqual(self.h.ssh_calls(), [])
        self.assertTrue(os.path.isdir(self.h.remote_wt("side")))


    def test_unmanaged_bare_repo_is_refused_by_open_status_and_cleanup(self):
        git_dir = self.h.remote_git_dir()
        os.makedirs(os.path.dirname(git_dir), exist_ok=True)
        self.h.remote_git(self.h.remote_home, "init", "--bare", "-q", git_dir)
        status = self.h.run("status", "--json")
        self.assert_ok(status)
        doc = json.loads(status.stdout)
        self.assertTrue(doc["remote"]["repo"]["exists"] and doc["remote"]["repo"]["bare"])
        self.assertFalse(doc["remote"]["repo"]["managed"])
        self.assertTrue(any("not managed" in w for w in doc["warnings"]))
        opened = self.h.run("open", "feat-x", "--from", "main")
        self.assert_fail(opened)
        self.assertIn("[repo]", opened.stderr)
        self.assertIn("did not create", opened.stderr)
        self.assertIn("remotree.managed", opened.stderr)
        self.assertFalse(os.path.exists(self.h.remote_wt("feat-x")))
        self.assertFalse(os.path.exists(self.h.state_file()))
        self.assertEqual(self.h.remote_git(git_dir, "for-each-ref").stdout.strip(), "")
        cleanup = self.h.run("cleanup", "-m", "dev-1", "--apply", "--remove-repo")
        self.assert_fail(cleanup)
        self.assertIn("blockers:", cleanup.stdout)
        self.assertIn("not managed by remotree", cleanup.stdout)
        self.assertTrue(os.path.isdir(git_dir))
        ran = self.h.run("run", "feat-x", "--", "echo", "hi")
        self.assert_fail(ran)
        self.assertIn("not managed by remotree", ran.stdout)


class TestEnter(RemotreeTest):
    def test_enter_modes_attach_and_agent(self):
        self.h.add_env(REMOTREE_AGENT="claude --model x")
        self.open_ws("feat-x")
        self.assert_ok(self.h.run("setup", "--apply"))
        session = "remotree-demo-dev-1-feat-x"
        first = self.h.run("enter")
        self.assert_ok(first)
        self.assertIn("session: %s (created)" % session, first.stdout)
        self.assertIn("attach: ssh -t dev-1 'tmux attach -t =%s'" % session, first.stdout)
        sessions = self.h.tmux_sessions()
        self.assertEqual(sessions[session]["command"], "exec bash -lc 'claude --model x'")
        self.assertEqual(os.path.realpath(sessions[session]["cwd"]), os.path.realpath(self.h.remote_wt("feat-x")))
        # a TTY attaches with ssh -t to the exact session instead of printing and exiting
        rc, output = self.h.run_tty("enter")
        self.assertEqual(rc, 0, output)
        self.assertIn("attaching to tmux session %s" % session, output)
        attaches = [call for call in self.h.ssh_calls() if call.get("kind") == "attach"]
        self.assertEqual(len(attaches), 1)
        self.assertTrue(attaches[0]["tty"])
        self.assertEqual(attaches[0]["target"], "dev-1")
        self.assertIn("tmux attach -t =%s" % session, attaches[0]["command"])
        # --shell and --agent choose the session command; a forgotten session can be recreated
        self.h.forget_tmux_session(session)
        shell = self.h.run("enter", "--print", "--shell")
        self.assert_ok(shell)
        self.assertEqual(self.h.tmux_sessions()[session]["command"], "exec bash -l")
        self.h.forget_tmux_session(session)
        override = self.h.run("enter", "--print", "--agent", "codex --foo")
        self.assert_ok(override)
        self.assertEqual(self.h.tmux_sessions()[session]["command"], "exec bash -lc 'codex --foo'")
        for info in self.h.tmux_sessions().values():
            self.assertNotIn("dangerously-skip-permissions", info["command"] or "")
        # without a ready alias, the printed command still uses the alias name and points to setup --apply;
        # the raw address is never printed
        clean_home = os.path.join(self.h.tmp, "clean-home")
        os.makedirs(clean_home, exist_ok=True)
        no_alias = self.h.run("enter", "--print", env={"HOME": clean_home})
        self.assert_ok(no_alias)
        self.assertIn("attach: ssh -t dev-1 'tmux attach -t =%s'" % session, no_alias.stdout)
        self.assertIn("setup --apply", no_alias.stdout)
        self.assertNotIn("owner@dev-1.example.invalid", no_alias.stdout + no_alias.stderr)
        conflict = self.h.run("enter", "--shell", "--agent", "x")
        self.assertEqual(conflict.returncode, 2)
        self.assertIn("either --shell or --agent", conflict.stderr)

    def test_enter_errors_and_tmux_optional(self):
        no_active = self.h.run("enter")
        self.assertEqual(no_active.returncode, 2)
        self.assertIn("no active workspace", no_active.stderr)
        no_ws = self.h.run("enter", "feat-x")
        self.assert_fail(no_ws)
        self.assertIn("[workspace]", no_ws.stderr)
        self.assertIn("remotree open feat-x", no_ws.stderr)
        self.open_ws("feat-x")
        # tmux is optional for everything except enter: build a PATH with no tmux binary
        no_tmux_bin = os.path.join(self.h.tmp, "bin-no-tmux")
        os.makedirs(no_tmux_bin, exist_ok=True)
        write_wrapper(no_tmux_bin, "ssh", os.path.join(TESTS_DIR, "fake_ssh.py"), sys.executable)
        for tool in ("git", "df", "bash"):
            located = shutil.which(tool)
            self.assertIsNotNone(located, "test host needs %s" % tool)
            os.symlink(located, os.path.join(no_tmux_bin, tool))
        env = {"PATH": no_tmux_bin}
        missing = self.h.run("enter", env=env)
        self.assert_fail(missing)
        self.assertIn("[tmux]", missing.stderr)
        self.assertIn("remotree run", missing.stderr)
        ran = self.h.run("run", "--", "bash", "-c", "echo no-tmux-ok", env=env)
        self.assert_ok(ran)
        self.assertIn("no-tmux-ok", ran.stdout)


class TestRun(RemotreeTest):
    def test_run_protocol(self):
        self.open_ws("feat-x")
        wt_real = os.path.realpath(self.h.remote_wt("feat-x"))
        quoted = self.h.run("run", "--", "bash", "-c", 'printf "<%s>\\n" "$@"', "_",
                            "a b", "c'd", "$HOME", "; echo PWNED", "", env={"REMOTREE_MIN_FREE_GB": "999999999"})
        self.assert_ok(quoted)
        self.assertIn("warning: [disk]", quoted.stdout)
        output_lines = [line for line in quoted.stdout.splitlines() if not line.startswith("remotree: warning")]
        self.assertEqual(output_lines, ["<a b>", "<c'd>", "<$HOME>", "<; echo PWNED>", "<>"])
        self.assertIn("machine: dev-1 (source: active)", quoted.stderr)
        # cwd is the worktree; combined output streams; the remote exit code is propagated
        combined = self.h.run("run", "--", "bash", "-c", "pwd; echo out; echo err >&2; exit 42")
        self.assertEqual(combined.returncode, 42)
        lines = combined.stdout.splitlines()
        self.assertEqual(os.path.realpath(lines[0]), wt_real)
        self.assertIn("out", lines)
        self.assertIn("err", lines)
        missing = self.h.run("run", "feat-none", "--", "echo", "hi")
        self.assert_fail(missing)
        self.assertIn("no remote worktree", missing.stdout)
        self.assertIn("next: run `remotree open feat-none`", missing.stdout)
        self.assertNotIn("\nhi\n", missing.stdout)
        started = time.monotonic()
        timed = self.h.run("run", "--timeout", "0.4", "--", "bash", "-c", "echo started; sleep 3")
        elapsed = time.monotonic() - started
        self.assert_fail(timed)
        self.assertLess(elapsed, 2.5)
        self.assertIn("started", timed.stdout)
        self.assertIn("timed out", timed.stderr)
        self.assertIn("next:", timed.stderr)
        # an explicit branch works without an active workspace
        self.assert_ok(self.h.run("close"))
        explicit = self.h.run("run", "feat-x", "--", "bash", "-c", "echo explicit-ok")
        self.assert_ok(explicit)
        self.assertIn("explicit-ok", explicit.stdout)
        self.assertIn("(source: default)", explicit.stderr)
        # L10: Ctrl-C kills the local ssh process group and exits 130 with a note that remote work may continue
        proc = subprocess.Popen([sys.executable, "-S", "-B", REMOTREE_PY, "run", "feat-x", "--", "bash", "-c", "echo started; sleep 5"],
                                cwd=self.h.main, env=self.h.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
        ready, _, _ = select.select([proc.stdout], [], [], 10)
        self.assertTrue(ready, "run did not start before SIGINT")
        first_line = proc.stdout.readline()
        self.assertIn("started", first_line)
        interrupted_at = time.monotonic()
        proc.send_signal(signal.SIGINT)
        rest, err = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 130, "stdout=%r stderr=%r" % (rest, err))
        self.assertLess(time.monotonic() - interrupted_at, 5.0)
        self.assertIn("killed the local ssh process group", err)
        self.assertIn("may still be running", err)
        # HIGH2: a plain non-worktree directory is refused (and untouched), like enter
        plain = os.path.join(self.h.remote_home, ".remotree", "worktrees", "demo", "plain")
        os.makedirs(plain, exist_ok=True)
        marker = os.path.join(plain, "marker.txt")
        with open(marker, "w", encoding="utf-8") as handle:
            handle.write("keep\n")
        plain_run = self.h.run("run", "plain", "--", "bash", "-c", "echo RAN-PLAIN")
        self.assert_fail(plain_run)
        self.assertIn("no remote worktree", plain_run.stdout)
        self.assertNotIn("RAN-PLAIN", plain_run.stdout)
        self.assertEqual(read_text(marker), "keep\n")
        # HIGH2: a symlinked worktree path is refused by run (path/symlink guard)
        real_wt = self.h.remote_wt("feat-x")
        moved = os.path.join(self.h.tmp, "moved-wt")
        shutil.move(real_wt, moved)
        os.symlink(moved, real_wt)
        sym_run = self.h.run("run", "feat-x", "--", "bash", "-c", "echo RAN-SYMLINK")
        self.assert_fail(sym_run)
        self.assertIn("symlink", sym_run.stdout + sym_run.stderr)
        self.assertNotIn("RAN-SYMLINK", sym_run.stdout)


class TestSend(RemotreeTest):
    def test_send_protocol(self):
        no_active = self.h.run("send")
        self.assertEqual(no_active.returncode, 2)
        self.assertIn("no active workspace", no_active.stderr)
        self.assertEqual(self.h.ssh_calls(), [])
        self.open_ws("feat-x")
        git_dir = self.h.remote_git_dir()
        wt = self.h.remote_wt("feat-x")
        bad_ref = self.h.run("send", "--ref", "no-such-ref")
        self.assert_fail(bad_ref)
        self.assertIn("[local ref]", bad_ref.stderr)
        c1 = self.h.local_commit("feat-x", name="local.txt", content="one\n")
        # dirty remote worktree: refused before any push
        with open(os.path.join(wt, "dirty.txt"), "w", encoding="utf-8") as handle:
            handle.write("uncommitted\n")
        dirty = self.h.run("send")
        self.assert_fail(dirty)
        self.assertIn("[send]", dirty.stderr)
        self.assertIn("dirty", dirty.stderr)
        self.assertIn("nothing was pushed", dirty.stderr)
        self.assertIsNone(self.h.ref_sha("refs/remotes/origin/feat-x", cwd=git_dir, remote=True))
        os.unlink(os.path.join(wt, "dirty.txt"))
        # merge in progress: also refused before any push
        wt_git_dir = self.h.remote_git(wt, "rev-parse", "--git-dir").stdout.strip()
        if not os.path.isabs(wt_git_dir):
            wt_git_dir = os.path.join(wt, wt_git_dir)
        with open(os.path.join(wt_git_dir, "MERGE_HEAD"), "w", encoding="utf-8") as handle:
            handle.write(self.h.git("rev-parse", "main").stdout.strip() + "\n")
        in_progress = self.h.run("send")
        self.assert_fail(in_progress)
        self.assertIn("in progress (merge)", in_progress.stderr)
        self.assertIsNone(self.h.ref_sha("refs/remotes/origin/feat-x", cwd=git_dir, remote=True))
        os.unlink(os.path.join(wt_git_dir, "MERGE_HEAD"))
        # push to refs/remotes/origin/<branch>, then fast-forward the worktree
        sent = self.h.run("send", "--ref", "feat-x")
        self.assert_ok(sent)
        self.assertIn("pushed: %s -> refs/remotes/origin/feat-x" % c1[:7], sent.stdout)
        self.assertIn("(fast-forwarded)", sent.stdout)
        self.assertEqual(self.h.ref_sha("refs/remotes/origin/feat-x", cwd=git_dir, remote=True), c1)
        self.assertEqual(self.h.ref_sha("refs/heads/feat-x", cwd=git_dir, remote=True), c1)
        self.assertEqual(self.h.remote_git(wt, "rev-parse", "HEAD").stdout.strip(), c1)
        self.assertTrue(os.path.exists(os.path.join(wt, "local.txt")))
        self.assertEqual(self.h.remote_git(wt, "status", "--porcelain").stdout.strip(), "")
        refs = self.h.remote_git(git_dir, "for-each-ref", "--format=%(refname)").stdout.split()
        self.assertEqual(sorted(refs), ["refs/heads/feat-x", "refs/heads/main",
                                        "refs/remotes/origin/feat-x", "refs/remotes/origin/main"])
        up_to_date = self.h.run("send")
        self.assert_ok(up_to_date)
        self.assertIn("already up to date", up_to_date.stdout)
        # remote commit C2 vs local commit C4: push is a fast-forward, merge --ff-only stops; both SHAs reported
        c2 = self.h.remote_commit(wt, name="remote.txt", content="remote\n")
        c4 = self.h.local_commit("feat-x", name="second.txt", content="local2\n")
        diverged = self.h.run("send")
        self.assert_fail(diverged)
        text = diverged.stdout + diverged.stderr
        self.assertIn("[send]", text)
        self.assertIn(c2[:7], text)
        self.assertIn(c4[:7], text)
        self.assertIn("could not fast-forward", text)
        self.assertIn("worktree was not changed", text)
        self.assertIn("remotree bring", text)
        self.assertEqual(self.h.remote_git(wt, "rev-parse", "HEAD").stdout.strip(), c2)
        self.assertEqual(self.h.ref_sha("refs/heads/feat-x", cwd=git_dir, remote=True), c2)
        self.assertEqual(self.h.ref_sha("refs/remotes/origin/feat-x", cwd=git_dir, remote=True), c4)
        # rewrite the local tip so the push itself is a non-fast-forward: rejected, never forced
        with open(os.path.join(self.h.main, "second.txt"), "w", encoding="utf-8") as handle:
            handle.write("rewritten\n")
        self.h.git("add", "second.txt")
        self.h.git("commit", "-q", "--amend", "--no-edit")
        c5 = self.h.git("rev-parse", "HEAD").stdout.strip()
        self.assertNotEqual(c5, c4)
        rejected = self.h.run("send")
        self.assert_fail(rejected)
        text2 = rejected.stdout + rejected.stderr
        self.assertIn("not a fast-forward", text2)
        self.assertIn("remotree bring", text2)
        self.assertIn("nothing was forced", text2)
        self.assertEqual(self.h.ref_sha("refs/remotes/origin/feat-x", cwd=git_dir, remote=True), c4)
        self.assertEqual(self.h.remote_git(wt, "rev-parse", "HEAD").stdout.strip(), c2)
        self.assertEqual(self.h.git("rev-parse", "feat-x").stdout.strip(), c5)
        # L8: a push rejected by a remote hook is reported as a remote rejection, not as a non-fast-forward.
        # Move local feat-x back onto c4 so the push is a fast-forward and only the hook can reject it.
        hook = os.path.join(git_dir, "hooks", "pre-receive")
        with open(hook, "w", encoding="utf-8") as handle:
            handle.write("#!/bin/sh\necho 'policy says no' >&2\nexit 1\n")
        os.chmod(hook, 0o755)
        self.h.git("checkout", "-q", "feat-x")
        self.h.git("reset", "-q", "--hard", c4)
        with open(os.path.join(self.h.main, "third.txt"), "w", encoding="utf-8") as handle:
            handle.write("hook test\n")
        self.h.git("add", "third.txt")
        self.h.git("commit", "-q", "-m", "hook test")
        c6 = self.h.git("rev-parse", "HEAD").stdout.strip()
        hook_rejected = self.h.run("send")
        self.assert_fail(hook_rejected)
        text3 = hook_rejected.stdout + hook_rejected.stderr
        self.assertIn("[send]", text3)
        self.assertNotIn("not a fast-forward", text3)
        self.assertIn("pre-receive hook declined", text3)
        self.assertIn("nothing was forced", text3)
        self.assertEqual(self.h.ref_sha("refs/remotes/origin/feat-x", cwd=git_dir, remote=True), c4)
        self.assertEqual(self.h.remote_git(wt, "rev-parse", "HEAD").stdout.strip(), c2)
        self.assertEqual(self.h.git("rev-parse", "feat-x").stdout.strip(), c6)
        # M1: a broken worktree (.git pointer) is reported as broken, never as a divergence; cleanup blocks
        with open(os.path.join(wt, ".git"), "w", encoding="utf-8") as handle:
            handle.write("gitdir: /nonexistent/remotree-broken-worktree\n")
        broken = self.h.run("send")
        self.assert_fail(broken)
        text4 = broken.stdout + broken.stderr
        self.assertIn("broken", text4)
        self.assertNotIn("diverged", text4)
        self.assertNotIn("could not fast-forward", text4)
        self.assertEqual(self.h.ref_sha("refs/remotes/origin/feat-x", cwd=git_dir, remote=True), c4)
        self.assertTrue(os.path.isdir(wt))
        cleanup_broken = self.h.run("cleanup", "-m", "dev-1", "--apply")
        self.assert_fail(cleanup_broken)
        self.assertIn("blockers:", cleanup_broken.stdout)
        self.assertIn("broken", cleanup_broken.stdout)
        self.assertTrue(os.path.isdir(wt))
        self.assertTrue(os.path.exists(self.h.state_file()))


class TestBring(RemotreeTest):
    def test_bring_refs_only_non_ff_and_missing(self):
        self.open_ws("feat-x")
        wt = self.h.remote_wt("feat-x")
        remote_tip = self.h.remote_commit(wt, name="remote.txt", content="one\n")
        # L1: a tag on the remote commit must not be auto-followed by bring
        self.h.remote_git(self.h.remote_git_dir(), "tag", "smoke-tag", remote_tip)
        main_before = self.h.git("rev-parse", "main").stdout.strip()
        result = self.h.run("bring")
        self.assert_ok(result)
        self.assertIn("review ref: refs/remotes/remotree/dev-1/feat-x", result.stdout)
        self.assertIn("old: (none)", result.stdout)
        self.assertIn("new: %s" % remote_tip, result.stdout)
        self.assertIn("status: created", result.stdout)
        self.assertEqual(self.h.ref_sha("refs/remotes/remotree/dev-1/feat-x"), remote_tip)
        self.assertFalse(self.h.local_branch_exists("feat-x"))
        self.assertIsNone(self.h.ref_sha("refs/tags/smoke-tag"), "bring must not fetch remote tags")
        self.assertEqual(self.h.git("rev-parse", "main").stdout.strip(), main_before)
        self.assertEqual(self.h.git("status", "--porcelain").stdout.strip(), "")
        again = self.h.run("bring")
        self.assert_ok(again)
        self.assertIn("status: up to date", again.stdout)
        # explicit branch works without an active workspace; a rewritten remote branch needs
        # a non-fast-forward update, which is refused and leaves the review ref untouched
        self.assert_ok(self.h.run("close"))
        base = self.h.ref_sha("refs/heads/main", cwd=self.h.remote_git_dir(), remote=True)
        self.h.remote_git(wt, "reset", "--hard", base)
        rewritten = self.h.remote_commit(wt, name="other.txt", content="two\n")
        self.assertNotEqual(rewritten, remote_tip)
        rejected = self.h.run("bring", "feat-x")
        self.assert_fail(rejected)
        self.assertIn("[bring]", rejected.stderr)
        self.assertIn("non-fast-forward", rejected.stderr)
        self.assertIn("never force-fetches", rejected.stderr)
        self.assertEqual(self.h.ref_sha("refs/remotes/remotree/dev-1/feat-x"), remote_tip)
        self.assertFalse(self.h.local_branch_exists("feat-x"))
        self.assertEqual(self.h.git("rev-parse", "main").stdout.strip(), base)
        missing = self.h.run("bring", "no-such-branch")
        self.assert_fail(missing)
        self.assertIn("[bring]", missing.stderr)
        self.assertIn("does not exist", missing.stderr)
        self.assertIsNone(self.h.ref_sha("refs/remotes/remotree/dev-1/no-such-branch"))


class TestClose(RemotreeTest):
    def test_close_stop_online_and_offline(self):
        self.open_ws("feat-x")
        self.assert_ok(self.h.run("enter", "feat-x"))
        session = "remotree-demo-dev-1-feat-x"
        self.h.put_tmux_session("remotree-demo-dev-1-feat-other", cwd=None, command="x")
        self.h.put_tmux_session("unrelated-session", cwd=None, command="x")
        closed = self.h.run("close", "--stop")
        self.assert_ok(closed)
        self.assertIn("stop: killed tmux session %s" % session, closed.stdout)
        self.assertFalse(os.path.exists(self.h.state_file()))
        sessions = self.h.tmux_sessions()
        self.assertNotIn(session, sessions)
        self.assertIn("remotree-demo-dev-1-feat-other", sessions)
        self.assertIn("unrelated-session", sessions)
        self.assertTrue(os.path.isdir(self.h.remote_wt("feat-x")))
        self.assertTrue(os.path.exists(self.h.remote_git_dir()))
        # idempotent; no ssh call when nothing is active
        self.h.clear_ssh_log()
        again = self.h.run("close", "--stop")
        self.assert_ok(again)
        self.assertIn("nothing active", again.stdout)
        self.assertEqual(self.h.ssh_calls(), [])
        # offline close --stop still clears local state and succeeds, clearly reporting the dead session
        self.open_ws("feat-x")
        offline = self.h.run("close", "--stop", env={"FAKE_UNREACHABLE": "dev-1"})
        self.assert_ok(offline)
        self.assertIn("warning:", offline.stdout)
        self.assertIn("cleared local state only", offline.stdout)
        self.assertFalse(os.path.exists(self.h.state_file()))
        self.assertTrue(os.path.isdir(self.h.remote_wt("feat-x")))


class TestCloseUnlinkFailure(RemotreeTest):
    def test_close_reports_state_unlink_failure(self):
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root can unlink inside a read-only directory")
        self.open_ws("feat-x")
        state_dir = os.path.dirname(self.h.state_file())
        # normal state, but the state directory cannot be written: close must fail, not claim success
        os.chmod(state_dir, 0o500)
        try:
            failed = self.h.run("close")
            self.assert_fail(failed)
            self.assertIn("could not remove active state", failed.stderr)
            self.assertTrue(os.path.exists(self.h.state_file()))
        finally:
            os.chmod(state_dir, 0o700)
        # unreadable state that also cannot be unlinked: report the failure and return 1
        with open(self.h.state_file(), "w", encoding="utf-8") as handle:
            handle.write("{not valid json")
        os.chmod(state_dir, 0o500)
        try:
            corrupt = self.h.run("close")
            self.assert_fail(corrupt)
            self.assertIn("could NOT be removed", corrupt.stdout)
            self.assertTrue(os.path.exists(self.h.state_file()))
        finally:
            os.chmod(state_dir, 0o700)
        recovered = self.h.run("close")
        self.assert_ok(recovered)
        self.assertIn("unreadable and was removed", recovered.stdout)
        self.assertFalse(os.path.exists(self.h.state_file()))
        self.assertTrue(os.path.isdir(self.h.remote_wt("feat-x")))


class TestCleanup(RemotreeTest):
    def test_cleanup_preview_dirty_discard_and_branch_scope(self):
        for branch in ("feat-x", "feat-y"):
            self.open_ws(branch)
        git_dir = self.h.remote_git_dir()
        wt_x = self.h.remote_wt("feat-x")
        wt_y = self.h.remote_wt("feat-y")
        self.h.put_tmux_session("remotree-demo-dev-1-feat-x", cwd=wt_x, command="exec bash -l")
        self.h.put_tmux_session("remotree-demo-dev-1-feat-y", cwd=wt_y, command="exec bash -l")
        self.h.put_tmux_session("remotree-other-dev-1-z", cwd=None, command="x")
        self.h.put_tmux_session("unrelated-session", cwd=None, command="x")
        with open(os.path.join(wt_y, "dirty.txt"), "w", encoding="utf-8") as handle:
            handle.write("uncommitted\n")
        preview = self.h.run("cleanup", "-m", "dev-1")
        self.assert_fail(preview)
        self.assertIn("blockers:", preview.stdout)
        self.assertIn("dirty", preview.stdout)
        self.assertIn("nothing was removed", preview.stdout)
        self.assertTrue(os.path.isdir(wt_x) and os.path.isdir(wt_y))
        self.assertEqual(len(self.h.tmux_sessions()), 4)
        self.assertTrue(os.path.exists(self.h.state_file()))
        no_apply = self.h.run("cleanup", "-m", "dev-1", "--apply")
        self.assert_fail(no_apply)
        self.assertTrue(os.path.isdir(wt_x) and os.path.isdir(wt_y))
        self.assertEqual(len(self.h.tmux_sessions()), 4)
        discard_preview = self.h.run("cleanup", "-m", "dev-1", "--discard-dirty")
        self.assert_ok(discard_preview)
        self.assertIn("force-remove dirty worktree", discard_preview.stdout)
        self.assertIn("uncommitted work is lost", discard_preview.stdout)
        self.assertTrue(os.path.isdir(wt_x) and os.path.isdir(wt_y))
        self.assertEqual(len(self.h.tmux_sessions()), 4)
        # one workspace only: the active workspace (feat-y) and its state are kept
        first = self.h.run("cleanup", "feat-x", "--apply")
        self.assert_ok(first)
        self.assertFalse(os.path.exists(wt_x))
        self.assertTrue(os.path.isdir(wt_y))
        self.assertNotIn("remotree-demo-dev-1-feat-x", self.h.tmux_sessions())
        self.assertIn("remotree-demo-dev-1-feat-y", self.h.tmux_sessions())
        self.assertIn("remotree-other-dev-1-z", self.h.tmux_sessions())
        self.assertIn("unrelated-session", self.h.tmux_sessions())
        self.assertTrue(os.path.exists(self.h.state_file()))
        self.assertEqual(self.h.ref_sha("refs/heads/feat-x", cwd=git_dir, remote=True),
                         self.h.git("rev-parse", "main").stdout.strip())
        # all worktrees on the machine with --discard-dirty: sessions and state for this repo only
        applied = self.h.run("cleanup", "-m", "dev-1", "--discard-dirty", "--apply")
        self.assert_ok(applied)
        self.assertIn("cleaned: machine=dev-1 repo=demo", applied.stdout)
        self.assertIn("removed worktree: ~/.remotree/worktrees/demo/feat-y (branch feat-y)", applied.stdout)
        self.assertIn("discarded: uncommitted work", applied.stdout)
        self.assertFalse(os.path.exists(wt_y))
        self.assertEqual(set(self.h.tmux_sessions()), {"remotree-other-dev-1-z", "unrelated-session"})
        self.assertFalse(os.path.exists(self.h.state_file()))
        self.assertTrue(os.path.isdir(git_dir))
        for branch in ("feat-x", "feat-y"):
            self.assertEqual(self.h.ref_sha("refs/heads/" + branch, cwd=git_dir, remote=True),
                             self.h.git("rev-parse", "main").stdout.strip())
        self.assertFalse(os.path.exists(os.path.join(self.h.remote_home, ".remotree", "worktrees")))
        noop = self.h.run("cleanup", "-m", "dev-1", "--apply")
        self.assert_ok(noop)
        self.assertIn("nothing to remove", noop.stdout)
        self.assertIn("no active state", noop.stdout)

    def test_cleanup_blocks_ignored_files_and_prunes_nested_parents(self):
        self.open_ws("feat/nested")
        wt = self.h.remote_wt("feat/nested")
        with open(os.path.join(wt, ".env"), "w", encoding="utf-8") as handle:
            handle.write("LOCAL_SECRET=value\n")
        # normal porcelain is clean, but the ignored file must block cleanup preview and apply
        self.assertEqual(self.h.remote_git(wt, "status", "--porcelain").stdout.strip(), "")
        preview = self.h.run("cleanup", "-m", "dev-1")
        self.assert_fail(preview)
        self.assertIn("blockers:", preview.stdout)
        self.assertIn("ignored", preview.stdout)
        self.assertIn("1 ignored entries", preview.stdout)
        self.assertTrue(os.path.isdir(wt))
        self.assertTrue(os.path.exists(self.h.state_file()))
        no_apply = self.h.run("cleanup", "-m", "dev-1", "--apply")
        self.assert_fail(no_apply)
        self.assertTrue(os.path.isdir(wt))
        discard_preview = self.h.run("cleanup", "-m", "dev-1", "--discard-dirty")
        self.assert_ok(discard_preview)
        self.assertIn("force-remove dirty worktree", discard_preview.stdout)
        self.assertIn("ignored work is lost", discard_preview.stdout)
        self.assertIn("1 ignored entries", discard_preview.stdout)
        self.assertTrue(os.path.isdir(wt))
        applied = self.h.run("cleanup", "-m", "dev-1", "--discard-dirty", "--apply")
        self.assert_ok(applied)
        self.assertIn("removed worktree: ~/.remotree/worktrees/demo/feat/nested (branch feat/nested)", applied.stdout)
        self.assertIn("discarded: 1 ignored entries", applied.stdout)
        self.assertFalse(os.path.exists(wt))
        self.assertFalse(os.path.exists(os.path.join(self.h.remote_home, ".remotree", "worktrees", "demo", "feat")),
                         "empty nested branch parent dir must be pruned")
        self.assertFalse(os.path.exists(os.path.join(self.h.remote_home, ".remotree", "worktrees")))
        self.assertFalse(os.path.exists(self.h.state_file()))
        self.assertTrue(os.path.isdir(self.h.remote_git_dir()))
        self.assertEqual(self.h.ref_sha("refs/heads/feat/nested", cwd=self.h.remote_git_dir(), remote=True),
                         self.h.git("rev-parse", "main").stdout.strip())

    def test_cleanup_remove_repo_owns_only_its_root_paths(self):
        self.open_ws("feat-x")
        root = os.path.join(self.h.remote_home, ".remotree")
        other = os.path.join(root, "other.git")
        os.makedirs(other, exist_ok=True)
        with open(os.path.join(other, "keep.txt"), "w", encoding="utf-8") as handle:
            handle.write("other project\n")
        outside = os.path.join(self.h.remote_home, "keep-outside.txt")
        with open(outside, "w", encoding="utf-8") as handle:
            handle.write("outside root\n")
        result = self.h.run("cleanup", "-m", "dev-1", "--apply", "--remove-repo")
        self.assert_ok(result)
        self.assertIn("removed bare repo: ~/.remotree/demo.git", result.stdout)
        self.assertFalse(os.path.exists(self.h.remote_git_dir()))
        self.assertFalse(os.path.exists(self.h.remote_wt("feat-x")))
        self.assertFalse(os.path.exists(self.h.state_file()))
        self.assertEqual(read_text(os.path.join(other, "keep.txt")), "other project\n")
        self.assertEqual(read_text(outside), "outside root\n")
        again = self.h.run("cleanup", "-m", "dev-1", "--apply", "--remove-repo")
        self.assert_ok(again)
        self.assertIn("bare repo already absent", again.stdout)
        self.assertTrue(os.path.isdir(other))

    def test_cleanup_refuses_symlinked_repo_and_locked_worktree(self):
        root = os.path.join(self.h.remote_home, ".remotree")
        os.makedirs(root, exist_ok=True)
        outside = os.path.join(self.h.tmp, "precious")
        os.makedirs(outside, exist_ok=True)
        with open(os.path.join(outside, "keep.txt"), "w", encoding="utf-8") as handle:
            handle.write("precious\n")
        os.symlink(outside, os.path.join(root, "demo.git"))
        result = self.h.run("cleanup", "-m", "dev-1", "--apply", "--remove-repo")
        self.assert_fail(result)
        self.assertIn("blockers:", result.stdout)
        self.assertIn("symlink", result.stdout)
        self.assertEqual(read_text(os.path.join(outside, "keep.txt")), "precious\n")
        os.unlink(os.path.join(root, "demo.git"))
        # a locked worktree is always a blocker, even with --discard-dirty
        self.open_ws("feat-x")
        wt = self.h.remote_wt("feat-x")
        self.h.remote_git(self.h.remote_git_dir(), "worktree", "lock", wt)
        blocked = self.h.run("cleanup", "-m", "dev-1", "--discard-dirty", "--apply")
        self.assert_fail(blocked)
        self.assertIn("locked", blocked.stdout)
        self.assertTrue(os.path.isdir(wt))
        self.h.remote_git(self.h.remote_git_dir(), "worktree", "unlock", wt)
        unlocked = self.h.run("cleanup", "-m", "dev-1", "--apply")
        self.assert_ok(unlocked)
        self.assertFalse(os.path.exists(wt))

    def test_cleanup_never_auto_selects_and_unreachable_is_a_blocker(self):
        no_machine = self.h.run("cleanup")
        self.assertEqual(no_machine.returncode, 2)
        self.assertIn("[cleanup]", no_machine.stderr)
        self.assertIn("-m", no_machine.stderr)
        self.assertIn("never auto-selects", no_machine.stderr)
        self.assertEqual(self.h.ssh_calls(), [])
        bad_combo = self.h.run("cleanup", "feat-x", "-m", "dev-1", "--remove-repo", "--apply")
        self.assertEqual(bad_combo.returncode, 2)
        self.assertIn("--remove-repo cannot be combined", bad_combo.stderr)
        self.assertEqual(self.h.ssh_calls(), [])
        self.open_ws("feat-x")
        unreachable = self.h.run("cleanup", "-m", "dev-1", "--apply", env={"FAKE_UNREACHABLE": "dev-1"})
        self.assert_fail(unreachable)
        self.assertIn("[ssh]", unreachable.stderr)
        self.assertIn("next:", unreachable.stderr)
        self.assertTrue(os.path.exists(self.h.state_file()))
        self.assertTrue(os.path.isdir(self.h.remote_wt("feat-x")))


class TestStatus(RemotreeTest):
    def test_status_json_human_agent_disk_and_unreachable(self):
        self.open_ws("feat-x")
        session = "remotree-demo-dev-1-feat-x"
        self.h.put_tmux_session(session, cwd=self.h.remote_wt("feat-x"), command="exec bash -l")
        result = self.h.run("status", "--json")
        self.assert_ok(result)
        doc = json.loads(result.stdout)
        for key in ("ok", "command", "version", "repo", "env", "machines", "active", "machine",
                    "selected", "remote", "warnings"):
            self.assertIn(key, doc)
        self.assertTrue(doc["ok"])
        self.assertEqual((doc["command"], doc["version"]), ("status", "0.2.0"))
        self.assertEqual((doc["machine"], doc["selected"]), ("dev-1", "active"))
        self.assertEqual(doc["active"]["branch"], "feat-x")
        self.assertEqual(doc["machines"], [{"id": "dev-1", "default": True, "active": True}])
        remote = doc["remote"]
        self.assertTrue(remote["ssh"] and remote["reachable"])
        self.assertTrue(remote["git"]["ok"] and remote["tmux"]["ok"])
        self.assertEqual(remote["repo"]["base"], "main")
        self.assertTrue(remote["repo"]["exists"] and remote["repo"]["bare"])
        self.assertEqual([w["branch"] for w in remote["worktrees"]], ["feat-x"])
        self.assertTrue(remote["worktrees"][0]["clean"])
        self.assertIn(session, remote["sessions"])
        self.assertIsNone(remote["agent"]["command"])
        self.assertIsNotNone(remote["disk"]["available_gb"])
        self.assertFalse(remote["disk"]["warning"])
        self.assertNotIn("owner@dev-1.example.invalid", result.stdout)
        self.assertNotIn("dev-1.example.invalid", result.stdout)
        human = self.h.run("status")
        self.assert_ok(human)
        for needle in ("remotree status", "active: dev-1 feat-x", "remote:", session):
            self.assertIn(needle, human.stdout)
        self.assertNotIn("dev-1.example.invalid", human.stdout)
        # explicit unreachable machine: one JSON error document, local fields kept, no address
        self.h.write_env("REMOTREE_MACHINES=dev-1=owner@dev-1.example.invalid,dev-2=owner@dev-2.example.invalid\n"
                         "REMOTREE_DEFAULT=dev-1\n")
        down = self.h.run("status", "-m", "dev-2", "--json", env={"FAKE_UNREACHABLE": "dev-2"})
        self.assert_fail(down)
        doc = json.loads(down.stdout)
        self.assertFalse(doc["ok"])
        self.assertEqual((doc["machine"], doc["selected"], doc["gate"]), ("dev-2", "explicit", "ssh"))
        self.assertIn("error", doc)
        self.assertIn("next", doc)
        self.assertEqual(len(doc["machines"]), 2)
        self.assertNotIn("owner@dev-2.example.invalid", down.stdout)
        # agent lookup in the non-login PATH and the disk warning threshold
        warned = self.h.run("status", "--json", env={
            "REMOTREE_AGENT": "bash -c true", "REMOTREE_MIN_FREE_GB": "999999999"})
        self.assert_ok(warned)
        doc = json.loads(warned.stdout)
        self.assertEqual(doc["selected"], "active")
        self.assertEqual(doc["remote"]["agent"]["command"], "bash -c true")
        self.assertEqual(doc["remote"]["agent"]["binary"], "bash")
        self.assertTrue(doc["remote"]["agent"]["ok"])
        self.assertTrue(doc["remote"]["disk"]["warning"])
        self.assertTrue(any("low disk" in w for w in doc["warnings"]))


class TestSymlinkedRemoteHome(RemotreeTest):
    harness_kwargs = {"symlink_remote_home": True}

    def test_symlinked_home_is_canonicalized_for_open_send_run_and_cleanup(self):
        first = self.open_ws("feat-x")
        self.assertNotIn("already checked out", first.stderr)
        again = self.h.run("open", "feat-x")
        self.assert_ok(again)
        self.assertIn("worktree: ~/.remotree/worktrees/demo/feat-x (existing", again.stdout)
        got = self.h.run("run", "--", "bash", "-c", "pwd")
        self.assert_ok(got)
        self.assertEqual(os.path.realpath(got.stdout.strip()), os.path.realpath(self.h.remote_wt("feat-x")))
        c1 = self.h.local_commit("feat-x", name="local.txt", content="one\n")
        sent = self.h.run("send", "--ref", "feat-x")
        self.assert_ok(sent)
        self.assertEqual(self.h.ref_sha("refs/remotes/origin/feat-x", cwd=self.h.remote_git_dir(), remote=True), c1)
        self.assertEqual(self.h.remote_git(self.h.remote_wt("feat-x"), "rev-parse", "HEAD").stdout.strip(), c1)
        status = self.h.run("status", "--json")
        self.assert_ok(status)
        doc = json.loads(status.stdout)
        self.assertEqual([w["branch"] for w in doc["remote"]["worktrees"]], ["feat-x"])
        self.assertTrue(doc["remote"]["repo"]["managed"])
        preview = self.h.run("cleanup", "-m", "dev-1")
        self.assert_ok(preview)
        self.assertIn("remove worktree", preview.stdout)
        applied = self.h.run("cleanup", "-m", "dev-1", "--apply")
        self.assert_ok(applied)
        self.assertFalse(os.path.exists(self.h.remote_wt("feat-x")))
        self.assertTrue(os.path.isdir(self.h.remote_git_dir()))
        self.assertFalse(os.path.exists(self.h.state_file()))


class TestRepoGuards(RemotreeTest):
    def test_privacy_guard_and_no_bytecode(self):
        needles = ["/" + "Users" + "/", "/" + "home" + "/"]
        bad = []
        bytecode = []
        skip_dirs = {".git", "__pycache__", ".pytest_cache"}
        for directory, dirs, files in os.walk(REPO_ROOT):
            dirs[:] = [name for name in dirs if name not in skip_dirs]
            for name in files:
                path = os.path.join(directory, name)
                if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
                    continue  # never read a real .env
                if name.endswith(".pyc") or name.endswith(".pyo"):
                    bytecode.append(path)
                    continue
                try:
                    with open(path, "rb") as handle:
                        raw = handle.read()
                except OSError:
                    continue
                if b"\0" in raw:
                    continue
                text = raw.decode("utf-8", "replace")
                for needle in needles:
                    if needle in text:
                        bad.append((os.path.relpath(path, REPO_ROOT), "home path literal"))
        self.assertEqual(bad, [], "home-path literals found in repo files")
        self.assertEqual(bytecode, [], "bytecode was left in the repo")
        example = read_text(os.path.join(REPO_ROOT, ".env.example"))
        self.assertIn("REMOTREE_MACHINES=dev-1=owner@dev-1.example.invalid", example)
        self.assertIn("REMOTREE_ROOT", example)
        ignored = subprocess.run(["git", "check-ignore", "-q", ".env.example"], cwd=REPO_ROOT)
        self.assertEqual(ignored.returncode, 1, ".env.example must not be gitignored")
        ignored_env = subprocess.run(["git", "check-ignore", "-q", ".env"], cwd=REPO_ROOT)
        self.assertEqual(ignored_env.returncode, 0, ".env must be gitignored")

    def test_transport_timeout_and_missing_ssh_are_distinguished(self):
        import importlib.util
        from unittest import mock
        spec = importlib.util.spec_from_file_location("remotree_under_test", REMOTREE_PY)
        rt = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = rt
        spec.loader.exec_module(rt)
        machine = rt.Machine(id="dev-1", user="owner", host="dev-1.example.invalid")
        # a missing local executable is "not found on PATH"
        with self.assertRaises(rt.RemotreeError) as ctx:
            rt.run_local(["remotree-no-such-local-tool-xyz"])
        self.assertEqual(ctx.exception.gate, "local tools")
        self.assertIn("not found on PATH", ctx.exception.message)
        # a local subprocess timeout propagates as TimeoutExpired, not as a missing tool
        with self.assertRaises(subprocess.TimeoutExpired):
            rt.run_local([sys.executable, "-c", "import time; time.sleep(0.5)"], timeout=0.05)
        with mock.patch.object(rt, "run_local", side_effect=subprocess.TimeoutExpired(["ssh"], 1)):
            with self.assertRaises(rt.RemotreeError) as ctx:
                rt.ssh_exec(machine, "true")
            self.assertEqual(ctx.exception.gate, "ssh")
            self.assertIn("timed out", ctx.exception.message)
            self.assertNotIn("not found", ctx.exception.message)
            values, error = rt.ssh_g("dev-1")
            self.assertIsNone(values)
            self.assertIn("timed out", error)
            results, _ = [], None
            self.assertEqual(rt.machine_target(machine), "owner@dev-1.example.invalid")
        missing = rt.RemotreeError("`ssh` was not found on PATH", hint="install", gate="local tools")
        with mock.patch.object(rt, "run_local", side_effect=missing):
            with self.assertRaises(rt.RemotreeError) as ctx:
                rt.ssh_exec(machine, "true")
            self.assertEqual(ctx.exception.gate, "ssh")
            self.assertIn("not found on PATH", ctx.exception.message)
            with self.assertRaises(rt.RemotreeError) as ctx2:
                rt.ssh_g("dev-1")
            self.assertIn("not found on PATH", ctx2.exception.message)

    def test_outside_git_repo_is_a_clear_error(self):
        scratch = os.path.join(self.h.tmp, "scratch")
        os.makedirs(scratch, exist_ok=True)
        result = self.h.run("status", cwd=scratch)
        self.assert_fail(result)
        self.assertIn("[repo]", result.stderr)
        self.assertIn("next:", result.stderr)
        json_result = self.h.run("status", "--json", cwd=scratch)
        self.assert_fail(json_result)
        doc = json.loads(json_result.stdout)
        self.assertFalse(doc["ok"])
        self.assertEqual(doc["gate"], "repo")
        self.assertIn("next", doc)


if __name__ == "__main__":
    unittest.main()
