"""Subprocess execution, ripgrep/Python search, Git bridge, diagnostics, and Stage 2 status."""

from __future__ import annotations

import ast
import base64
from collections import deque
import fnmatch
import json
import os
import re
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path, PurePosixPath

try:
    from .workspace import (
        MAX_FILE_BYTES,
        SKIP_DIRS,
        WINDOWS_DRIVE_RE,
        IdeError,
        _check_sensitive_rocko_path,
        ensure_safe_tmp_dir,
        is_c_drive_path,
        read_utf8_file,
        resolve_workspace_path,
    )
except ImportError:
    from workspace import (
        MAX_FILE_BYTES,
        SKIP_DIRS,
        WINDOWS_DRIVE_RE,
        IdeError,
        _check_sensitive_rocko_path,
        ensure_safe_tmp_dir,
        is_c_drive_path,
        read_utf8_file,
        resolve_workspace_path,
    )

ALLOWED_EXECUTABLES = frozenset(
    {
        "python",
        "python3",
        "pytest",
        "ruff",
        "node",
        "npm",
        "git",
        "cargo",
        "go",
        "rustc",
    }
)

ALLOWED_GIT_SUBCOMMANDS = frozenset(
    {
        "log",
        "status",
        "diff",
        "show",
        "branch",
        "rev-parse",
    }
)

FORBIDDEN_GIT_SUBCOMMANDS = frozenset(
    {
        "push",
        "pull",
        "fetch",
        "clone",
        "remote",
        "ls-remote",
        "submodule",
        "clean",
        "reset",
        "gc",
        "config",
        "filter-branch",
        "rebase",
        "merge",
        "cherry-pick",
        "am",
        "apply",
        "checkout",
        "restore",
        "switch",
        "commit",
        "archive",
        "add",
        "rm",
        "mv",
        "stash",
        "worktree",
        "init",
    }
)

FORBIDDEN_GIT_OPTION_PREFIXES = (
    "--exec-path",
    "--exec=",
    "--git-dir",
    "--work-tree",
    "--config-env",
    "--namespace",
    "--super-prefix",
    "--no-index",
    "--output",
    "--ext-diff",
    "--textconv",
    "--upload-pack",
    "--receive-pack",
    "--paginate",
)

FORBIDDEN_GIT_BRANCH_FLAGS = frozenset(
    {
        "-d",
        "-D",
        "-m",
        "-M",
        "-c",
        "-C",
        "-f",
        "--delete",
        "--move",
        "--copy",
        "--force",
        "--set-upstream",
        "--set-upstream-to",
        "--unset-upstream",
        "--edit-description",
        "--create-reflog",
    }
)

ALLOWED_NPM_SUBCOMMANDS = frozenset(
    {
        "--version",
        "-v",
        "ls",
        "list",
        "outdated",
        "explain",
        "why",
    }
)

FORBIDDEN_NPM_SUBCOMMANDS = frozenset(
    {
        "install",
        "i",
        "in",
        "ins",
        "add",
        "ci",
        "publish",
        "login",
        "adduser",
        "uninstall",
        "un",
        "rm",
        "remove",
        "exec",
        "x",
        "init",
        "create",
        "update",
        "up",
        "upgrade",
        "run",
        "run-script",
        "test",
        "t",
        "tst",
        "start",
        "stop",
        "restart",
        "explore",
        "link",
        "rebuild",
        "config",
        "set",
    }
)

ALLOWED_PYTHON_MODULES = frozenset(
    {
        "unittest",
        "pytest",
        "py_compile",
        "compileall",
    }
)

FORBIDDEN_NODE_FLAGS = frozenset(
    {
        "-e",
        "--eval",
        "-p",
        "--print",
        "-r",
        "--require",
        "--import",
        "--loader",
        "--experimental-loader",
        "-i",
        "--interactive",
        "--input-type",
        "--env-file",
        "-",
    }
)

FORBIDDEN_RUFF_FLAGS = frozenset(
    {
        "--fix",
        "--unsafe-fixes",
        "--fix-only",
        "--add-noqa",
        "--output-file",
        "-o",
        "--config",
        "--cache-dir",
    }
)

SAFE_GIT_CONFIG_ARGS = (
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "diff.external=",
)

GIT_DIFF_SUBCOMMANDS = frozenset({"diff", "show", "log"})


def _harden_git_subcommand_args(git_args: list[str]) -> list[str]:
    """Append --no-ext-diff --no-textconv immediately after diff/show/log so -c diff.external= never breaks diffs."""
    if git_args and git_args[0].strip().lower() in GIT_DIFF_SUBCOMMANDS:
        return [git_args[0], "--no-ext-diff", "--no-textconv", *git_args[1:]]
    return list(git_args)

ALLOWED_CARGO_SUBCOMMANDS = frozenset(
    {
        "check",
        "test",
        "clippy",
        "metadata",
        "tree",
        "version",
        "--version",
        "-v",
        "-V",
    }
)

FORBIDDEN_CARGO_LONG_FLAGS = frozenset(
    {
        "--config",
        "--target-dir",
        "--out-dir",
        "--manifest-path",
        "--rustc-wrapper",
        "--rustc-workspace-wrapper",
        "--fix",
        "--allow-dirty",
        "--allow-staged",
        "--exec",
    }
)

ALLOWED_GO_SUBCOMMANDS = frozenset(
    {
        "test",
        "vet",
        "list",
        "version",
        "env",
        "doc",
    }
)

FORBIDDEN_GO_FLAGS = frozenset(
    {
        "exec",
        "toolexec",
        "vettool",
        "o",
        "output",
        "c",
        "overlay",
        "modfile",
        "workfile",
        "pkgdir",
        "ldflags",
        "gcflags",
        "asmflags",
        "gccgoflags",
        "compiler",
        "buildvcs",
        "cpuprofile",
        "memprofile",
        "blockprofile",
        "mutexprofile",
        "coverprofile",
        "trace",
        "outputdir",
    }
)

ALLOWED_RUSTC_FLAGS_NO_VAL = frozenset(
    {
        "--version",
        "-V",
        "-v",
        "--verbose",
        "--help",
        "-h",
    }
)

ALLOWED_RUSTC_FLAGS_WITH_VAL = frozenset(
    {
        "--explain",
        "--print",
    }
)

ALLOWED_RUSTC_PRINT_VALUES = frozenset(
    {
        "cfg",
        "target-list",
        "crate-name",
        "calling-conventions",
        "target-cpus",
        "target-features",
    }
)

SAFE_ENV_KEYS = frozenset(
    {
        "PATH",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TERM",
        "TZ",
        "USER",
        "LOGNAME",
        "COLORTERM",
        "NO_COLOR",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
    }
)

WINDOWS_SAFE_ENV_KEYS = frozenset(
    {
        "SYSTEMROOT",
        "COMSPEC",
        "WINDIR",
        "PATHEXT",
        "SYSTEMDRIVE",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
        "OS",
    }
)

MAX_CAPTURE_BYTES = 65536
MAX_SEARCH_FILE_BYTES = 2 * 1024 * 1024
MAX_WALK_FILES = 20_000
DEFAULT_SEARCH_TIMEOUT_SECONDS = 25.0
MAX_PREVIEW_CHARS = 300
MAX_GIT_DIFF_CHARS = 120000
MAX_RG_CAPTURE_BYTES = 2 * 1024 * 1024
MAX_RUFF_CAPTURE_BYTES = 1024 * 1024
MAX_GIT_STATUS_CAPTURE_BYTES = 1024 * 1024
PIPE_READ_CHUNK_BYTES = 16384
RG_BATCH_MAX_FILES = 200
RG_BATCH_MAX_CHARS = 32000
EXECUTABLE_SAFE_RE = re.compile(r"^[A-Za-z0-9._-]+$")

AMBIENT_GIT_ENV_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
)


class _SubprocessResult(tuple):
    """6-tuple (exit_code, stdout, stderr, timed_out, duration_ms, tmp_dir) with truncation flags."""

    stdout_truncated: bool
    stderr_truncated: bool

    def __new__(
        cls,
        exit_code: int,
        stdout: str,
        stderr: str,
        timed_out: bool,
        duration_ms: int,
        tmp_dir: Path,
        *,
        stdout_truncated: bool = False,
        stderr_truncated: bool = False,
    ) -> "_SubprocessResult":
        obj = super().__new__(
            cls, (exit_code, stdout, stderr, timed_out, duration_ms, tmp_dir)
        )
        obj.stdout_truncated = stdout_truncated
        obj.stderr_truncated = stderr_truncated
        return obj


def build_safe_env(data_dir: Path, *, read_only: bool = False) -> tuple[dict[str, str], Path]:
    """Build a minimal allow-listed subprocess environment with caches & TMP strictly off C:."""
    tmp_dir = ensure_safe_tmp_dir(data_dir, create=not read_only)
    if os.name == "nt":
        allowed_upper = {k.upper() for k in (SAFE_ENV_KEYS | WINDOWS_SAFE_ENV_KEYS)}
        env = {k: v for k, v in os.environ.items() if k.upper() in allowed_upper}
    else:
        env = {k: v for k, v in os.environ.items() if k in SAFE_ENV_KEYS}

    if not any(k.upper() == "PATH" for k in env):
        env["PATH"] = os.defpath

    subdirs = {
        "home": tmp_dir / "home",
        "xdg_cache": tmp_dir / "xdg-cache",
        "xdg_config": tmp_dir / "xdg-config",
        "cargo_home": tmp_dir / "cargo",
        "gopath": tmp_dir / "gopath",
        "gomodcache": tmp_dir / "gomodcache",
        "npm_cache": tmp_dir / "npm-cache",
        "pycache": tmp_dir / "pycache",
    }
    if not read_only:
        for subdir in subdirs.values():
            subdir.mkdir(parents=True, exist_ok=True)

    tmp_str = str(tmp_dir)
    env.update(
        {
            "HOME": str(subdirs["home"]),
            "XDG_CACHE_HOME": str(subdirs["xdg_cache"]),
            "XDG_CONFIG_HOME": str(subdirs["xdg_config"]),
            "CARGO_HOME": str(subdirs["cargo_home"]),
            "GOPATH": str(subdirs["gopath"]),
            "GOMODCACHE": str(subdirs["gomodcache"]),
            "NPM_CONFIG_CACHE": str(subdirs["npm_cache"]),
            "PYTHONPYCACHEPREFIX": str(subdirs["pycache"]),
            "TMPDIR": tmp_str,
            "TEMP": tmp_str,
            "TMP": tmp_str,
            "PYTHONUNBUFFERED": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_NOSYSTEM": "1",
        }
    )
    if os.name == "nt":
        env["USERPROFILE"] = str(subdirs["home"])
        env["LOCALAPPDATA"] = str(subdirs["xdg_cache"])
        env["APPDATA"] = str(subdirs["xdg_config"])
    return env, tmp_dir


def _truncate_text(text: str, limit: int = MAX_CAPTURE_BYTES) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit] + "\n... [output truncated]\n", True


