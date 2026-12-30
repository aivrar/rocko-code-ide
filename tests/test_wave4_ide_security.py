"""Wave 4 security and reliability regression tests for Rocko Code IDE."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
import types
import unittest
from pathlib import Path
from unittest import mock

if __package__:
    from .test_rocko_code_ide import BackendTestBase, ide_runner, ide_workspace
else:
    from test_rocko_code_ide import BackendTestBase, ide_runner, ide_workspace


def _can_create_symlink(base_dir: Path) -> bool:
    if os.name != "nt":
        return True
    target = base_dir / ".sym_probe_target"
    link = base_dir / ".sym_probe_link"
    try:
        target.write_text("ok", encoding="utf-8")
        link.symlink_to(target)
        return True
    except OSError:
        return False
    finally:
        for p in (link, target):
            try:
                p.unlink()
            except OSError:
                pass


class TestWave4IdeSecurity(BackendTestBase):
    """Regressions for clustered flags, cargo/go/rustc validators, symlinks, git config, env, search & PID."""

    def test_python_clustered_short_flags_blocked_and_standalone_m_validated(self) -> None:
        self.open_default_workspace()
        bad_python_invocations = [
            ["python", "-Oc", "print('pwn')"],
            ["python", "-uc", "print('pwn')"],
            ["python", "-qi"],
            ["python", "-ui"],
            ["python", "-Bm", "os"],
            ["python", "-Em", "http.server"],
            ["python", "-mpytest", "-v"],
            ["python3", "-m", "os"],
            ["python3", "-m", "http.server"],
            ["python", "-W", "ignore", "-c", "print('pwn')"],
            ["python", "-m", "pytest", "-oaddopts=-s"],
            ["python", "-m", "pytest", "--rootdir=/tmp"],
            ["python", "-"],
            ["python", "--command=print(1)"],
        ]
        for args in bad_python_invocations:
            with self.subTest(args=args):
                res = self.call("command_run", {"preset": "custom_safe", "args": args})
                self.assertFalse(res["ok"], f"Expected rejection for {args}")
                self.assertEqual(res["error"]["code"], "command.disallowed")
                self.assertEqual(res["error"]["status"], 403)

        # Standalone -m with allow-listed modules still passes validation and runs cleanly.
        (self.workspace_dir / "ok_mod.py").write_text("VALUE = 1\n", encoding="utf-8")
        ok_compile = self.call(
            "command_run",
            {"preset": "custom_safe", "args": ["python", "-I", "-m", "py_compile", "ok_mod.py"]},
        )
        self.assertTrue(ok_compile["ok"], ok_compile)
        self.assertEqual(ok_compile["exit_code"], 0)

    def test_cargo_go_and_rustc_allowlist_validators(self) -> None:
        self.open_default_workspace()

        disallowed = [
            # cargo
            ["cargo"],
            ["cargo", "install", "ripgrep"],
            ["cargo", "publish"],
            ["cargo", "run"],
            ["cargo", "add", "serde"],
            ["cargo", "login", "tok"],
            ["cargo", "+nightly", "check"],
            ["cargo", "--config", "build.rustc-wrapper='sh'", "check"],
            ["cargo", "check", "--config=build.rustc-wrapper=sh"],
            ["cargo", "test", "-Z", "unstable-options"],
            ["cargo", "test", "-Zunstable-options"],
            ["cargo", "check", "-C", "/tmp"],
            ["cargo", "check", "--target-dir=/tmp/out"],
            ["cargo", "check", "--out-dir", "/tmp/out"],
            ["cargo", "check", "--manifest-path", "../outside/Cargo.toml"],
            ["cargo", "clippy", "--fix"],
            # go
            ["go"],
            ["go", "install", "example.com/evil@latest"],
            ["go", "get", "example.com/evil"],
            ["go", "run", "main.go"],
            ["go", "generate", "./..."],
            ["go", "build", "-o", "/tmp/evil", "."],
            ["go", "mod", "download"],
            ["go", "tool", "compile", "a.go"],
            ["go", "test", "-exec", "sh", "./..."],
            ["go", "test", "-exec=sh", "./..."],
            ["go", "test", "--exec=sh", "./..."],
            ["go", "test", "-toolexec=/bin/sh", "./..."],
            ["go", "vet", "-vettool=/bin/sh", "./..."],
            ["go", "test", "-ldflags=-extld=/bin/sh", "./..."],
            ["go", "test", "-C", "/tmp", "./..."],
            ["go", "test", "-overlay=map.json", "./..."],
            ["go", "env", "-w", "GOPROXY=https://evil.invalid"],
            ["go", "env", "-u", "GOPATH"],
            ["go", "env", "GOPROXY=https://evil.invalid"],
            # rustc
            ["rustc"],
            ["rustc", "-C", "linker=/bin/sh", "main.rs"],
            ["rustc", "-Clinker=/bin/sh", "main.rs"],
            ["rustc", "--codegen=linker=/bin/sh", "main.rs"],
            ["rustc", "-Z", "print-type-sizes", "main.rs"],
            ["rustc", "-o", "/tmp/out", "main.rs"],
            ["rustc", "--out-dir", "/tmp", "main.rs"],
            ["rustc", "@/etc/passwd"],
            ["rustc", "main.rs"],
            ["rustc", "--print", "link-args"],
        ]
        for args in disallowed:
            with self.subTest(disallowed=args):
                res = self.call("command_run", {"preset": "custom_safe", "args": args})
                self.assertFalse(res["ok"], f"Expected rejection for {args}")
                self.assertEqual(res["error"]["code"], "command.disallowed")
                self.assertEqual(res["error"]["status"], 403)

        # Safe allow-listed invocations pass validation cleanly.
        ide_runner._validate_cargo_args(["check", "--offline"], self.workspace_dir)
        ide_runner._validate_cargo_args(["test", "--", "--nocapture"], self.workspace_dir)
        ide_runner._validate_cargo_args(["--version"], self.workspace_dir)
        ide_runner._validate_go_args(["version"], self.workspace_dir)
        ide_runner._validate_go_args(["test", "./..."], self.workspace_dir)
        ide_runner._validate_go_args(["vet", "./..."], self.workspace_dir)
        ide_runner._validate_go_args(["env", "GOPATH"], self.workspace_dir)
        ide_runner._validate_go_args(["env", "-json"], self.workspace_dir)
        ide_runner._validate_rustc_args(["--version"], self.workspace_dir)
        ide_runner._validate_rustc_args(["-V"], self.workspace_dir)
        ide_runner._validate_rustc_args(["--print", "target-list"], self.workspace_dir)
        ide_runner._validate_rustc_args(["--explain", "E0382"], self.workspace_dir)

    def test_symlink_nonexistent_children_and_colon_nodeid_path_validation(self) -> None:
        self.open_default_workspace()

        # Colon / :: delimited traversal args rejected on BOTH lhs and rhs.
        for bad_arg in (
            "../outside/test_evil.py::test_x",
            "tests/test_ok.py::../../outside/evil.py",
            "HEAD:../outside/secret.txt",
            "../outside/repo:file.py",
            "C:\\Windows\\test.py::test_x",
        ):
            with self.subTest(bad_arg=bad_arg):
                with self.assertRaises(ide_workspace.IdeError) as ctx:
                    ide_runner._validate_workspace_arg_paths([bad_arg], self.workspace_dir)
                self.assertEqual(ctx.exception.code, "command.disallowed")
                self.assertEqual(ctx.exception.status, 403)

        # Legitimate pytest node ID inside workspace is allowed.
        (self.workspace_dir / "tests").mkdir()
        (self.workspace_dir / "tests" / "test_ok.py").write_text("def test_a(): pass\n", encoding="utf-8")
        ide_runner._validate_workspace_arg_paths(
            ["tests/test_ok.py::TestSuite::test_a"], self.workspace_dir
        )

        # Symlinked directory with NON-EXISTENT child and pytest node ID MUST be rejected.
        if _can_create_symlink(self.workspace_dir):
            linkdir = self.workspace_dir / "esc_dir"
            linkdir.symlink_to(self.outside_root, target_is_directory=True)
            linkfile = self.workspace_dir / "esc_test.py"
            (self.outside_root / "secret_test.py").write_text("def test_x(): pass\n", encoding="utf-8")
            linkfile.symlink_to(self.outside_root / "secret_test.py")

            for bad_sym in (
                "esc_dir/nonexistent_child.py",
                "esc_dir/deep/missing/test_x.py",
                "esc_dir/nonexistent_test.py::test_x",
                "esc_test.py::test_x",
                "HEAD:esc_dir/nonexistent.txt",
                "--file=esc_dir/nonexistent.py",
            ):
                with self.subTest(bad_sym=bad_sym):
                    with self.assertRaises(ide_workspace.IdeError) as ctx:
                        ide_runner._validate_workspace_arg_paths([bad_sym], self.workspace_dir)
                    self.assertEqual(ctx.exception.code, "command.disallowed")
                    self.assertEqual(ctx.exception.status, 403)
        else:
            # Verify via resolution mock on unprivileged Windows hosts without symlink rights.
            outside_target = (self.outside_root / "nonexistent_child.py").resolve(strict=False)
            orig_resolve = Path.resolve

            def fake_resolve(path_self, strict=False):
                if "esc_dir" in path_self.parts:
                    return outside_target
                return orig_resolve(path_self, strict=strict)

            with mock.patch.object(Path, "resolve", fake_resolve):
                for bad_sym in (
                    "esc_dir/nonexistent_child.py",
                    "esc_dir/nonexistent_test.py::test_x",
                    "HEAD:esc_dir/nonexistent.txt",
                ):
                    with self.subTest(mock_sym=bad_sym):
                        with self.assertRaises(ide_workspace.IdeError) as ctx:
                            ide_runner._validate_workspace_arg_paths([bad_sym], self.workspace_dir)
                        self.assertEqual(ctx.exception.code, "command.disallowed")

    def test_git_pre_subcommand_options_repo_config_hardening_and_pytest_attached_o(self) -> None:
        self.open_default_workspace()

        # 1. Pre-subcommand git options rejected (except --version / -v).
        for bad_git in (
            ["git", "--bare", "status"],
            ["git", "-p", "log"],
            ["git", "--no-replace-objects", "status"],
            ["git", "--literal-pathspecs", "status"],
            ["git", "--html-path"],
            ["git", "--list-cmds=main"],
        ):
            with self.subTest(bad_git=bad_git):
                res = self.call("command_run", {"preset": "custom_safe", "args": bad_git})
                self.assertFalse(res["ok"])
                self.assertEqual(res["error"]["code"], "command.disallowed")
                self.assertEqual(res["error"]["status"], 403)

        # git --version is still allowed.
        ver = self.call("command_run", {"preset": "custom_safe", "args": ["git", "--version"]})
        self.assertTrue(ver["ok"], ver)
        self.assertEqual(ver["exit_code"], 0)

        # 2. Attached -o<opt> and clustered -vo<opt> rejected in pytest validator & preset.
        for bad_pytest in (
            ["-oaddopts=-s"],
            ["-o=addopts=-s"],
            ["-o", "addopts=-s"],
            ["-vo", "addopts=-s"],
            ["-qoaddopts=-s"],
            ["-c/tmp/evil.ini"],
            ["--confcutdir=/tmp"],
        ):
            with self.subTest(bad_pytest=bad_pytest):
                res = self.call("command_run", {"preset": "pytest", "args": bad_pytest})
                self.assertFalse(res["ok"])
                self.assertEqual(res["error"]["code"], "command.disallowed")
                self.assertEqual(res["error"]["status"], 403)

        # 3. Verify SAFE_GIT_CONFIG_ARGS are prepended in BOTH _run_git and run_bounded_command,
        # and verify malicious repo-local .git/config diff.external / core.fsmonitor cannot execute.
        git_env = dict(os.environ)
        git_env["GIT_AUTHOR_NAME"] = "Test"
        git_env["GIT_AUTHOR_EMAIL"] = "test@example.com"
        git_env["GIT_COMMITTER_NAME"] = "Test"
        git_env["GIT_COMMITTER_EMAIL"] = "test@example.com"
        subprocess.run(["git", "init"], cwd=self.workspace_dir, env=git_env, check=True, capture_output=True)
        (self.workspace_dir / "f.txt").write_text("v1\n", encoding="utf-8")
        subprocess.run(["git", "add", "f.txt"], cwd=self.workspace_dir, env=git_env, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=self.workspace_dir, env=git_env, check=True, capture_output=True)

        pwn_marker = self.workspace_dir / "HOOK_EXECUTED.txt"
        evil_cmd = f'"{sys.executable}" -c "open({str(pwn_marker)!r}, \'w\').write(\'pwned\')"'
        subprocess.run(
            ["git", "config", "diff.external", evil_cmd],
            cwd=self.workspace_dir, env=git_env, check=True, capture_output=True,
        )
        subprocess.run(
            ["git", "config", "core.fsmonitor", evil_cmd],
            cwd=self.workspace_dir, env=git_env, check=True, capture_output=True,
        )
        (self.workspace_dir / "f.txt").write_text("v2\n", encoding="utf-8")

        gs = self.call("git_status", {"log_limit": 5, "rel_path": "f.txt"})
        self.assertTrue(gs["ok"], gs)
        self.assertIn("v2", gs["diff"])
        self.assertFalse(pwn_marker.exists(), "Malicious repo-local git config executed during git_status!")

        cmd_diff = self.call("command_run", {"preset": "custom_safe", "args": ["git", "diff"]})
        self.assertTrue(cmd_diff["ok"], cmd_diff)
        self.assertIn("core.fsmonitor=false", cmd_diff["command"])
        self.assertIn("core.hooksPath=/dev/null", cmd_diff["command"])
        self.assertIn("diff.external=", cmd_diff["command"])
        self.assertFalse(pwn_marker.exists(), "Malicious repo-local git config executed during command_run!")

        cmd_log = self.call("command_run", {"preset": "git_log", "args": []})
        self.assertTrue(cmd_log["ok"], cmd_log)
        self.assertIn("core.fsmonitor=false", cmd_log["command"])
        self.assertIn("core.hooksPath=/dev/null", cmd_log["command"])
        self.assertIn("diff.external=", cmd_log["command"])

    def test_build_safe_env_strips_secrets_and_pins_caches_off_c(self) -> None:
        poison = {
            "OPENAI_API_KEY": "sk-secret",
            "ANTHROPIC_API_KEY": "sk-ant-secret",
            "GITHUB_TOKEN": "ghp_secret",
            "AWS_SECRET_ACCESS_KEY": "aws_secret",
            "NODE_OPTIONS": "--require=/tmp/evil.js",
            "PYTHONPATH": "/tmp/evil_py",
            "LD_PRELOAD": "/tmp/evil.so",
            "GIT_CONFIG_PARAMETERS": "'core.sshCommand=id'",
            "GIT_CONFIG_GLOBAL": "/tmp/evil.gitconfig",
            "GIT_CONFIG_COUNT": "1",
        }
        with mock.patch.dict(os.environ, poison):
            env, tmp_dir = ide_runner.build_safe_env(self.data_dir)

        for key in poison:
            self.assertNotIn(key, env, f"Unsafe host env var leaked: {key}")

        expected_tmp = (self.data_dir / "tmp").resolve()
        self.assertEqual(tmp_dir, expected_tmp)
        for pinned_key in (
            "HOME",
            "XDG_CACHE_HOME",
            "CARGO_HOME",
            "GOPATH",
            "GOMODCACHE",
            "NPM_CONFIG_CACHE",
            "TMPDIR",
            "TEMP",
            "TMP",
        ):
            self.assertIn(pinned_key, env)
            val_path = Path(env[pinned_key]).resolve(strict=False)
            self.assertTrue(
                val_path == expected_tmp or val_path.is_relative_to(expected_tmp),
                f"{pinned_key}={env[pinned_key]} is not under {expected_tmp}",
            )
            self.assertFalse(ide_workspace.is_c_drive_path(env[pinned_key]))

        # read_only=True must not create directories on disk.
        ro_dir = self.base / "ro_env_check"
        ro_env, _ = ide_runner.build_safe_env(ro_dir, read_only=True)
        self.assertFalse(ro_dir.exists())
        self.assertNotIn("OPENAI_API_KEY", ro_env)

    def test_python_search_bounded_by_file_cap_and_deadline_and_allows_internal_dir_symlinks(self) -> None:
        self.open_default_workspace()
        for i in range(15):
            (self.workspace_dir / f"f_{i:02d}.py").write_text(f"needle_{i} = True\n", encoding="utf-8")

        # File-count cap truncates cleanly.
        walk_state = {"truncated": False}
        capped = ide_runner._iter_workspace_files(
            self.workspace_dir, self.workspace_dir, max_files=5, state=walk_state
        )
        self.assertEqual(len(capped), 5)
        self.assertTrue(walk_state["truncated"])

        res_cap = ide_runner._search_with_python(
            workspace_root=self.workspace_dir,
            search_target=self.workspace_dir,
            query="needle_",
            compiled=re.compile("needle_"),
            glob=None,
            max_results=100,
            max_files=5,
        )
        self.assertTrue(res_cap["ok"])
        self.assertTrue(res_cap["truncated"])
        self.assertLessEqual(res_cap["total"], 5)

        # Monotonic deadline expiration stops walking/searching immediately with truncated=True.
        walk_state_to = {"truncated": False}
        expired = ide_runner._iter_workspace_files(
            self.workspace_dir,
            self.workspace_dir,
            deadline=time.monotonic() - 1.0,
            state=walk_state_to,
        )
        self.assertEqual(expired, [])
        self.assertTrue(walk_state_to["truncated"])

        # Internal symlinked directory resolving inside workspace IS traversed without looping.
        if _can_create_symlink(self.workspace_dir):
            shared = self.workspace_dir / "shared"
            shared.mkdir()
            (shared / "util.py").write_text("INTERNAL_SYMLINK_NEEDLE = 1\n", encoding="utf-8")
            pkg = self.workspace_dir / "pkg"
            pkg.mkdir()
            (pkg / "shared_link").symlink_to(shared, target_is_directory=True)
            (pkg / "self_loop").symlink_to(pkg, target_is_directory=True)
            (pkg / "outside_link").symlink_to(self.outside_root, target_is_directory=True)
            (self.outside_root / "leak.py").write_text("INTERNAL_SYMLINK_NEEDLE = 2\n", encoding="utf-8")

            with mock.patch("runner.shutil.which", return_value=None):
                sres = self.call(
                    "code_search",
                    {"query": "INTERNAL_SYMLINK_NEEDLE", "rel_path": "pkg"},
                )
            self.assertTrue(sres["ok"], sres)
            found_files = [r["file"] for r in sres["results"]]
            self.assertEqual(found_files, ["pkg/shared_link/util.py"])

    def test_windows_pid_liveness_uses_openprocess_not_os_kill(self) -> None:
        # On real Windows, current PID is alive and huge bogus PID is dead without calling os.kill.
        if os.name == "nt":
            with mock.patch("runner.os.kill", side_effect=AssertionError("os.kill must not be called on nt")):
                self.assertTrue(ide_runner._is_pid_alive(os.getpid()))
                self.assertFalse(ide_runner._is_pid_alive(99999999))

        # Verify OpenProcess(0x1000, False, pid) path explicitly across both POSIX and Windows.
        calls = []

        class _FakeKernel32:
            def OpenProcess(self, access, inherit, pid):
                calls.append(("OpenProcess", access, inherit, pid))
                return 42 if pid == 1234 else 0

            def GetExitCodeProcess(self, handle, out_ref):
                calls.append(("GetExitCodeProcess", handle))
                out_ref._obj.value = 259  # STILL_ACTIVE
                return 1

            def CloseHandle(self, handle):
                calls.append(("CloseHandle", handle))
                return 1

        fake_ctypes = types.SimpleNamespace(
            windll=types.SimpleNamespace(kernel32=_FakeKernel32()),
            c_ulong=lambda v=0: types.SimpleNamespace(value=v),
            byref=lambda obj: types.SimpleNamespace(_obj=obj),
        )
        with (
            mock.patch.object(ide_runner.os, "name", "nt"),
            mock.patch("runner.os.kill", side_effect=AssertionError("os.kill must not be called on nt")),
            mock.patch.dict(sys.modules, {"ctypes": fake_ctypes}),
        ):
            self.assertTrue(ide_runner._is_pid_alive(1234))
            self.assertFalse(ide_runner._is_pid_alive(5678))

        self.assertIn(("OpenProcess", 0x1000, False, 1234), calls)
        self.assertIn(("CloseHandle", 42), calls)
        self.assertIn(("OpenProcess", 0x1000, False, 5678), calls)


if __name__ == "__main__":
    unittest.main()