def _decode_bounded_utf8(raw: bytes, *, truncated: bool = False) -> str:
    if truncated and raw:
        idx = len(raw) - 1
        back = 0
        while idx >= 0 and back < 4 and (raw[idx] & 0xC0) == 0x80:
            idx -= 1
            back += 1
        if idx >= 0 and raw[idx] >= 0xC0:
            lead = raw[idx]
            if (lead & 0xE0) == 0xC0:
                expected_len = 2
            elif (lead & 0xF0) == 0xE0:
                expected_len = 3
            elif (lead & 0xF8) == 0xF0:
                expected_len = 4
            else:
                expected_len = 1
            if len(raw) - idx < expected_len:
                raw = raw[:idx]
    return raw.decode("utf-8", errors="replace")


def _append_bounded(buf: bytearray, chunk: bytes, limit: int) -> bool:
    """Append chunk into buf up to limit bytes; return True if any bytes were dropped."""
    if not chunk:
        return False
    remaining = limit - len(buf)
    if remaining <= 0:
        return True
    if len(chunk) <= remaining:
        buf.extend(chunk)
        return False
    buf.extend(chunk[:remaining])
    return True


def _collect_descendant_pids(root_pid: int) -> list[int]:
    """Best-effort Linux /proc scan for all descendant PIDs of root_pid."""
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return []
    children_map: dict[int, list[int]] = {}
    try:
        entries = list(os.scandir("/proc"))
    except OSError:
        return []
    for entry in entries:
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        try:
            stat_text = Path(entry.path, "stat").read_text(encoding="ascii", errors="replace")
        except OSError:
            continue
        rparen = stat_text.rfind(")")
        if rparen == -1:
            continue
        rest = stat_text[rparen + 2 :].split()
        if len(rest) < 2:
            continue
        try:
            ppid = int(rest[1])
        except ValueError:
            continue
        children_map.setdefault(ppid, []).append(pid)

    descendants: list[int] = []
    stack = list(children_map.get(root_pid, ()))
    seen: set[int] = set()
    while stack:
        pid = stack.pop()
        if pid in seen or pid == root_pid:
            continue
        seen.add(pid)
        descendants.append(pid)
        stack.extend(children_map.get(pid, ()))
    return descendants


def _terminate_process_tree(proc: subprocess.Popen[bytes]) -> None:
    """Terminate proc and its entire subprocess tree cleanly."""
    if os.name == "posix":
        descendants = _collect_descendant_pids(proc.pid)
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            pass
        for pid in descendants:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        try:
            proc.wait(timeout=0.2)
        except subprocess.TimeoutExpired:
            pass
        # Refresh descendants in case any spawned right before SIGTERM.
        more_descendants = set(descendants) | set(_collect_descendant_pids(proc.pid))
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        for pid in more_descendants:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            pass
    else:
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                shell=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
        except OSError:
            pass
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            pass


_ACTIVE_CHILDREN_LOCK = threading.Lock()
_ACTIVE_CHILDREN: dict[int, subprocess.Popen[bytes]] = {}
_SIGNAL_CLEANUP_IN_PROGRESS = False


def _register_active_child(proc: subprocess.Popen[bytes]) -> None:
    with _ACTIVE_CHILDREN_LOCK:
        _ACTIVE_CHILDREN[proc.pid] = proc


def _unregister_active_child(proc: subprocess.Popen[bytes]) -> None:
    with _ACTIVE_CHILDREN_LOCK:
        _ACTIVE_CHILDREN.pop(proc.pid, None)


def _terminate_active_children() -> None:
    """Terminate every active child process group (safe from SIGTERM/SIGINT handlers)."""
    global _SIGNAL_CLEANUP_IN_PROGRESS
    if _SIGNAL_CLEANUP_IN_PROGRESS:
        return
    _SIGNAL_CLEANUP_IN_PROGRESS = True
    try:
        # Snapshot without blocking on lock in case signal arrived during lock acquisition.
        procs = list(_ACTIVE_CHILDREN.values())
        for proc in procs:
            try:
                if proc.poll() is None:
                    _terminate_process_tree(proc)
            except Exception:
                pass
            _ACTIVE_CHILDREN.pop(proc.pid, None)
    finally:
        _SIGNAL_CLEANUP_IN_PROGRESS = False


def _run_subprocess(
    argv: list[str],
    *,
    cwd: Path,
    data_dir: Path,
    timeout_seconds: int | float = 30,
    max_capture_bytes: int = MAX_CAPTURE_BYTES,
    extra_env: dict[str, str] | None = None,
    strip_env_keys: tuple[str, ...] = (),
    read_only: bool = False,
) -> _SubprocessResult:
    """Execute a subprocess safely with shell=False, bounded streaming capture, and tree timeout."""
    env, tmp_dir = build_safe_env(data_dir, read_only=read_only)
    for key in strip_env_keys:
        env.pop(key, None)
    if extra_env:
        env.update(extra_env)

    cap = max(1, int(max_capture_bytes))
    t0 = time.monotonic()
    deadline = t0 + max(0.05, float(timeout_seconds))
    timed_out = False

    popen_kwargs: dict = {
        "cwd": str(cwd),
        "env": env,
        "shell": False,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
    }
    if os.name == "posix":
        popen_kwargs["start_new_session"] = True
    elif hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP

    prev_handlers: dict[int, object] = {}
    if threading.current_thread() is threading.main_thread():
        def _handle_cancel_signal(signum: int, _frame: object) -> None:
            _terminate_active_children()
            if signum == getattr(signal, "SIGINT", -1):
                raise KeyboardInterrupt()
            raise SystemExit(128 + int(signum))

        for sig_name in ("SIGTERM", "SIGINT"):
            sig = getattr(signal, sig_name, None)
            if sig is None:
                continue
            try:
                prev_handlers[sig] = signal.getsignal(sig)
                signal.signal(sig, _handle_cancel_signal)
            except (ValueError, OSError):
                pass

    proc: subprocess.Popen[bytes] | None = None
    try:
        try:
            proc = subprocess.Popen(argv, **popen_kwargs)
        except FileNotFoundError as exc:
            raise IdeError(
                "command.not_found",
                f"Executable not found: {argv[0]}",
                status=404,
            ) from exc
        except OSError as exc:
            raise IdeError("command.exec_failed", f"Subprocess execution failed: {exc}", status=500) from exc

        _register_active_child(proc)

        out_buf = bytearray()
        err_buf = bytearray()
        out_trunc = False
        err_trunc = False

        if os.name == "posix":
            sel = selectors.DefaultSelector()
            try:
                assert proc.stdout is not None and proc.stderr is not None
                for stream, tag in ((proc.stdout, "out"), (proc.stderr, "err")):
                    os.set_blocking(stream.fileno(), False)
                    sel.register(stream, selectors.EVENT_READ, tag)

                while sel.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        timed_out = True
                        break
                    events = sel.select(timeout=remaining)
                    if not events:
                        if time.monotonic() >= deadline:
                            timed_out = True
                            break
                        continue
                    for key, _mask in events:
                        stream = key.fileobj
                        fd = stream.fileno()
                        try:
                            chunk = os.read(fd, PIPE_READ_CHUNK_BYTES)
                        except BlockingIOError:
                            continue
                        except OSError:
                            chunk = b""
                        if not chunk:
                            sel.unregister(stream)
                            try:
                                stream.close()
                            except OSError:
                                pass
                            continue
                        if key.data == "out":
                            if _append_bounded(out_buf, chunk, cap):
                                out_trunc = True
                        else:
                            if _append_bounded(err_buf, chunk, cap):
                                err_trunc = True

                if not timed_out:
                    remaining = max(0.0, deadline - time.monotonic())
                    try:
                        proc.wait(timeout=remaining)
                    except subprocess.TimeoutExpired:
                        timed_out = True

                if timed_out:
                    _terminate_process_tree(proc)
                    # Best-effort non-blocking drain of any bytes already buffered before kill.
                    for key in list(sel.get_map().values()):
                        stream = key.fileobj
                        fd = stream.fileno()
                        for _ in range(8):
                            try:
                                chunk = os.read(fd, PIPE_READ_CHUNK_BYTES)
                            except (BlockingIOError, OSError):
                                break
                            if not chunk:
                                break
                            if key.data == "out":
                                if _append_bounded(out_buf, chunk, cap):
                                    out_trunc = True
                            else:
                                if _append_bounded(err_buf, chunk, cap):
                                    err_trunc = True
            finally:
                for key in list(sel.get_map().values()):
                    try:
                        sel.unregister(key.fileobj)
                    except Exception:
                        pass
                sel.close()
                for stream in (proc.stdout, proc.stderr):
                    if stream is not None:
                        try:
                            stream.close()
                        except OSError:
                            pass
                if proc.poll() is None:
                    _terminate_process_tree(proc)
        else:
            trunc_flags = {"out": False, "err": False}

            def _drain_stream(stream, buf: bytearray, flag_key: str) -> None:
                try:
                    while True:
                        chunk = stream.read(PIPE_READ_CHUNK_BYTES)
                        if not chunk:
                            break
                        if _append_bounded(buf, chunk, cap):
                            trunc_flags[flag_key] = True
                except OSError:
                    pass
                finally:
                    try:
                        stream.close()
                    except OSError:
                        pass

            assert proc.stdout is not None and proc.stderr is not None
            t_out = threading.Thread(target=_drain_stream, args=(proc.stdout, out_buf, "out"), daemon=True)
            t_err = threading.Thread(target=_drain_stream, args=(proc.stderr, err_buf, "err"), daemon=True)
            t_out.start()
            t_err.start()
            try:
                remaining = max(0.0, deadline - time.monotonic())
                try:
                    proc.wait(timeout=remaining)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    _terminate_process_tree(proc)
                for thread in (t_out, t_err):
                    rem = max(0.05, deadline - time.monotonic()) if not timed_out else 0.5
                    thread.join(timeout=rem)
                    if thread.is_alive() and not timed_out:
                        timed_out = True
                        _terminate_process_tree(proc)
                        thread.join(timeout=0.5)
            finally:
                if proc.poll() is None:
                    _terminate_process_tree(proc)
            out_trunc = trunc_flags["out"]
            err_trunc = trunc_flags["err"]
    finally:
        if proc is not None:
            if proc.poll() is None:
                _terminate_process_tree(proc)
            _unregister_active_child(proc)
        for sig, prev in prev_handlers.items():
            try:
                signal.signal(sig, prev)  # type: ignore[arg-type]
            except (ValueError, OSError):
                pass

    exit_code = -1 if timed_out else int(proc.returncode if proc.returncode is not None else -1)
    stdout = _decode_bounded_utf8(bytes(out_buf), truncated=out_trunc)
    stderr = _decode_bounded_utf8(bytes(err_buf), truncated=err_trunc)
    duration_ms = int((time.monotonic() - t0) * 1000)
    return _SubprocessResult(
        exit_code,
        stdout,
        stderr,
        timed_out,
        duration_ms,
        tmp_dir,
        stdout_truncated=out_trunc,
        stderr_truncated=err_trunc,
    )


def _validate_arg_strings(args: list[str]) -> list[str]:
    cleaned: list[str] = []
    for arg in args:
        if not isinstance(arg, str):
            raise IdeError("command.invalid_args", "All command arguments must be strings.", status=400)
        if "\x00" in arg:
            raise IdeError("command.invalid_args", "NUL bytes are forbidden in command arguments.", status=400)
        cleaned.append(arg)
    return cleaned


def _check_single_path_candidate(val: str, root_resolved: Path, orig_arg: str) -> None:
    """Reject any path-like command argument that resolves outside root_resolved or targets sensitive paths."""
    if not val:
        return
    if is_c_drive_path(val):
        raise IdeError(
            "command.disallowed",
            f"Argument '{orig_arg}' targets forbidden C: / /mnt/c storage.",
            status=403,
        )
    norm = val.replace("\\", "/")
    if norm.startswith("~"):
        raise IdeError(
            "command.disallowed",
            f"Home-relative path argument '{orig_arg}' is not permitted in command_run.",
            status=403,
        )

    parts = Path(norm).parts
    is_abs = norm.startswith("/") or bool(WINDOWS_DRIVE_RE.match(norm))
    has_traversal = ".." in parts

    if is_abs:
        try:
            resolved = Path(norm).resolve(strict=False)
        except (OSError, RuntimeError) as exc:
            raise IdeError(
                "command.disallowed",
                f"Invalid path argument '{orig_arg}': {exc}",
                status=403,
            ) from exc
        if resolved != root_resolved and not resolved.is_relative_to(root_resolved):
            raise IdeError(
                "command.disallowed",
                f"Path argument '{orig_arg}' resolves outside the active workspace.",
                status=403,
            )
        _check_sensitive_rocko_path(resolved)
        return

    if has_traversal:
        try:
            resolved = (root_resolved / norm).resolve(strict=False)
        except (OSError, RuntimeError) as exc:
            raise IdeError(
                "command.disallowed",
                f"Path traversal argument '{orig_arg}' is not permitted.",
                status=403,
            ) from exc
        if resolved != root_resolved and not resolved.is_relative_to(root_resolved):
            raise IdeError(
                "command.disallowed",
                f"Path argument '{orig_arg}' resolves outside the active workspace.",
                status=403,
            )
        _check_sensitive_rocko_path(resolved)
        return

    # Check relative paths containing separators or matching any existing/symlinked ancestor
    # so symlinks pointing outside workspace cannot be bypassed via non-existent children.
    if not norm.startswith("-"):
        has_sep = "/" in norm
        cursor = root_resolved
        ancestor_hit = False
        for part in Path(norm).parts:
            cursor = cursor / part
            try:
                if cursor.is_symlink():
                    ancestor_hit = True
                    link_resolved = cursor.resolve(strict=False)
                    if link_resolved != root_resolved and not link_resolved.is_relative_to(root_resolved):
                        raise IdeError(
                            "command.disallowed",
                            f"Symlink argument '{orig_arg}' escapes the active workspace.",
                            status=403,
                        )
                    _check_sensitive_rocko_path(link_resolved)
                elif cursor.exists():
                    ancestor_hit = True
            except IdeError:
                raise
            except (OSError, RuntimeError) as exc:
                raise IdeError(
                    "command.disallowed",
                    f"Unresolvable path argument '{orig_arg}': {exc}",
                    status=403,
                ) from exc

        if has_sep or ancestor_hit or norm.lower() == "cli-sign-in.json":
            candidate = root_resolved / norm
            try:
                resolved = candidate.resolve(strict=False)
            except (OSError, RuntimeError) as exc:
                raise IdeError(
                    "command.disallowed",
                    f"Unresolvable path argument '{orig_arg}': {exc}",
                    status=403,
                ) from exc
            if resolved != root_resolved and not resolved.is_relative_to(root_resolved):
                raise IdeError(
                    "command.disallowed",
                    f"Symlink argument '{orig_arg}' escapes the active workspace.",
                    status=403,
                )
            _check_sensitive_rocko_path(resolved)


def _check_arg_value(val: str, root_resolved: Path, orig_arg: str) -> None:
    """Validate a path-like value plus both sides of colon/:: delimited args (pytest node IDs, git rev:path)."""
    if not val:
        return
    _check_single_path_candidate(val, root_resolved, orig_arg)
    if "::" in val:
        lhs, rhs = val.split("::", 1)
        if lhs:
            _check_single_path_candidate(lhs, root_resolved, orig_arg)
        if rhs:
            for segment in rhs.split("::"):
                if segment:
                    _check_single_path_candidate(segment, root_resolved, orig_arg)
    elif ":" in val:
        if WINDOWS_DRIVE_RE.match(val):
            tail = val[2:]
            if ":" in tail:
                colon_idx = tail.index(":")
                lhs = val[: 2 + colon_idx]
                rhs = tail[colon_idx + 1 :]
                if lhs:
                    _check_single_path_candidate(lhs, root_resolved, orig_arg)
                if rhs:
                    _check_single_path_candidate(rhs, root_resolved, orig_arg)
        else:
            lhs, rhs = val.split(":", 1)
            if lhs:
                _check_single_path_candidate(lhs, root_resolved, orig_arg)
            if rhs:
                _check_single_path_candidate(rhs, root_resolved, orig_arg)


def _validate_workspace_arg_paths(args: list[str], workspace_root: Path) -> None:
    """Validate that no command argument or option value resolves outside workspace_root."""
    root_resolved = workspace_root.resolve(strict=True)
    for arg in args:
        stripped = arg.strip()
        if not stripped:
            continue
        if is_c_drive_path(stripped):
            raise IdeError(
                "command.disallowed",
                f"Argument '{arg}' targets forbidden C: / /mnt/c storage.",
                status=403,
            )
        if stripped.startswith("-") and "=" in stripped:
            _flag, val = stripped.split("=", 1)
            _check_arg_value(val, root_resolved, arg)
            continue
        if stripped.startswith("-") and not stripped.startswith("--") and len(stripped) > 2:
            tail = stripped[2:]
            if (
                tail.startswith(("/", "\\", "~", "."))
                or bool(WINDOWS_DRIVE_RE.match(tail))
                or ".." in tail
                or "/" in tail
                or "\\" in tail
                or ":" in tail
            ):
                _check_arg_value(tail, root_resolved, arg)
            continue
        if not stripped.startswith("-"):
            _check_arg_value(stripped, root_resolved, arg)


def _validate_git_args(
    args: list[str],
    workspace_root: Path,
    *,
    require_subcommand: bool = True,
) -> None:
    subcommand: str | None = None
    for arg in args:
        tok = arg.strip()
        lower = tok.lower()
        # Reject -c / -C (and attached forms like -ccore.sshCommand=... or -C/tmp) and -o.
        if (
            tok in ("-c", "-C", "-o")
            or (tok.startswith("-c") and not tok.startswith("--"))
            or (tok.startswith("-C") and not tok.startswith("--"))
            or (tok.startswith("-o") and not tok.startswith("--"))
        ):
            raise IdeError(
                "command.disallowed",
                f"Git option '{arg}' is not permitted in command_run.",
                status=403,
            )
        for prefix in FORBIDDEN_GIT_OPTION_PREFIXES:
            if lower == prefix or lower.startswith(prefix + "=") or (prefix.endswith("=") and lower.startswith(prefix)):
                raise IdeError(
                    "command.disallowed",
                    f"Git option '{arg}' is not permitted in command_run.",
                    status=403,
                )
        if lower in FORBIDDEN_GIT_SUBCOMMANDS:
            raise IdeError(
                "command.disallowed",
                f"Git subcommand '{arg}' is not permitted in command_run.",
                status=403,
            )
        if require_subcommand and subcommand is None:
            if tok.startswith("-"):
                if lower not in ("--version", "-v"):
                    raise IdeError(
                        "command.disallowed",
                        f"Git pre-subcommand option '{arg}' is not permitted in command_run.",
                        status=403,
                    )
                continue
            subcommand = lower
            if subcommand not in ALLOWED_GIT_SUBCOMMANDS:
                raise IdeError(
                    "command.disallowed",
                    f"Git subcommand '{arg}' is not permitted in command_run.",
                    status=403,
                )
            continue
        if subcommand == "branch":
            if tok in FORBIDDEN_GIT_BRANCH_FLAGS or any(
                lower.startswith(f + "=") for f in FORBIDDEN_GIT_BRANCH_FLAGS if f.startswith("--")
            ):
                raise IdeError(
                    "command.disallowed",
                    f"Mutating git branch option '{arg}' is not permitted in command_run.",
                    status=403,
                )
            if not tok.startswith("-"):
                raise IdeError(
                    "command.disallowed",
                    f"Positional git branch argument '{arg}' is not permitted in command_run.",
                    status=403,
                )

    if require_subcommand and subcommand is None:
        if not any(a.strip().lower() in ("--version", "-v") for a in args):
            raise IdeError(
                "command.disallowed",
                f"Git requires an allow-listed read-only subcommand: {sorted(ALLOWED_GIT_SUBCOMMANDS)}",
                status=403,
            )
    _validate_workspace_arg_paths(args, workspace_root)


def _validate_npm_args(args: list[str], workspace_root: Path) -> None:
    if not args:
        raise IdeError(
            "command.disallowed",
            f"npm requires an allow-listed read-only subcommand: {sorted(ALLOWED_NPM_SUBCOMMANDS)}",
            status=403,
        )
    subcmd: str | None = None
    for arg in args:
        tok = arg.strip()
        lower = tok.lower()
        if lower in FORBIDDEN_NPM_SUBCOMMANDS:
            raise IdeError(
                "command.disallowed",
                f"npm subcommand '{arg}' is not permitted in command_run.",
                status=403,
            )
        if any(
            lower == flag or lower.startswith(flag + "=")
            for flag in ("--prefix", "--global", "-g", "--userconfig", "--globalconfig", "--cache", "--script-shell")
        ):
            raise IdeError(
                "command.disallowed",
                f"npm option '{arg}' is not permitted in command_run.",
                status=403,
            )
        if subcmd is None:
            subcmd = lower
            if subcmd not in ALLOWED_NPM_SUBCOMMANDS:
                raise IdeError(
                    "command.disallowed",
                    f"npm subcommand '{arg}' is not permitted in command_run.",
                    status=403,
                )
    _validate_workspace_arg_paths(args, workspace_root)


def _validate_python_args(args: list[str], workspace_root: Path) -> None:
    if not args:
        raise IdeError(
            "command.disallowed",
            "Interactive python invocation is not permitted in command_run.",
            status=403,
        )
    idx = 0
    while idx < len(args):
        tok = args[idx].strip()
        lower = tok.lower()
        if tok == "-" or lower == "--command" or lower.startswith("--command="):
            raise IdeError(
                "command.disallowed",
                f"Inline or interactive python flag '{args[idx]}' is not permitted in command_run.",
                status=403,
            )
        if tok == "-m":
            mod = args[idx + 1].strip() if idx + 1 < len(args) else ""
            if mod not in ALLOWED_PYTHON_MODULES:
                raise IdeError(
                    "command.disallowed",
                    f"Python module '-m {mod}' is not permitted in command_run.",
                    status=403,
                )
            _validate_workspace_arg_paths(args[:idx], workspace_root)
            mod_args = args[idx + 2 :]
            if mod == "pytest":
                _validate_pytest_args(mod_args, workspace_root)
            else:
                _validate_workspace_arg_paths(mod_args, workspace_root)
            return
        if tok.startswith("-") and not tok.startswith("--"):
            for ch in tok[1:]:
                if ch in ("c", "i", "m"):
                    raise IdeError(
                        "command.disallowed",
                        f"Inline, interactive, or clustered python flag '{args[idx]}' is not permitted in command_run.",
                        status=403,
                    )
        idx += 1
    _validate_workspace_arg_paths(args, workspace_root)


def _validate_node_args(args: list[str], workspace_root: Path) -> None:
    for arg in args:
        tok = arg.strip()
        lower = tok.lower()
        if (
            lower in FORBIDDEN_NODE_FLAGS
            or (tok.startswith("-e") and not tok.startswith("--"))
            or (tok.startswith("-p") and not tok.startswith("--"))
            or (tok.startswith("-r") and not tok.startswith("--"))
            or (tok.startswith("-i") and not tok.startswith("--"))
            or any(
                lower.startswith(f + "=")
                for f in (
                    "--eval",
                    "--print",
                    "--require",
                    "--import",
                    "--loader",
                    "--experimental-loader",
                    "--input-type",
                    "--env-file",
                )
            )
        ):
            raise IdeError(
                "command.disallowed",
                f"Node inline/loader flag '{arg}' is not permitted in command_run.",
                status=403,
            )
    _validate_workspace_arg_paths(args, workspace_root)


def _validate_ruff_args(
    args: list[str],
    workspace_root: Path,
    *,
    require_subcommand: bool = False,
) -> None:
    if require_subcommand:
        if not args or args[0].strip().lower() not in ("check", "version", "--version"):
            raise IdeError(
                "command.disallowed",
                "ruff in command_run only permits 'check' or 'version'.",
                status=403,
            )
    for arg in args:
        tok = arg.strip()
        lower = tok.lower()
        if (
            lower in FORBIDDEN_RUFF_FLAGS
            or (tok.startswith("-o") and not tok.startswith("--"))
            or any(lower.startswith(f + "=") for f in FORBIDDEN_RUFF_FLAGS if f.startswith("--"))
        ):
            raise IdeError(
                "command.disallowed",
                f"Ruff option '{arg}' is not permitted in command_run.",
                status=403,
            )
    _validate_workspace_arg_paths(args, workspace_root)


def _validate_pytest_args(args: list[str], workspace_root: Path) -> None:
    bool_prefix_flags = frozenset({"v", "q", "x", "s", "l", "a", "f"})
    for arg in args:
        tok = arg.strip()
        lower = tok.lower()
        clustered_forbidden = False
        if tok.startswith("-") and not tok.startswith("--") and len(tok) > 1:
            idx = 1
            while idx < len(tok) and tok[idx] in bool_prefix_flags:
                idx += 1
            if idx < len(tok) and tok[idx] in ("c", "o"):
                clustered_forbidden = True
        if (
            tok in ("-c", "-o")
            or (tok.startswith("-c") and not tok.startswith("--"))
            or (tok.startswith("-o") and not tok.startswith("--"))
            or clustered_forbidden
            or any(
                lower == f or lower.startswith(f + "=")
                for f in (
                    "--rootdir",
                    "--basetemp",
                    "--junitxml",
                    "--log-file",
                    "--override-ini",
                    "--confcutdir",
                )
            )
        ):
            raise IdeError(
                "command.disallowed",
                f"pytest option '{arg}' is not permitted in command_run.",
                status=403,
            )
    _validate_workspace_arg_paths(args, workspace_root)


def _validate_cargo_args(args: list[str], workspace_root: Path) -> None:
    if not args:
        raise IdeError(
            "command.disallowed",
            f"cargo requires an allow-listed subcommand: {sorted(ALLOWED_CARGO_SUBCOMMANDS)}",
            status=403,
        )
    first = args[0].strip()
    if first.startswith("+") or first not in ALLOWED_CARGO_SUBCOMMANDS:
        raise IdeError(
            "command.disallowed",
            f"cargo subcommand or option '{args[0]}' is not permitted in command_run.",
            status=403,
        )
    for arg in args[1:]:
        tok = arg.strip()
        lower = tok.lower()
        if (
            tok.startswith("+")
            or tok in ("-Z", "-C", "-exec")
            or (tok.startswith("-Z") and not tok.startswith("--"))
            or (tok.startswith("-C") and not tok.startswith("--"))
            or lower.startswith("-exec=")
            or any(lower == f or lower.startswith(f + "=") for f in FORBIDDEN_CARGO_LONG_FLAGS)
        ):
            raise IdeError(
                "command.disallowed",
                f"cargo option '{arg}' is not permitted in command_run.",
                status=403,
            )
    _validate_workspace_arg_paths(args, workspace_root)


def _validate_go_args(args: list[str], workspace_root: Path) -> None:
    if not args:
        raise IdeError(
            "command.disallowed",
            f"go requires an allow-listed subcommand: {sorted(ALLOWED_GO_SUBCOMMANDS)}",
            status=403,
        )
    subcmd = args[0].strip()
    if subcmd not in ALLOWED_GO_SUBCOMMANDS:
        raise IdeError(
            "command.disallowed",
            f"go subcommand '{args[0]}' is not permitted in command_run.",
            status=403,
        )
    if subcmd == "env":
        for arg in args[1:]:
            tok = arg.strip()
            if tok in ("-json", "--json"):
                continue
            if tok.startswith("-") or "=" in tok or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", tok):
                raise IdeError(
                    "command.disallowed",
                    f"go env option or assignment '{arg}' is not permitted in command_run.",
                    status=403,
                )
        return
    for arg in args[1:]:
        tok = arg.strip()
        if tok.startswith("-"):
            flag_part = tok.lstrip("-")
            flag_name = flag_part.split("=", 1)[0]
            if (
                flag_name == "C"
                or flag_name.lower() in FORBIDDEN_GO_FLAGS
                or (tok.startswith("-C") and not tok.startswith("--"))
            ):
                raise IdeError(
                    "command.disallowed",
                    f"go option '{arg}' is not permitted in command_run.",
                    status=403,
                )
    _validate_workspace_arg_paths(args, workspace_root)


def _validate_rustc_args(args: list[str], workspace_root: Path) -> None:
    if not args:
        raise IdeError(
            "command.disallowed",
            "rustc requires allow-listed read-only inspection flags in command_run.",
            status=403,
        )
    idx = 0
    while idx < len(args):
        tok = args[idx].strip()
        if not tok or tok.startswith("@"):
            raise IdeError(
                "command.disallowed",
                f"rustc argument '{args[idx]}' is not permitted in command_run.",
                status=403,
            )
        if tok in ALLOWED_RUSTC_FLAGS_NO_VAL:
            idx += 1
            continue
        if "=" in tok:
            flag, val = tok.split("=", 1)
            if flag not in ALLOWED_RUSTC_FLAGS_WITH_VAL:
                raise IdeError(
                    "command.disallowed",
                    f"rustc option '{args[idx]}' is not permitted in command_run.",
                    status=403,
                )
            if flag == "--print" and val not in ALLOWED_RUSTC_PRINT_VALUES:
                raise IdeError(
                    "command.disallowed",
                    f"rustc --print value '{val}' is not permitted in command_run.",
                    status=403,
                )
            if flag == "--explain" and not re.fullmatch(r"E[0-9]{4}", val):
                raise IdeError(
                    "command.disallowed",
                    f"rustc --explain code '{val}' is not permitted in command_run.",
                    status=403,
                )
            idx += 1
            continue
        if tok in ALLOWED_RUSTC_FLAGS_WITH_VAL:
            if idx + 1 >= len(args):
                raise IdeError(
                    "command.disallowed",
                    f"rustc option '{tok}' requires a valid value.",
                    status=403,
                )
            val = args[idx + 1].strip()
            if tok == "--print" and val not in ALLOWED_RUSTC_PRINT_VALUES:
                raise IdeError(
                    "command.disallowed",
                    f"rustc --print value '{val}' is not permitted in command_run.",
                    status=403,
                )
            if tok == "--explain" and not re.fullmatch(r"E[0-9]{4}", val):
                raise IdeError(
                    "command.disallowed",
                    f"rustc --explain code '{val}' is not permitted in command_run.",
                    status=403,
                )
            idx += 2
            continue
        raise IdeError(
            "command.disallowed",
            f"rustc argument '{args[idx]}' is not permitted in command_run.",
            status=403,
        )
    _validate_workspace_arg_paths(args, workspace_root)


def run_bounded_command(
    *,
    workspace_root: Path,
    data_dir: Path,
    preset: str,
    args: list[str] | None = None,
    timeout_seconds: int = 60,
) -> dict:
    """Run an allow-listed dev/test command inside workspace_root without a shell."""
    extra = _validate_arg_strings(args or [])
    bounded_timeout = max(1, min(120, int(timeout_seconds)))

    if preset == "unittest":
        _validate_workspace_arg_paths(extra, workspace_root)
        argv = [sys.executable, "-m", "unittest", *(extra or ["discover", "-v"])]
    elif preset == "pytest":
        _validate_pytest_args(extra, workspace_root)
        pytest_bin = shutil.which("pytest")
        argv = [pytest_bin, *extra] if pytest_bin else [sys.executable, "-m", "pytest", *extra]
    elif preset == "ruff":
        _validate_ruff_args(extra, workspace_root, require_subcommand=False)
        argv = ["ruff", "check", "--no-fix", *(extra or ["."])]
    elif preset == "node_test":
        _validate_node_args(extra, workspace_root)
        argv = ["node", "--test", *extra]
    elif preset == "git_log":
        _validate_git_args(extra, workspace_root, require_subcommand=False)
        argv = ["git", *SAFE_GIT_CONFIG_ARGS, "log", "--no-ext-diff", "--no-textconv", "-n", "15", "--oneline", *extra]
    elif preset == "python_check":
        _validate_workspace_arg_paths(extra, workspace_root)
        if extra:
            argv = [sys.executable, "-m", "py_compile", *extra]
        else:
            argv = [sys.executable, "-m", "compileall", "-q", "."]
    elif preset == "custom_safe":
        if not extra:
            raise IdeError(
                "command.invalid_args",
                "custom_safe requires args starting with an allow-listed executable name.",
                status=400,
            )
        exe = extra[0].strip()
        if (
            not exe
            or "/" in exe
            or "\\" in exe
            or not EXECUTABLE_SAFE_RE.match(exe)
            or exe not in ALLOWED_EXECUTABLES
        ):
            raise IdeError(
                "command.disallowed",
                f"Executable '{exe}' is not in the allow-list: {sorted(ALLOWED_EXECUTABLES)}",
                status=403,
            )
        rest = extra[1:]
        if exe == "git":
            _validate_git_args(rest, workspace_root, require_subcommand=True)
        elif exe == "npm":
            _validate_npm_args(rest, workspace_root)
        elif exe in ("python", "python3"):
            _validate_python_args(rest, workspace_root)
        elif exe == "node":
            _validate_node_args(rest, workspace_root)
        elif exe == "ruff":
            _validate_ruff_args(rest, workspace_root, require_subcommand=True)
        elif exe == "pytest":
            _validate_pytest_args(rest, workspace_root)
        elif exe == "cargo":
            _validate_cargo_args(rest, workspace_root)
        elif exe == "go":
            _validate_go_args(rest, workspace_root)
        elif exe == "rustc":
            _validate_rustc_args(rest, workspace_root)
        else:
            raise IdeError(
                "command.disallowed",
                f"Executable '{exe}' is not permitted in command_run.",
                status=403,
            )
        if exe == "git":
            argv = ["git", *SAFE_GIT_CONFIG_ARGS, *_harden_git_subcommand_args(rest)]
        else:
            resolved_exe = sys.executable if exe in ("python", "python3") else exe
            argv = [resolved_exe, *rest]
    else:
        raise IdeError("command.invalid_preset", f"Unsupported command preset: {preset}", status=400)

    extra_env: dict[str, str] | None = None
    strip_env: tuple[str, ...] = ()
    if argv and argv[0] == "git":
        root_resolved = workspace_root.resolve(strict=True)
        parent = root_resolved.parent
        extra_env = {
            "GIT_CEILING_DIRECTORIES": str(parent) if parent != root_resolved else "",
            "GIT_PAGER": "cat",
            "PAGER": "cat",
        }
        strip_env = AMBIENT_GIT_ENV_VARS

    res = _run_subprocess(
        argv,
        cwd=workspace_root,
        data_dir=data_dir,
        timeout_seconds=bounded_timeout,
        max_capture_bytes=MAX_CAPTURE_BYTES,
        extra_env=extra_env,
        strip_env_keys=strip_env,
    )
    exit_code, stdout, stderr, timed_out, duration_ms, tmp_dir = res
    stream_out_trunc = bool(getattr(res, "stdout_truncated", False))
    stream_err_trunc = bool(getattr(res, "stderr_truncated", False))
    if stream_out_trunc:
        out_text = stdout + "\n... [output truncated]\n"
        out_trunc = True
    else:
        out_text, out_trunc = _truncate_text(stdout)
    if stream_err_trunc:
        err_text = stderr + "\n... [output truncated]\n"
        err_trunc = True
    else:
        err_text, err_trunc = _truncate_text(stderr)

    display_cmd = list(argv)
    if display_cmd and display_cmd[0] == sys.executable:
        display_cmd[0] = "python"

    return {
        "ok": True,
        "preset": preset,
        "command": display_cmd,
        "cwd": str(workspace_root),
        "exit_code": exit_code,
        "timed_out": timed_out,
        "duration_ms": duration_ms,
        "stdout": out_text,
        "stderr": err_text,
        "truncated": bool(out_trunc or err_trunc),
        "tmp_dir": str(tmp_dir),
    }


def search_workspace(
    *,
    workspace_root: Path,
    data_dir: Path,
    query: str,
    regex: bool = False,
    case_sensitive: bool = False,
    glob: str | None = None,
    max_results: int = 100,
    rel_path: str = "",
    read_only: bool = False,
) -> dict:
    """Search files in workspace_root using ripgrep when installed, or a pure-Python fallback."""
    if not query:
        raise IdeError("search.invalid", "Search query must be non-empty.", status=400)

    flags = 0 if case_sensitive else re.IGNORECASE
    pattern_text = query if regex else re.escape(query)
    try:
        compiled = re.compile(pattern_text, flags)
    except re.error as exc:
        raise IdeError("search.invalid_regex", f"Invalid regular expression: {exc}", status=400) from exc

    norm_rel, search_target = resolve_workspace_path(
        workspace_root, rel_path, allow_empty=True, forbid_git=True
    )
    if not search_target.exists():
        raise IdeError("path.not_found", f"Search path does not exist: {norm_rel}", status=404)

    limit = max(1, min(500, int(max_results)))
    rg_bin = shutil.which("rg")
    if rg_bin:
        return _search_with_rg(
            rg_bin=rg_bin,
            workspace_root=workspace_root,
            search_target=search_target,
            data_dir=data_dir,
            query=query,
            regex=regex,
            case_sensitive=case_sensitive,
            glob=glob,
            max_results=limit,
            read_only=read_only,
        )

    return _search_with_python(
        workspace_root=workspace_root,
        search_target=search_target,
        query=query,
        compiled=compiled,
        glob=glob,
        max_results=limit,
    )


def _normalize_rg_rel_path(path_text: str) -> str:
    """Normalize a ripgrep result path without stripping leading filename dots."""
    rel = path_text.replace("\\", "/")
    while rel.startswith("./"):
        rel = rel[2:]
    return rel.lstrip("/")


def _rg_line_and_col(lines_obj: dict, submatches: list) -> tuple[str, int]:
    """Decode ripgrep line text and convert the UTF-8 byte offset to a 1-based character column."""
    raw_text = lines_obj.get("text")
    raw_b64 = lines_obj.get("bytes")
    if isinstance(raw_text, str):
        line_bytes = raw_text.encode("utf-8")
        line_text = raw_text
    elif isinstance(raw_b64, str):
        try:
            line_bytes = base64.b64decode(raw_b64)
        except Exception:
            line_bytes = b""
        line_text = line_bytes.decode("utf-8", errors="replace")
    else:
        line_bytes = b""
        line_text = ""

    if submatches and isinstance(submatches[0], dict):
        try:
            byte_start = int(submatches[0].get("start", 0))
        except (TypeError, ValueError):
            byte_start = 0
        clamped = max(0, min(len(line_bytes), byte_start))
        col = len(line_bytes[:clamped].decode("utf-8", errors="replace")) + 1
    else:
        col = 1

    return line_text.rstrip("\r\n"), col


def _matches_search_glob(rel: str, name: str, glob_pattern: str | None) -> bool:
    """Match a workspace-relative POSIX path against an optional positive or negated glob."""
    if not glob_pattern:
        return True
    negated = glob_pattern.startswith("!")
    pattern = glob_pattern[1:] if negated else glob_pattern
    if not pattern:
        return True
    posix_path = PurePosixPath(rel)
    matched = fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(name, pattern)
    if not matched and hasattr(posix_path, "full_match"):
        try:
            matched = posix_path.full_match(pattern)
        except ValueError:
            matched = False
    if not matched and "**/" in pattern:
        collapsed = pattern.replace("**/", "")
        matched = fnmatch.fnmatch(rel, collapsed) or fnmatch.fnmatch(name, collapsed)
    return (not matched) if negated else matched


def _chunk_paths_for_rg(rels: list[str]) -> list[list[str]]:
    """Split file paths into bounded argv batches well below OS ARG_MAX limits."""
    batches: list[list[str]] = []
    current: list[str] = []
    current_chars = 0
    for rel in rels:
        rel_len = len(rel) + 1
        if current and (
            len(current) >= RG_BATCH_MAX_FILES or current_chars + rel_len > RG_BATCH_MAX_CHARS
        ):
            batches.append(current)
            current = []
            current_chars = 0
        current.append(rel)
        current_chars += rel_len
    if current:
        batches.append(current)
    return batches


def _search_with_rg(
    *,
    rg_bin: str,
    workspace_root: Path,
    search_target: Path,
    data_dir: Path,
    query: str,
    regex: bool,
    case_sensitive: bool,
    glob: str | None,
    max_results: int,
    read_only: bool = False,
) -> dict:
    root_resolved = workspace_root.resolve(strict=True)
    deadline = time.monotonic() + DEFAULT_SEARCH_TIMEOUT_SECONDS
    walk_state: dict[str, bool] = {"truncated": False}
    candidate_rels: list[str] = []
    for rel, fpath in _iter_workspace_files(
        root_resolved,
        search_target,
        max_files=MAX_WALK_FILES,
        deadline=deadline,
        state=walk_state,
    ):
        if not _matches_search_glob(rel, fpath.name, glob):
            continue
        try:
            if fpath.stat().st_size > MAX_SEARCH_FILE_BYTES:
                continue
        except OSError:
            continue
        candidate_rels.append(rel)

    if not candidate_rels:
        return {
            "ok": True,
            "query": query,
            "engine": "rg",
            "results": [],
            "total": 0,
            "truncated": bool(walk_state["truncated"]),
        }

    base_argv = [
        rg_bin,
        "--json",
        "--with-filename",
        "--no-follow",
        "--max-filesize",
        "2M",
    ]
    if not regex:
        base_argv.append("--fixed-strings")
    if not case_sensitive:
        base_argv.append("--ignore-case")

    results: list[dict] = []
    truncated = bool(walk_state["truncated"])
    rg_capture_limit = min(MAX_RG_CAPTURE_BYTES, max(512 * 1024, max_results * 4096))

    for batch in _chunk_paths_for_rg(candidate_rels):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            truncated = True
            break
        argv = [*base_argv, "--", query, *batch]
        res = _run_subprocess(
            argv,
            cwd=root_resolved,
            data_dir=data_dir,
            timeout_seconds=remaining,
            max_capture_bytes=rg_capture_limit,
            read_only=read_only,
        )
        exit_code, stdout, stderr, timed_out, _ms, _tmp = res
        if exit_code not in (0, 1) and not timed_out:
            raise IdeError("search.failed", stderr.strip() or "ripgrep search failed.", status=400)
        if timed_out or bool(getattr(res, "stdout_truncated", False)):
            truncated = True

        for raw_line in stdout.splitlines():
            if not raw_line.strip():
                continue
            try:
                event = json.loads(raw_line)
            except json.JSONDecodeError:
                continue
            if event.get("type") != "match":
                continue
            data = event.get("data") or {}
            path_obj = data.get("path") or {}
            path_text = path_obj.get("text") or ""
            if not path_text and isinstance(path_obj.get("bytes"), str):
                try:
                    path_text = base64.b64decode(path_obj["bytes"]).decode("utf-8", errors="replace")
                except Exception:
                    path_text = ""
            if not path_text:
                continue
            rel = _normalize_rg_rel_path(path_text)
            if not rel:
                continue
            try:
                rel, _verified = resolve_workspace_path(
                    root_resolved, rel, allow_empty=False, forbid_git=True
                )
            except IdeError:
                continue
            line_no = int(data.get("line_number") or 1)
            submatches = data.get("submatches") or []
            line_text, col = _rg_line_and_col(data.get("lines") or {}, submatches)
            if len(results) >= max_results:
                truncated = True
                break
            results.append(
                {
                    "file": rel,
                    "line": line_no,
                    "col": col,
                    "preview": line_text[:MAX_PREVIEW_CHARS],
                }
            )
        if len(results) >= max_results or timed_out:
            break

    return {
        "ok": True,
        "query": query,
        "engine": "rg",
        "results": results,
        "total": len(results),
        "truncated": truncated,
    }


def _iter_workspace_files(
    workspace_root: Path,
    target: Path,
    *,
    max_files: int = MAX_WALK_FILES,
    deadline: float | None = None,
    state: dict[str, bool] | None = None,
) -> list[tuple[str, Path]]:
    root_resolved = workspace_root.resolve(strict=True)
    if not target.is_relative_to(root_resolved):
        try:
            target = target.resolve(strict=True)
        except OSError:
            return []

    def _mark_truncated() -> None:
        if state is not None:
            state["truncated"] = True

    def _validate_file(fpath: Path) -> tuple[str, Path] | None:
        try:
            raw_rel = fpath.relative_to(root_resolved).as_posix()
        except ValueError:
            return None
        if not raw_rel or raw_rel == ".":
            return None
        try:
            norm_rel, resolved = resolve_workspace_path(
                root_resolved, raw_rel, allow_empty=False, forbid_git=True
            )
        except IdeError:
            return None
        try:
            st = os.stat(resolved)
        except OSError:
            return None
        if not stat.S_ISREG(st.st_mode):
            return None
        return norm_rel, resolved

    def _is_safe_internal_dir(dpath: Path) -> Path | None:
        try:
            resolved = dpath.resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        if resolved != root_resolved and not resolved.is_relative_to(root_resolved):
            return None
        if resolved != root_resolved:
            rel_parts = resolved.relative_to(root_resolved).parts
            if any(p in SKIP_DIRS or p.lower() == ".git" for p in rel_parts):
                return None
        try:
            _check_sensitive_rocko_path(resolved)
        except IdeError:
            return None
        if not resolved.is_dir():
            return None
        return resolved

    try:
        is_target_file = target.is_file()
    except OSError:
        is_target_file = False
    if is_target_file:
        item = _validate_file(target)
        return [item] if item is not None else []

    start_resolved = _is_safe_internal_dir(target)
    if start_resolved is None:
        return []

    visited_paths: set[Path] = {start_resolved}
    visited_inodes: set[tuple[int, int]] = set()
    try:
        start_st = os.stat(start_resolved)
        if start_st.st_ino:
            visited_inodes.add((start_st.st_dev, start_st.st_ino))
    except OSError:
        pass

    cap = max(1, int(max_files))
    files: list[tuple[str, Path]] = []
    # Queue real directories ahead of symlinked directories so canonical paths take precedence,
    # while still traversing safe internal symlinked directories without cycles.
    real_queue: deque[Path] = deque([target])
    link_queue: deque[Path] = deque()

    while real_queue or link_queue:
        if deadline is not None and time.monotonic() >= deadline:
            _mark_truncated()
            break
        if len(files) >= cap:
            _mark_truncated()
            break
        current_dir = real_queue.popleft() if real_queue else link_queue.popleft()
        try:
            entries = sorted(os.scandir(str(current_dir)), key=lambda e: e.name)
        except OSError:
            continue

        for entry in entries:
            if deadline is not None and time.monotonic() >= deadline:
                _mark_truncated()
                return files
            if len(files) >= cap:
                _mark_truncated()
                return files
            name = entry.name
            if name in SKIP_DIRS or name.lower() == ".git":
                continue
            entry_path = current_dir / name
            try:
                is_link = entry.is_symlink()
            except OSError:
                continue

            if is_link:
                resolved_dir = _is_safe_internal_dir(entry_path)
                if resolved_dir is not None:
                    dir_inode: tuple[int, int] | None = None
                    try:
                        st_d = os.stat(resolved_dir)
                        if st_d.st_ino:
                            dir_inode = (st_d.st_dev, st_d.st_ino)
                    except OSError:
                        dir_inode = None
                    if resolved_dir in visited_paths or (
                        dir_inode is not None and dir_inode in visited_inodes
                    ):
                        continue
                    visited_paths.add(resolved_dir)
                    if dir_inode is not None:
                        visited_inodes.add(dir_inode)
                    link_queue.append(entry_path)
                    continue
                item = _validate_file(entry_path)
                if item is not None:
                    files.append(item)
            else:
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if is_dir:
                    resolved_dir = _is_safe_internal_dir(entry_path)
                    if resolved_dir is None:
                        continue
                    dir_inode = None
                    try:
                        st_d = os.stat(resolved_dir)
                        if st_d.st_ino:
                            dir_inode = (st_d.st_dev, st_d.st_ino)
                    except OSError:
                        dir_inode = None
                    if resolved_dir in visited_paths or (
                        dir_inode is not None and dir_inode in visited_inodes
                    ):
                        continue
                    visited_paths.add(resolved_dir)
                    if dir_inode is not None:
                        visited_inodes.add(dir_inode)
                    real_queue.append(entry_path)
                else:
                    item = _validate_file(entry_path)
                    if item is not None:
                        files.append(item)
    return files


def _search_with_python(
    *,
    workspace_root: Path,
    search_target: Path,
    query: str,
    compiled: re.Pattern[str],
    glob: str | None,
    max_results: int,
    max_files: int = MAX_WALK_FILES,
    timeout_seconds: float = DEFAULT_SEARCH_TIMEOUT_SECONDS,
) -> dict:
    results: list[dict] = []
    deadline = time.monotonic() + max(0.01, float(timeout_seconds))
    walk_state: dict[str, bool] = {"truncated": False}
    candidates = _iter_workspace_files(
        workspace_root,
        search_target,
        max_files=max_files,
        deadline=deadline,
        state=walk_state,
    )
    truncated = bool(walk_state["truncated"])

    for rel, fpath in candidates:
        if time.monotonic() >= deadline:
            truncated = True
            break
        if not _matches_search_glob(rel, fpath.name, glob):
            continue
        try:
            st = fpath.stat()
            if st.st_size > MAX_SEARCH_FILE_BYTES:
                continue
            raw = fpath.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw[:4096]:
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue

        for line_idx, line in enumerate(text.splitlines(), start=1):
            match = compiled.search(line)
            if match is None:
                continue
            if len(results) >= max_results:
                truncated = True
                break
            results.append(
                {
                    "file": rel,
                    "line": line_idx,
                    "col": match.start() + 1,
                    "preview": line[:MAX_PREVIEW_CHARS],
                }
            )
        if len(results) >= max_results:
            break

    return {
        "ok": True,
        "query": query,
        "engine": "python",
        "results": results,
        "total": len(results),
        "truncated": truncated,
    }


def _run_git(
    args: list[str],
    *,
    workspace_root: Path,
    data_dir: Path,
    timeout_seconds: int = 15,
    max_capture_bytes: int = MAX_CAPTURE_BYTES,
    read_only: bool = False,
) -> _SubprocessResult:
    """Run Git strictly scoped to workspace_root with literal pathspecs and disabled repo hooks."""
    root_resolved = workspace_root.resolve(strict=True)
    parent = root_resolved.parent
    extra_env = {
        "GIT_CEILING_DIRECTORIES": str(parent) if parent != root_resolved else "",
        "GIT_LITERAL_PATHSPECS": "1",
    }
    return _run_subprocess(
        ["git", *SAFE_GIT_CONFIG_ARGS, "--literal-pathspecs", *_harden_git_subcommand_args(args)],
        cwd=root_resolved,
        data_dir=data_dir,
        timeout_seconds=timeout_seconds,
        max_capture_bytes=max_capture_bytes,
        extra_env=extra_env,
        strip_env_keys=AMBIENT_GIT_ENV_VARS,
        read_only=read_only,
    )


def _is_git_repo(workspace_root: Path, data_dir: Path, *, read_only: bool = False) -> bool:
    if not shutil.which("git"):
        return False
    root_resolved = workspace_root.resolve(strict=True)
    code, out, _err, timed_out, _ms, _tmp = _run_git(
        ["rev-parse", "--show-toplevel"],
        workspace_root=root_resolved,
        data_dir=data_dir,
        timeout_seconds=10,
        max_capture_bytes=16384,
        read_only=read_only,
    )
    if code != 0 or timed_out:
        return False
    top_text = out.strip()
    if not top_text:
        return False
    try:
        top_resolved = Path(top_text).resolve(strict=True)
    except OSError:
        return False
    return top_resolved == root_resolved


def get_git_status(
    *,
    workspace_root: Path,
    data_dir: Path,
    log_limit: int = 10,
    rel_path: str = "",
    staged: bool = False,
    read_only: bool = False,
) -> dict:
    """Return Git status, recent commits, and optional file diff for workspace_root."""
    root_resolved = workspace_root.resolve(strict=True)
    if not _is_git_repo(root_resolved, data_dir, read_only=read_only):
        return {
            "ok": True,
            "is_git_repo": False,
            "branch": "",
            "ahead": 0,
            "behind": 0,
            "staged": [],
            "unstaged": [],
            "untracked": [],
            "commits": [],
            "diff": "",
        }

    sres = _run_git(
        ["status", "--porcelain=v2", "-z", "--branch", "-uall", "--", "."],
        workspace_root=root_resolved,
        data_dir=data_dir,
        timeout_seconds=15,
        max_capture_bytes=MAX_GIT_STATUS_CAPTURE_BYTES,
        read_only=read_only,
    )
    code, out, err, _to, _ms, _tmp = sres
    if code != 0:
        raise IdeError("git.status_failed", err.strip() or "git status failed.", status=500)

    def _safe_status_path(raw_p: str) -> str | None:
        if not raw_p:
            return None
        try:
            norm_p, _ = resolve_workspace_path(
                root_resolved, raw_p, allow_empty=False, forbid_git=True
            )
            return norm_p
        except IdeError:
            return None

    branch = ""
    ahead = 0
    behind = 0
    staged_items: list[dict] = []
    unstaged_items: list[dict] = []
    untracked_items: list[dict] = []

    records = out.split("\x00")
    idx = 0
    while idx < len(records):
        line = records[idx]
        idx += 1
        if not line:
            continue
        if line.startswith("# branch.head "):
            branch = line[len("# branch.head ") :].strip()
        elif line.startswith("# branch.ab "):
            ab = line[len("# branch.ab ") :].strip().split()
            for token in ab:
                if token.startswith("+"):
                    try:
                        ahead = int(token[1:])
                    except ValueError:
                        pass
                elif token.startswith("-"):
                    try:
                        behind = int(token[1:])
                    except ValueError:
                        pass
        elif line.startswith("1 "):
            parts = line.split(" ", 8)
            if len(parts) >= 9:
                xy = parts[1]
                path = _safe_status_path(parts[8])
                if path:
                    if xy[0] != ".":
                        staged_items.append({"path": path, "status": xy[0]})
                    if xy[1] != ".":
                        unstaged_items.append({"path": path, "status": xy[1]})
        elif line.startswith("2 "):
            parts = line.split(" ", 9)
            if len(parts) >= 10:
                xy = parts[1]
                path_field = _safe_status_path(parts[9])
                if path_field:
                    if xy[0] != ".":
                        staged_items.append({"path": path_field, "status": xy[0]})
                    if xy[1] != ".":
                        unstaged_items.append({"path": path_field, "status": xy[1]})
            # In -z mode, rename/copy records are followed by an extra NUL-terminated origPath.
            idx += 1
        elif line.startswith("u "):
            parts = line.split(" ", 10)
            if len(parts) >= 11:
                path = _safe_status_path(parts[10])
                if path:
                    unstaged_items.append({"path": path, "status": "U"})
        elif line.startswith("? "):
            path = _safe_status_path(line[2:])
            if path:
                untracked_items.append({"path": path, "status": "?"})

    commits: list[dict] = []
    clamped_log = max(0, min(50, int(log_limit)))
    if clamped_log > 0:
        lcode, lout, _lerr, _lto, _lms, _ltmp = _run_git(
            [
                "log",
                "-n",
                str(clamped_log),
                "--pretty=format:%H%x1f%h%x1f%an%x1f%ai%x1f%s",
            ],
            workspace_root=root_resolved,
            data_dir=data_dir,
            timeout_seconds=15,
            max_capture_bytes=256 * 1024,
            read_only=read_only,
        )
        if lcode == 0 and lout.strip():
            for row in lout.splitlines():
                fields = row.split("\x1f")
                if len(fields) == 5:
                    commits.append(
                        {
                            "hash": fields[0],
                            "short_hash": fields[1],
                            "author": fields[2],
                            "date": fields[3],
                            "subject": fields[4],
                        }
                    )

    diff_text = ""
    if rel_path:
        norm_rel, _resolved = resolve_workspace_path(
            root_resolved, rel_path, allow_empty=False, forbid_git=True
        )
        diff_args = ["diff"]
        if staged:
            diff_args.append("--cached")
        diff_args.extend(["--", norm_rel])
        dres = _run_git(
            diff_args,
            workspace_root=root_resolved,
            data_dir=data_dir,
            timeout_seconds=15,
            max_capture_bytes=MAX_GIT_DIFF_CHARS * 4,
            read_only=read_only,
        )
        dcode, dout, _derr, _dto, _dms, _dtmp = dres
        if dcode == 0:
            if bool(getattr(dres, "stdout_truncated", False)) and len(dout) <= MAX_GIT_DIFF_CHARS:
                diff_text = dout + "\n... [output truncated]\n"
            else:
                diff_text, _ = _truncate_text(dout, MAX_GIT_DIFF_CHARS)

    return {
        "ok": True,
        "is_git_repo": True,
        "branch": branch,
        "ahead": ahead,
        "behind": behind,
        "staged": staged_items,
        "unstaged": unstaged_items,
        "untracked": untracked_items,
        "commits": commits,
        "diff": diff_text,
    }


def run_git_action(
    *,
    workspace_root: Path,
    data_dir: Path,
    action: str,
    paths: list[str],
    staged: bool = False,
    read_only: bool = False,
) -> tuple[list[str], str, str]:
    """Perform bounded local-only Git actions (stage, unstage, diff_file, discard_file)."""
    root_resolved = workspace_root.resolve(strict=True)
    if not _is_git_repo(root_resolved, data_dir, read_only=read_only):
        raise IdeError("git.not_a_repo", "Active workspace is not a Git repository.", status=400)

    if not paths:
        raise IdeError("git.invalid_paths", "At least one relative path is required.", status=400)

    clean_paths: list[str] = []
    for raw in paths:
        norm, _resolved = resolve_workspace_path(
            root_resolved, raw, allow_empty=False, forbid_git=True
        )
        clean_paths.append(norm)

    if action == "stage":
        code, _out, err, _to, _ms, _tmp = _run_git(
            ["add", "--", *clean_paths],
            workspace_root=root_resolved,
            data_dir=data_dir,
            timeout_seconds=20,
        )
        if code != 0:
            raise IdeError("git.action_failed", err.strip() or "git add failed.", status=400)
        return clean_paths, "", f"Staged {len(clean_paths)} path(s)."

    if action == "unstage":
        # Check if HEAD exists; on unborn branches use git rm --cached.
        head_code, _ho, _he, _hto, _hms, _htmp = _run_git(
            ["rev-parse", "--verify", "HEAD"],
            workspace_root=root_resolved,
            data_dir=data_dir,
            timeout_seconds=10,
            max_capture_bytes=16384,
        )
        if head_code == 0:
            git_args = ["reset", "HEAD", "--", *clean_paths]
        else:
            git_args = ["rm", "--cached", "-q", "--", *clean_paths]
        code, _out, err, _to, _ms, _tmp = _run_git(
            git_args,
            workspace_root=root_resolved,
            data_dir=data_dir,
            timeout_seconds=20,
        )
        if code != 0:
            raise IdeError("git.action_failed", err.strip() or "git unstage failed.", status=400)
        return clean_paths, "", f"Unstaged {len(clean_paths)} path(s)."

    if action == "diff_file":
        git_args = ["diff"]
        if staged:
            git_args.append("--cached")
        git_args.extend(["--", *clean_paths])
        dres = _run_git(
            git_args,
            workspace_root=root_resolved,
            data_dir=data_dir,
            timeout_seconds=20,
            max_capture_bytes=MAX_GIT_DIFF_CHARS * 4,
            read_only=read_only,
        )
        code, out, err, _to, _ms, _tmp = dres
        out_trunc = bool(getattr(dres, "stdout_truncated", False))
        if code != 0:
            raise IdeError("git.action_failed", err.strip() or "git diff failed.", status=400)
        # If unstaged diff is empty and staged wasn't requested, check staged diff as well.
        if not out.strip() and not staged:
            sres = _run_git(
                ["diff", "--cached", "--", *clean_paths],
                workspace_root=root_resolved,
                data_dir=data_dir,
                timeout_seconds=20,
                max_capture_bytes=MAX_GIT_DIFF_CHARS * 4,
                read_only=read_only,
            )
            scode, sout, _serr, _sto, _sms, _stmp = sres
            if scode == 0 and sout.strip():
                out = sout
                out_trunc = bool(getattr(sres, "stdout_truncated", False))
        if out_trunc and len(out) <= MAX_GIT_DIFF_CHARS:
            bounded = out + "\n... [output truncated]\n"
        else:
            bounded, _ = _truncate_text(out, MAX_GIT_DIFF_CHARS)
        return clean_paths, bounded, f"Diff generated for {len(clean_paths)} path(s)."

    if action == "discard_file":
        code, _out, err, _to, _ms, _tmp = _run_git(
            ["checkout", "--", *clean_paths],
            workspace_root=root_resolved,
            data_dir=data_dir,
            timeout_seconds=20,
        )
        if code != 0:
            raise IdeError("git.action_failed", err.strip() or "git discard failed.", status=400)
        return clean_paths, "", f"Discarded working-tree changes in {len(clean_paths)} path(s)."

    raise IdeError("git.invalid_action", f"Unsupported git action: {action}", status=400)


def check_diagnostics(
    *,
    workspace_root: Path,
    data_dir: Path,
    rel_path: str = "",
    max_files: int = 50,
    read_only: bool = False,
) -> dict:
    """Run syntax and lint checks on Python, JSON, and JS files."""
    limit = max(1, min(200, int(max_files)))
    supported_exts = {".py", ".pyi", ".json", ".js", ".mjs", ".cjs"}
    target_files: list[tuple[str, Path]] = []

    if rel_path:
        norm, target = resolve_workspace_path(
            workspace_root, rel_path, allow_empty=False, forbid_git=True
        )
        if not target.exists():
            raise IdeError("path.not_found", f"Diagnostic target not found: {norm}", status=404)
        if target.is_file():
            try:
                if stat.S_ISREG(os.stat(target).st_mode):
                    target_files.append((norm, target))
            except OSError:
                pass
        else:
            for rel, fpath in _iter_workspace_files(workspace_root, target):
                if fpath.suffix.lower() in supported_exts:
                    target_files.append((rel, fpath))
                    if len(target_files) >= limit:
                        break
    else:
        # Prefer changed git files if repo has modified/untracked supported files.
        if _is_git_repo(workspace_root, data_dir, read_only=read_only):
            gs = get_git_status(
                workspace_root=workspace_root,
                data_dir=data_dir,
                log_limit=0,
                read_only=read_only,
            )
            seen: set[str] = set()
            for bucket in (gs["staged"], gs["unstaged"], gs["untracked"]):
                for item in bucket:
                    p = item["path"]
                    if p in seen:
                        continue
                    seen.add(p)
                    try:
                        norm, fpath = resolve_workspace_path(
                            workspace_root, p, allow_empty=False, forbid_git=True
                        )
                    except IdeError:
                        continue
                    try:
                        is_reg = stat.S_ISREG(os.stat(fpath).st_mode)
                    except OSError:
                        is_reg = False
                    if is_reg and fpath.suffix.lower() in supported_exts:
                        target_files.append((norm, fpath))
                        if len(target_files) >= limit:
                            break
                if len(target_files) >= limit:
                    break

        if not target_files:
            for rel, fpath in _iter_workspace_files(workspace_root, workspace_root):
                if fpath.suffix.lower() in supported_exts:
                    target_files.append((rel, fpath))
                    if len(target_files) >= limit:
                        break

    diagnostics: list[dict] = []
    checked_tools: list[str] = []
    py_files: list[tuple[str, Path]] = []
    json_files: list[tuple[str, Path]] = []
    js_files: list[tuple[str, Path]] = []

    for rel, fpath in target_files:
        suffix = fpath.suffix.lower()
        if suffix in (".py", ".pyi"):
            py_files.append((rel, fpath))
        elif suffix == ".json":
            json_files.append((rel, fpath))
        elif suffix in (".js", ".mjs", ".cjs"):
            js_files.append((rel, fpath))

    if py_files:
        checked_tools.append("python_ast")
        valid_py_rels: list[str] = []
        for rel, fpath in py_files:
            try:
                source, _raw, _sha = read_utf8_file(fpath, max_bytes=MAX_FILE_BYTES)
            except IdeError as exc:
                diagnostics.append(
                    {
                        "file": rel,
                        "line": 1,
                        "col": 1,
                        "severity": "warning" if exc.code == "file.too_large" else "error",
                        "code": "IO-SIZE" if exc.code == "file.too_large" else "IO-UTF8",
                        "message": exc.message,
                    }
                )
                continue
            valid_py_rels.append(rel)
            try:
                ast.parse(source, filename=rel)
            except SyntaxError as exc:
                diagnostics.append(
                    {
                        "file": rel,
                        "line": int(exc.lineno or 1),
                        "col": int(exc.offset or 1),
                        "severity": "error",
                        "code": "PY-SYNTAX",
                        "message": exc.msg or str(exc),
                    }
                )

        ruff_bin = shutil.which("ruff")
        if ruff_bin and valid_py_rels:
            checked_tools.append("ruff")
            rres = _run_subprocess(
                [ruff_bin, "check", "--output-format", "json", "--no-fix", "--", *valid_py_rels],
                cwd=workspace_root,
                data_dir=data_dir,
                timeout_seconds=25,
                max_capture_bytes=MAX_RUFF_CAPTURE_BYTES,
                read_only=read_only,
            )
            rc, rout, rerr, rto, _rms, _rtmp = rres
            rout_trunc = bool(getattr(rres, "stdout_truncated", False))
            if rto:
                raise IdeError(
                    "diagnostics.timeout",
                    "Ruff lint check timed out after 25s; diagnostics are incomplete.",
                    status=504,
                )
            if rout_trunc:
                raise IdeError(
                    "diagnostics.incomplete",
                    "Ruff lint output exceeded capture limit; diagnostics are incomplete.",
                    status=502,
                )
            ruff_items: list | None = None
            if rout.strip():
                try:
                    parsed_ruff = json.loads(rout)
                except json.JSONDecodeError as exc:
                    raise IdeError(
                        "diagnostics.incomplete",
                        f"Ruff returned invalid JSON output; diagnostics are incomplete: {exc}",
                        status=502,
                    ) from exc
                if not isinstance(parsed_ruff, list):
                    raise IdeError(
                        "diagnostics.incomplete",
                        "Ruff returned unexpected JSON payload; diagnostics are incomplete.",
                        status=502,
                    )
                ruff_items = parsed_ruff
            elif rc != 0:
                detail = (rerr or rout).strip() or f"exit code {rc}"
                raise IdeError(
                    "diagnostics.incomplete",
                    f"Ruff lint check failed ({detail}); diagnostics are incomplete.",
                    status=502,
                )

            if ruff_items is not None:
                root_resolved = workspace_root.resolve(strict=True)
                for item in ruff_items:
                    if not isinstance(item, dict):
                        continue
                    fname = str(item.get("filename") or "")
                    try:
                        rel_f = Path(fname).resolve(strict=False).relative_to(root_resolved).as_posix()
                    except ValueError:
                        rel_f = fname
                    loc = item.get("location") or {}
                    code = str(item.get("code") or "RUFF")
                    sev = "error" if code.startswith(("E9", "F82")) else "warning"
                    diagnostics.append(
                        {
                            "file": rel_f,
                            "line": int(loc.get("row") or 1),
                            "col": int(loc.get("column") or 1),
                            "severity": sev,
                            "code": code,
                            "message": str(item.get("message") or ""),
                        }
                    )

    if json_files:
        checked_tools.append("json")
        for rel, fpath in json_files:
            try:
                source, _raw, _sha = read_utf8_file(fpath, max_bytes=MAX_FILE_BYTES)
            except IdeError as exc:
                diagnostics.append(
                    {
                        "file": rel,
                        "line": 1,
                        "col": 1,
                        "severity": "warning" if exc.code == "file.too_large" else "error",
                        "code": "IO-SIZE" if exc.code == "file.too_large" else "IO-UTF8",
                        "message": exc.message,
                    }
                )
                continue
            try:
                json.loads(source)
            except json.JSONDecodeError as exc:
                diagnostics.append(
                    {
                        "file": rel,
                        "line": int(exc.lineno or 1),
                        "col": int(exc.colno or 1),
                        "severity": "error",
                        "code": "JSON-SYNTAX",
                        "message": exc.msg or str(exc),
                    }
                )

    node_bin = shutil.which("node")
    if js_files and node_bin:
        checked_tools.append("node")
        for rel, fpath in js_files:
            nc, _nout, nerr, nto, _nms, _ntmp = _run_subprocess(
                [node_bin, "--check", str(fpath)],
                cwd=workspace_root,
                data_dir=data_dir,
                timeout_seconds=10,
                max_capture_bytes=MAX_CAPTURE_BYTES,
                read_only=read_only,
            )
            if nto:
                raise IdeError(
                    "diagnostics.timeout",
                    f"JavaScript syntax check timed out on '{rel}' after 10s; diagnostics are incomplete.",
                    status=504,
                )
            if nc != 0:
                line_no = 1
                msg = "JavaScript syntax error"
                for err_line in nerr.splitlines():
                    m = re.search(r":(\d+)$", err_line.strip())
                    if m:
                        line_no = int(m.group(1))
                    if "SyntaxError:" in err_line:
                        msg = err_line.strip()
                diagnostics.append(
                    {
                        "file": rel,
                        "line": line_no,
                        "col": 1,
                        "severity": "error",
                        "code": "JS-SYNTAX",
                        "message": msg,
                    }
                )

    error_count = sum(1 for d in diagnostics if d["severity"] == "error")
    warning_count = sum(1 for d in diagnostics if d["severity"] != "error")
    return {
        "ok": True,
        "checked_files": len(target_files),
        "checked_tools": checked_tools,
        "diagnostics": diagnostics,
        "error_count": error_count,
        "warning_count": warning_count,
    }


def _resolve_process_token_path(token: str, proc_cwd: Path | None) -> Path | None:
    if not token or token.startswith("-"):
        return None
    cand = Path(token)
    if not cand.is_absolute():
        if proc_cwd is None:
            return None
        cand = proc_cwd / cand
    try:
        return cand.resolve(strict=False)
    except OSError:
        return None


def _matches_openvscode_entrypoint(
    candidate: Path | None, install_resolved: Path, binary_resolved: Path
) -> bool:
    if candidate is None:
        return False
    if candidate == binary_resolved:
        return True
    try:
        rel_parts = candidate.relative_to(install_resolved).parts
    except ValueError:
        return False
    if not rel_parts:
        return False
    if rel_parts[-1] == "openvscode-server":
        return True
    if len(rel_parts) >= 2 and rel_parts[-2:] == ("out", "server-main.js"):
        return True
    if rel_parts[-1] == "server-main.js":
        return True
    return False


def _verify_openvscode_argv(
    argv_tokens: list[str],
    *,
    exe_path: Path | None,
    proc_cwd: Path | None,
    install_resolved: Path,
    binary_resolved: Path,
) -> bool:
    if not argv_tokens:
        return False
    if exe_path is not None and exe_path == binary_resolved:
        return True

    idx = 0
    # Unwrap leading `env [VAR=VAL ...]` wrapper if present.
    if Path(argv_tokens[0]).name == "env":
        idx = 1
        while idx < len(argv_tokens):
            tok = argv_tokens[idx]
            if tok.startswith("-") or "=" in tok:
                idx += 1
                continue
            break
    if idx >= len(argv_tokens):
        return False

    cmd_tok = argv_tokens[idx]
    cmd_path = _resolve_process_token_path(cmd_tok, proc_cwd)
    if _matches_openvscode_entrypoint(cmd_path, install_resolved, binary_resolved):
        return True

    cmd_name = Path(cmd_tok).name.lower()
    is_node = cmd_name in ("node", "nodejs")
    is_shell = cmd_name in ("sh", "bash", "dash", "zsh")
    is_python = cmd_name == "python" or cmd_name.startswith("python3")
    if not (is_node or is_shell or is_python):
        return False

    # Inspect the script argument executed by the interpreter; stop on inline code flags.
    stop_flags = {"-c", "-e", "--eval", "-p", "--print", "-m"}
    arg_idx = idx + 1
    while arg_idx < len(argv_tokens):
        tok = argv_tokens[arg_idx]
        if tok == "--":
            arg_idx += 1
            break
        if tok in stop_flags:
            return False
        if tok.startswith("-"):
            arg_idx += 1
            continue
        break
    if arg_idx >= len(argv_tokens):
        return False

    script_path = _resolve_process_token_path(argv_tokens[arg_idx], proc_cwd)
    if is_python:
        return script_path is not None and script_path == binary_resolved
    return _matches_openvscode_entrypoint(script_path, install_resolved, binary_resolved)


def _is_pid_alive(pid: int) -> bool:
    """Return True if pid refers to a live process without sending Windows console signals."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not handle:
                return False
            try:
                exit_code = ctypes.c_ulong(0)
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return exit_code.value == STILL_ACTIVE
                return True
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _is_verified_openvscode_pid(
    pid: int, install_dir: Path, binary_path: Path, data_dir: Path, *, read_only: bool = False
) -> bool:
    """Verify pid is alive, non-zombie, and actually runs OpenVSCode Server from install_dir."""
    if not _is_pid_alive(pid):
        return False

    install_resolved = install_dir.resolve(strict=False)
    binary_resolved = binary_path.resolve(strict=False)
    proc_dir = Path("/proc") / str(pid)

    if proc_dir.is_dir():
        try:
            stat_text = (proc_dir / "stat").read_text(encoding="ascii", errors="replace")
        except OSError:
            return False
        rparen = stat_text.rfind(")")
        if rparen == -1:
            return False
        rest = stat_text[rparen + 2 :].split()
        if not rest or rest[0] in ("Z", "X", "x"):
            return False

        try:
            raw_cmdline = (proc_dir / "cmdline").read_bytes()
        except OSError:
            return False
        argv_tokens = [
            part.decode("utf-8", errors="replace")
            for part in raw_cmdline.split(b"\x00")
            if part
        ]
        if not argv_tokens:
            return False

        exe_path: Path | None = None
        try:
            exe_path = Path(os.readlink(str(proc_dir / "exe"))).resolve(strict=False)
        except OSError:
            exe_path = None

        proc_cwd: Path | None = None
        try:
            proc_cwd = Path(os.readlink(str(proc_dir / "cwd"))).resolve(strict=False)
        except OSError:
            proc_cwd = None

        return _verify_openvscode_argv(
            argv_tokens,
            exe_path=exe_path,
            proc_cwd=proc_cwd,
            install_resolved=install_resolved,
            binary_resolved=binary_resolved,
        )

    ps_bin = shutil.which("ps")
    if not ps_bin:
        return False
    try:
        sub_cwd = data_dir if data_dir.is_dir() else Path.cwd()
        pcode, pout, _perr, pto, _pms, _ptmp = _run_subprocess(
            [ps_bin, "-p", str(pid), "-o", "stat=,args="],
            cwd=sub_cwd,
            data_dir=data_dir,
            timeout_seconds=5,
            max_capture_bytes=16384,
            read_only=read_only,
        )
    except IdeError:
        return False
    if pto or pcode != 0 or not pout.strip():
        return False
    parts = pout.strip().split(None, 1)
    if len(parts) < 2 or "Z" in parts[0]:
        return False
    return _verify_openvscode_argv(
        parts[1].split(),
        exe_path=None,
        proc_cwd=None,
        install_resolved=install_resolved,
        binary_resolved=binary_resolved,
    )


def probe_vscode_server_status(data_dir: Path, *, read_only: bool = False) -> dict:
    """Probe optional Stage 2 MIT OpenVSCode Server status without downloading anything."""
    env_dir = os.environ.get("ROCKO_OPENVSCODE_DIR", "").strip()
    if env_dir and not is_c_drive_path(env_dir):
        install_dir = Path(env_dir)
    else:
        install_dir = data_dir / "openvscode"

    candidates = [
        install_dir / "bin" / "openvscode-server",
        install_dir / "openvscode-server",
    ]
    binary_path = ""
    binary_file: Path | None = None
    for cand in candidates:
        if cand.is_file():
            binary_path = str(cand)
            binary_file = cand
            break

    installed = bool(binary_path)
    running = False
    pid_file = install_dir / "server.pid"
    if installed and binary_file is not None and pid_file.is_file():
        try:
            pid = int(pid_file.read_text(encoding="utf-8").strip())
            running = _is_verified_openvscode_pid(
                pid, install_dir, binary_file, data_dir, read_only=read_only
            )
        except (ValueError, OSError):
            running = False

    node_bin = shutil.which("node")
    node_available = bool(node_bin)
    node_version = ""
    if node_bin:
        try:
            sub_cwd = data_dir if data_dir.is_dir() else Path.cwd()
            nc, nout, _nerr, nto, _nms, _ntmp = _run_subprocess(
                [node_bin, "--version"],
                cwd=sub_cwd,
                data_dir=data_dir,
                timeout_seconds=5,
                read_only=read_only,
            )
            if not nto and nc == 0:
                node_version = nout.strip()
        except IdeError:
            node_available = False

    if running:
        message = "Stage 2 OpenVSCode Server is installed and running from portable storage."
    elif installed:
        message = "Stage 2 OpenVSCode Server is installed on portable storage and ready to launch opt-in."
    else:
        message = (
            "Stage 2 OpenVSCode Power Pack is optional and not installed. "
            "Stage 1 Canvas IDE is fully functional with zero extra dependencies."
        )

    setup_steps = [
        f"Download an official MIT openvscode-server release archive manually into portable storage at {install_dir} (never on C:).",
        "Verify Node.js runtime compatibility and configure Open VSX Registry for open-source extensions.",
        "Launch openvscode-server bound strictly to localhost when full desktop-class LSP extensions are needed.",
        "Stage 1 Rocko Code IDE remains zero-bloat and never auto-downloads binaries or extensions.",
    ]

    sandbox_note = (
        "Stage 1 Canvas UI runs inside Agent Rocko's opaque-origin sandboxed iframe "
        "(connect-src 'none', no eval, no innerHTML) and communicates solely over "
        "rocko-app-bridge v1. Stage 2 OpenVSCode Server is strictly opt-in and runs out-of-band on E:."
    )

    return {
        "ok": True,
        "stage": "stage_2_optional",
        "installed": installed,
        "running": running,
        "install_dir": str(install_dir),
        "binary_path": binary_path,
        "node_available": node_available,
        "node_version": node_version,
        "extension_registry": "Open VSX Registry",
        "license": "MIT",
        "auto_download": False,
        "message": message,
        "setup_steps": setup_steps,
        "sandbox_note": sandbox_note,
    }
