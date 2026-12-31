"""Workspace path containment, atomic I/O, hashing, and diff helpers for Rocko Code IDE."""

from __future__ import annotations

import codecs
import difflib
import errno
import hashlib
import os
import re
import stat
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

DEFAULT_ALLOWED_ROOTS = ("/var/lib/agent-rocko/workspaces",)

APP_INSTALL_ROOT = Path(__file__).resolve().parent.parent

SKIP_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "__pycache__",
        ".pytest_cache",
    }
)

SENSITIVE_ROCKO_SUBPATHS = frozenset(
    {
        "secrets",
        "credentials",
        "auth",
        "tokens",
        "keys",
        ".ssh",
        "cli-sign-in.json",
        "apps",
        "components",
        "optional_ecosystem_packs",
        "state",
        "guardian-state",
        "models",
        "config",
    }
)

WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
C_DRIVE_RE = re.compile(r"^(?:\\\\\?\\|//\?/)?[cC]:")
MNT_C_RE = re.compile(r"^/mnt/c(?:/|$)", re.IGNORECASE)
BARE_MNT_DRIVE_RE = re.compile(r"^/mnt/[a-zA-Z]/?$")
BARE_WIN_DRIVE_RE = re.compile(r"^[a-zA-Z]:[/\\]?$")

EXT_TO_LANGUAGE = {
    "py": "python",
    "pyi": "python",
    "pyw": "python",
    "js": "javascript",
    "mjs": "javascript",
    "cjs": "javascript",
    "jsx": "javascript",
    "ts": "typescript",
    "mts": "typescript",
    "cts": "typescript",
    "tsx": "typescript",
    "rs": "rust",
    "json": "json",
    "jsonc": "json",
    "html": "html",
    "htm": "html",
    "xml": "html",
    "svg": "html",
    "css": "css",
    "scss": "css",
    "less": "css",
    "md": "markdown",
    "markdown": "markdown",
    "sh": "bash",
    "bash": "bash",
    "zsh": "bash",
    "env": "bash",
    "yml": "yaml",
    "yaml": "yaml",
    "toml": "yaml",
    "ini": "yaml",
    "cfg": "yaml",
    "sql": "sql",
    "go": "go",
}

MAX_DIFF_CHARS = 32768
MAX_READ_CHARS = 180000
MAX_FILE_BYTES = 4 * 1024 * 1024
MAX_READ_FILE_BYTES = 32 * 1024 * 1024
READ_CHUNK_BYTES = 65536

_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: dict[str, threading.Lock] = {}


class IdeError(Exception):
    """Structured error returned to the host / Canvas bridge."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int = 400,
        current_revision: int | None = None,
        current_sha256: str | None = None,
        diff_preview: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = 409 if code == "file.conflict" else status
        self.current_revision = current_revision
        self.current_sha256 = current_sha256
        self.diff_preview = diff_preview

    def to_response(self) -> dict:
        err: dict = {
            "code": self.code,
            "message": self.message,
            "status": self.status,
        }
        if self.current_revision is not None:
            err["current_revision"] = self.current_revision
        if self.current_sha256 is not None:
            err["current_sha256"] = self.current_sha256
        if self.diff_preview is not None:
            err["diff_preview"] = self.diff_preview
        return {"ok": False, "error": err}


def _has_control_chars(raw: str) -> bool:
    for ch in raw:
        code = ord(ch)
        if code < 32 or code == 127:
            return True
    return False


def is_c_drive_path(raw: str) -> bool:
    """Return True if a path targets Windows C: or WSL /mnt/c."""
    text = raw.strip()
    if not text:
        return False
    normalized = text.replace("\\", "/")
    if C_DRIVE_RE.match(normalized):
        return True
    if MNT_C_RE.match(normalized):
        return True
    if re.search(r"(^|/)[cC]:", normalized):
        return True
    return False


def _is_broad_forbidden_root(raw: str, resolved: Path) -> bool:
    """Return True if a candidate allowed root is too broad (drive root or Rocko state root)."""
    norm = raw.strip().replace("\\", "/")
    if norm in ("/", "") or BARE_MNT_DRIVE_RE.match(norm) or BARE_WIN_DRIVE_RE.match(norm):
        return True
    res_norm = str(resolved).replace("\\", "/")
    if res_norm in ("/", "") or BARE_MNT_DRIVE_RE.match(res_norm) or BARE_WIN_DRIVE_RE.match(res_norm):
        return True
    rocko_root = Path("/var/lib/agent-rocko").resolve(strict=False)
    if resolved == rocko_root:
        return True
    ar_state = os.environ.get("AR_STATE_ROOT", "").strip()
    if ar_state and resolved == Path(ar_state).resolve(strict=False):
        return True
    return False


def get_allowed_roots() -> list[Path]:
    """Return configured allowed workspace roots (excluding C:, drive roots, and Rocko internals)."""
    env_val = os.environ.get("ROCKO_IDE_ALLOWED_ROOTS", "").strip()
    raw_items: Iterable[str]
    if env_val:
        raw_items = [item.strip() for item in env_val.split(os.pathsep) if item.strip()]
    else:
        raw_items = DEFAULT_ALLOWED_ROOTS

    roots: list[Path] = []
    seen: set[str] = set()
    for item in raw_items:
        if _has_control_chars(item) or is_c_drive_path(item):
            continue
        p = Path(item)
        try:
            resolved = p.resolve(strict=False)
        except OSError:
            continue
        key = str(resolved)
        if is_c_drive_path(key) or _is_broad_forbidden_root(item, resolved):
            continue
        if key not in seen:
            seen.add(key)
            roots.append(resolved)
    return roots


def _check_sensitive_rocko_path(resolved: Path) -> None:
    """Block sensitive Agent Rocko secret/auth/state/apps internals and Core source trees."""
    parts_lower = [part.lower() for part in resolved.parts]
    if "cli-sign-in.json" in parts_lower:
        raise IdeError(
            "path.forbidden",
            "Access to Agent Rocko sign-in credentials is forbidden.",
            status=403,
        )

    # Never allow access to Agent Rocko Core source / install directories.
    if "agentrocko" in parts_lower:
        raise IdeError(
            "path.forbidden",
            "Access to Agent Rocko Core source or install directory is forbidden.",
            status=403,
        )

    for env_root_key in ("AGENT_ROCKO_ROOT", "AR_INSTALL_ROOT"):
        env_root_val = os.environ.get(env_root_key, "").strip()
        if env_root_val:
            env_root = Path(env_root_val).resolve(strict=False)
            if resolved == env_root or resolved.is_relative_to(env_root):
                raise IdeError(
                    "path.forbidden",
                    "Access to Agent Rocko Core install directory is forbidden.",
                    status=403,
                )

    # Never allow self-modification of this app's own install directory.
    if resolved == APP_INSTALL_ROOT or resolved.is_relative_to(APP_INSTALL_ROOT):
        raise IdeError(
            "path.forbidden",
            "Access to Rocko Code IDE's own install directory is forbidden.",
            status=403,
        )

    # Protect Agent Rocko host state roots (allow only explicit workspaces/<project> subdirectories).
    state_roots = [Path("/var/lib/agent-rocko").resolve(strict=False)]
    ar_state = os.environ.get("AR_STATE_ROOT", "").strip()
    if ar_state:
        state_roots.append(Path(ar_state).resolve(strict=False))

    for rocko_root in state_roots:
        if resolved == rocko_root:
            raise IdeError(
                "path.forbidden",
                "Cannot open Agent Rocko state root directly; choose an authorized project workspace.",
                status=403,
            )
        if resolved.is_relative_to(rocko_root):
            rel_parts = resolved.relative_to(rocko_root).parts
            if not rel_parts:
                raise IdeError(
                    "path.forbidden",
                    "Cannot open Agent Rocko state root directly; choose an authorized project workspace.",
                    status=403,
                )
            first = rel_parts[0].lower()
            if first in SENSITIVE_ROCKO_SUBPATHS or first != "workspaces":
                raise IdeError(
                    "path.forbidden",
                    f"Access to protected Agent Rocko internal '{rel_parts[0]}' is forbidden.",
                    status=403,
                )
            if len(rel_parts) == 1:
                raise IdeError(
                    "path.forbidden",
                    "Cannot open the workspaces container directly; choose a project subdirectory.",
                    status=403,
                )


def validate_workspace_root(raw_path: str) -> Path:
    """Validate and resolve a workspace root directory against strict containment rules."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise IdeError("path.invalid", "Workspace path must be a non-empty string.", status=400)
    if _has_control_chars(raw_path):
        raise IdeError("path.invalid", "Workspace path contains forbidden control characters.", status=400)
    if is_c_drive_path(raw_path):
        raise IdeError(
            "path.forbidden",
            "Paths on C: or /mnt/c are strictly forbidden; use portable storage or /var/lib/agent-rocko.",
            status=403,
        )

    normalized = raw_path.strip().replace("\\", "/")
    if ".." in Path(normalized).parts:
        raise IdeError("path.traversal", "Path traversal ('..') is forbidden.", status=403)

    candidate = Path(normalized)
    if not candidate.is_absolute():
        raise IdeError("path.invalid", "Workspace path must be an absolute path.", status=400)

    if not candidate.exists():
        raise IdeError("workspace.not_found", f"Workspace path does not exist: {raw_path}", status=404)

    try:
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise IdeError("workspace.invalid", f"Unable to resolve workspace path: {exc}", status=400) from exc

    if not resolved.is_dir():
        raise IdeError("workspace.not_dir", f"Workspace path is not a directory: {raw_path}", status=400)

    if is_c_drive_path(str(resolved)):
        raise IdeError(
            "path.forbidden",
            "Resolved workspace path targets C: or /mnt/c, which is strictly forbidden.",
            status=403,
        )

    if any(part.lower() == ".git" for part in resolved.parts):
        raise IdeError("path.forbidden", "Cannot open a .git directory as a workspace.", status=403)

    _check_sensitive_rocko_path(resolved)

    allowed_roots = get_allowed_roots()
    if not any(resolved == root or resolved.is_relative_to(root) for root in allowed_roots):
        roots_text = ", ".join(str(r) for r in allowed_roots) or "(none)"
        raise IdeError(
            "path.outside_allowed_roots",
            f"Workspace '{resolved}' is outside allowed roots: {roots_text}",
            status=403,
        )

    return resolved


def normalize_rel_path(rel_path: str, *, allow_empty: bool = False) -> str:
    """Validate and normalize a workspace-relative POSIX path."""
    if not isinstance(rel_path, str):
        raise IdeError("path.invalid", "rel_path must be a string.", status=400)
    if _has_control_chars(rel_path):
        raise IdeError("path.invalid", "Path contains forbidden control characters.", status=400)
    if is_c_drive_path(rel_path):
        raise IdeError("path.forbidden", "C: and /mnt/c paths are strictly forbidden.", status=403)

    cleaned = rel_path.strip().replace("\\", "/")
    if cleaned in ("", "."):
        if allow_empty:
            return ""
        raise IdeError("path.invalid", "rel_path must not be empty.", status=400)

    if cleaned.startswith("/"):
        raise IdeError("path.invalid", "rel_path must be relative to the active workspace.", status=400)

    parts = [p for p in cleaned.split("/") if p not in ("", ".")]
    if not parts:
        if allow_empty:
            return ""
        raise IdeError("path.invalid", "rel_path must not be empty.", status=400)

    for part in parts:
        if part == "..":
            raise IdeError("path.traversal", "Path traversal ('..') is forbidden.", status=403)
        if os.name == "nt" and (
            ":" in part or part.endswith((" ", "."))
            or (os.path.isreserved(part) if hasattr(os.path, "isreserved") else Path(part).is_reserved())
        ):
            raise IdeError("path.forbidden", "Reserved Windows path component.", status=403)
        if WINDOWS_DRIVE_RE.match(part):
            raise IdeError("path.forbidden", "Drive prefixes are forbidden in rel_path.", status=403)

    return "/".join(parts)


def _check_forbidden_git_path(resolved: Path, root_resolved: Path) -> None:
    """Block resolved paths that land on or inside any .git metadata path."""
    try:
        rel_parts = resolved.relative_to(root_resolved).parts
    except ValueError:
        rel_parts = resolved.parts
    if any(part.lower() == ".git" for part in rel_parts):
        raise IdeError(
            "path.forbidden_git",
            "Direct access to .git internals is forbidden; use git_status or git_action.",
            status=403,
        )


def resolve_workspace_path(
    workspace_root: Path,
    rel_path: str,
    *,
    allow_empty: bool = False,
    forbid_git: bool = True,
    follow_final_symlink: bool = True,
) -> tuple[str, Path]:
    """Resolve a relative path strictly inside workspace_root, blocking symlink escapes and .git."""
    root_resolved = workspace_root.resolve(strict=True)
    norm = normalize_rel_path(rel_path, allow_empty=allow_empty)
    if norm == "":
        return "", root_resolved

    parts = norm.split("/")
    if forbid_git and any(part.lower() == ".git" for part in parts):
        raise IdeError(
            "path.forbidden_git",
            "Direct access to .git internals is forbidden; use git_status or git_action.",
            status=403,
        )

    def _validate_resolved_target(candidate_resolved: Path, *, is_symlink_step: bool) -> None:
        if candidate_resolved != root_resolved and not candidate_resolved.is_relative_to(root_resolved):
            if is_symlink_step:
                raise IdeError(
                    "path.symlink_escape",
                    f"Symlink '{norm}' escapes the active workspace root.",
                    status=403,
                )
            raise IdeError(
                "path.outside_workspace",
                f"Resolved path '{norm}' escapes the active workspace root.",
                status=403,
            )
        if forbid_git:
            _check_forbidden_git_path(candidate_resolved, root_resolved)
        _check_sensitive_rocko_path(candidate_resolved)

    # Walk every parent prefix to detect symlink escapes and .git redirects even before target exists.
    parent_parts = parts[:-1]
    leaf = parts[-1]
    cursor = root_resolved
    for part in parent_parts:
        cursor = cursor / part
        if cursor.is_symlink():
            try:
                link_resolved = cursor.resolve(strict=False)
            except (OSError, RuntimeError) as exc:
                raise IdeError("path.symlink_escape", f"Invalid symlink: {exc}", status=403) from exc
            _validate_resolved_target(link_resolved, is_symlink_step=True)

    try:
        parent_resolved = cursor.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        raise IdeError("path.invalid", f"Failed to resolve parent path for '{norm}': {exc}", status=400) from exc
    _validate_resolved_target(parent_resolved, is_symlink_step=False)

    entry = parent_resolved / leaf
    if entry.is_symlink():
        try:
            link_resolved = entry.resolve(strict=False)
        except (OSError, RuntimeError) as exc:
            raise IdeError("path.symlink_escape", f"Invalid symlink: {exc}", status=403) from exc
        _validate_resolved_target(link_resolved, is_symlink_step=True)
        if not follow_final_symlink:
            _validate_resolved_target(entry, is_symlink_step=False)
            return norm, entry
        return norm, link_resolved

    if not follow_final_symlink:
        _validate_resolved_target(entry, is_symlink_step=False)
        return norm, entry

    try:
        resolved = entry.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        raise IdeError("path.invalid", f"Failed to resolve path '{norm}': {exc}", status=400) from exc
    _validate_resolved_target(resolved, is_symlink_step=False)
    return norm, resolved


@contextmanager
def guarded_write_target(root: Path, rel_path: str, *, mkdir: bool) -> Iterator[Path | None]:
    """Validate before creating anything. Keep Linux I/O pinned to the checked parent."""
    parts = normalize_rel_path(rel_path).split("/")
    if len(parts) - 1 > 32 or any(
        len(os.fsencode(p)) > 255 or ":" in p or p.endswith((" ", ".")) for p in parts
    ):
        raise IdeError("path.invalid", "Invalid component or more than 32 parent directories.")
    target = root.joinpath(*parts)
    _check_forbidden_git_path(target, root)
    prefix = root
    for part in parts:
        prefix = prefix / part
        _check_sensitive_rocko_path(prefix)

    fd = None
    cursor = root
    try:
        try:
            # A directory handle prevents a swapped prefix from redirecting later operations.
            if Path("/proc/self/fd").is_dir() and hasattr(os, "O_NOFOLLOW"):
                flags = os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_PATH", os.O_RDONLY)
                fd = os.open(root, flags)
                cursor = Path(f"/proc/self/fd/{fd}")
            for index, part in enumerate(parts):
                if cursor.resolve(strict=True) != root.joinpath(*parts[:index]):
                    raise IdeError("path.outside_workspace", "Write parent changed.", status=403)
                entry = cursor / part
                leaf = index == len(parts) - 1
                try:
                    info = entry.lstat()
                except FileNotFoundError:
                    if leaf:
                        break
                    if not mkdir:
                        entry = None
                        break
                    try:
                        entry.mkdir()
                    except FileExistsError:
                        pass
                    info = entry.lstat()
                attributes = getattr(info, "st_file_attributes", 0)
                if stat.S_ISLNK(info.st_mode) or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    raise IdeError("path.symlink", "Links are forbidden with create_parents.", status=403)
                if leaf:
                    if stat.S_ISDIR(info.st_mode):
                        raise IdeError("file.is_directory", f"Cannot write over directory: {rel_path}")
                    break
                if not stat.S_ISDIR(info.st_mode):
                    raise IdeError("path.not_dir", f"Not a directory: {part}")
                if fd is not None:
                    child = os.open(part, flags, dir_fd=fd)
                    os.close(fd)
                    fd = child
                    cursor = Path(f"/proc/self/fd/{fd}")
                else:
                    cursor = entry
        except OSError as exc:
            raise IdeError("path.invalid", f"Cannot prepare write path: {exc}", status=403) from exc
        yield entry
    finally:
        if fd is not None:
            os.close(fd)


def _get_thread_lock(key: str) -> threading.Lock:
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _THREAD_LOCKS[key] = lock
        return lock


@contextmanager
def file_mutation_lock(data_dir: Path, *paths: Path) -> Iterator[None]:
    """Serialize file mutations across threads and processes using per-target lock files off C:."""
    keys = sorted({os.path.normpath(str(p)) for p in paths})
    if not keys:
        yield
        return

    locks_dir = (Path(data_dir) / "locks").resolve(strict=False)
    if is_c_drive_path(str(locks_dir)):
        locks_dir = ensure_safe_tmp_dir(Path(data_dir)) / "locks"
    locks_dir.mkdir(parents=True, exist_ok=True)

    acquired_thread_locks: list[threading.Lock] = []
    opened_files: list[Any] = []
    try:
        for key in keys:
            tlock = _get_thread_lock(key)
            tlock.acquire()
            acquired_thread_locks.append(tlock)

            digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
            lock_path = locks_dir / f"{digest}.lock"
            fh = open(lock_path, "a+b")
            opened_files.append(fh)
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        for fh in reversed(opened_files):
            try:
                if fcntl is not None:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                fh.close()
            except OSError:
                pass
        for tlock in reversed(acquired_thread_locks):
            tlock.release()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def detect_language(rel_path: str) -> str:
    base = Path(rel_path).name.lower()
    if base in ("makefile", "dockerfile"):
        return "bash"
    if "." in base:
        ext = base.rsplit(".", 1)[-1]
        return EXT_TO_LANGUAGE.get(ext, "plaintext")
    return "plaintext"


def _open_regular_file(path: Path) -> tuple[int, os.stat_result]:
    """Open path non-blockingly and verify via fstat that it is a regular file."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), flags)
    except FileNotFoundError as exc:
        raise IdeError("file.not_found", f"File not found: {path.name}", status=404) from exc
    except IsADirectoryError as exc:
        raise IdeError("file.is_directory", f"Path is a directory, not a file: {path.name}", status=400) from exc
    except OSError as exc:
        if exc.errno == errno.ENXIO:
            try:
                st_check = os.lstat(path)
                if not stat.S_ISREG(st_check.st_mode):
                    raise IdeError(
                        "file.not_regular",
                        f"Path is not a regular file: {path.name}",
                        status=400,
                    ) from exc
            except IdeError:
                raise
            except OSError:
                pass
        raise IdeError("file.read_failed", f"Could not read file: {exc}", status=500) from exc

    try:
        st = os.fstat(fd)
    except OSError as exc:
        os.close(fd)
        raise IdeError("file.read_failed", f"Could not stat file: {exc}", status=500) from exc

    if stat.S_ISDIR(st.st_mode):
        os.close(fd)
        raise IdeError("file.is_directory", f"Path is a directory, not a file: {path.name}", status=400)
    if not stat.S_ISREG(st.st_mode):
        os.close(fd)
        raise IdeError(
            "file.not_regular",
            f"Path is not a regular file: {path.name}",
            status=400,
        )
    return fd, st


def read_utf8_file(path: Path, *, max_bytes: int = MAX_FILE_BYTES) -> tuple[str, bytes, str]:
    """Read a regular UTF-8 text file within max_bytes, rejecting special and binary files."""
    fd, st = _open_regular_file(path)
    try:
        if st.st_size > max_bytes:
            raise IdeError(
                "file.too_large",
                f"File '{path.name}' ({st.st_size} bytes) exceeds maximum supported size ({max_bytes} bytes).",
                status=413,
            )

        buf = bytearray()
        while True:
            chunk = os.read(fd, READ_CHUNK_BYTES)
            if not chunk:
                break
            if len(buf) < 8192:
                probe_len = 8192 - len(buf)
                if b"\x00" in chunk[:probe_len]:
                    raise IdeError(
                        "file.binary",
                        "Binary files cannot be opened as UTF-8 text.",
                        status=422,
                    )
            if len(buf) + len(chunk) > max_bytes:
                raise IdeError(
                    "file.too_large",
                    f"File '{path.name}' exceeds maximum supported size ({max_bytes} bytes).",
                    status=413,
                )
            buf.extend(chunk)
    except IdeError:
        raise
    except OSError as exc:
        raise IdeError("file.read_failed", f"Could not read file: {exc}", status=500) from exc
    finally:
        os.close(fd)

    raw = bytes(buf)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise IdeError("file.invalid_encoding", f"File is not valid UTF-8: {exc}", status=422) from exc

    return text, raw, sha256_bytes(raw)


def _consume_text_fragment(
    fragment: str,
    *,
    eff_start: int,
    eff_end: int | None,
    max_chars: int,
    state: dict[str, Any],
) -> None:
    """Scan a decoded text chunk into line counts and a bounded output slice."""
    idx = 0
    n = len(fragment)
    while idx < n:
        nl_pos = fragment.find("\n", idx)
        cr_pos = fragment.find("\r", idx)
        if nl_pos == -1 and cr_pos == -1:
            end_seg = n
            ended_line = False
        else:
            if nl_pos == -1:
                pos = cr_pos
            elif cr_pos == -1:
                pos = nl_pos
            else:
                pos = min(nl_pos, cr_pos)
            if fragment[pos] == "\r" and pos + 1 < n and fragment[pos + 1] == "\n":
                end_seg = pos + 2
            else:
                end_seg = pos + 1
            ended_line = True

        seg = fragment[idx:end_seg]
        if state["at_line_start"]:
            state["line_count"] += 1
            state["at_line_start"] = False

        cur_line = state["current_line"]
        if cur_line >= eff_start and (eff_end is None or cur_line <= eff_end):
            if not state["truncated"]:
                remaining = max_chars - state["selected_len"]
                if len(seg) <= remaining:
                    state["selected_parts"].append(seg)
                    state["selected_len"] += len(seg)
                else:
                    if remaining > 0:
                        state["selected_parts"].append(seg[:remaining])
                        state["selected_len"] += remaining
                    state["truncated"] = True

        if ended_line:
            state["current_line"] += 1
            state["at_line_start"] = True

        idx = end_seg


def read_utf8_file_slice(
    path: Path,
    *,
    start_line: int | None = None,
    end_line: int | None = None,
    max_chars: int = MAX_READ_CHARS,
    max_bytes: int = MAX_READ_FILE_BYTES,
) -> tuple[str, str, int, int, bool]:
    """Stream a regular UTF-8 file in bounded chunks, returning (selected, sha256, line_count, size_bytes, truncated)."""
    fd, st = _open_regular_file(path)
    eff_start = max(1, start_line or 1)
    eff_end = end_line
    state: dict[str, Any] = {
        "current_line": 1,
        "line_count": 0,
        "at_line_start": True,
        "selected_parts": [],
        "selected_len": 0,
        "truncated": False,
    }
    hasher = hashlib.sha256()
    decoder = codecs.getincrementaldecoder("utf-8")()
    size_bytes = 0
    pending_cr = False

    try:
        if st.st_size > max_bytes:
            raise IdeError(
                "file.too_large",
                f"File '{path.name}' ({st.st_size} bytes) exceeds maximum readable size ({max_bytes} bytes).",
                status=413,
            )

        while True:
            chunk = os.read(fd, READ_CHUNK_BYTES)
            if not chunk:
                break
            if size_bytes < 8192:
                probe_len = 8192 - size_bytes
                if b"\x00" in chunk[:probe_len]:
                    raise IdeError(
                        "file.binary",
                        "Binary files cannot be opened as UTF-8 text.",
                        status=422,
                    )
            size_bytes += len(chunk)
            if size_bytes > max_bytes:
                raise IdeError(
                    "file.too_large",
                    f"File '{path.name}' exceeds maximum readable size ({max_bytes} bytes).",
                    status=413,
                )
            hasher.update(chunk)
            try:
                text_chunk = decoder.decode(chunk, final=False)
            except UnicodeDecodeError as exc:
                raise IdeError(
                    "file.invalid_encoding",
                    f"File is not valid UTF-8: {exc}",
                    status=422,
                ) from exc

            if pending_cr:
                text_chunk = "\r" + text_chunk
                pending_cr = False
            if text_chunk.endswith("\r"):
                pending_cr = True
                text_chunk = text_chunk[:-1]
            if text_chunk:
                _consume_text_fragment(
                    text_chunk,
                    eff_start=eff_start,
                    eff_end=eff_end,
                    max_chars=max_chars,
                    state=state,
                )

        try:
            tail = decoder.decode(b"", final=True)
        except UnicodeDecodeError as exc:
            raise IdeError(
                "file.invalid_encoding",
                f"File is not valid UTF-8: {exc}",
                status=422,
            ) from exc
        if pending_cr:
            tail = "\r" + tail
        if tail:
            _consume_text_fragment(
                tail,
                eff_start=eff_start,
                eff_end=eff_end,
                max_chars=max_chars,
                state=state,
            )
    except IdeError:
        raise
    except OSError as exc:
        raise IdeError("file.read_failed", f"Could not read file: {exc}", status=500) from exc
    finally:
        os.close(fd)

    return (
        "".join(state["selected_parts"]),
        hasher.hexdigest(),
        int(state["line_count"]),
        size_bytes,
        bool(state["truncated"]),
    )


def atomic_write_utf8(target: Path, content: str) -> tuple[bytes, str]:
    """Atomically write UTF-8 text to target using a same-directory temp file + fsync + os.replace."""
    data = content.encode("utf-8")
    parent = target.parent
    existing_mode: int | None = None
    try:
        mode = target.lstat().st_mode
        if stat.S_ISLNK(mode):
            raise IdeError("path.symlink", "Cannot replace a symlink.", status=403)
        existing_mode = stat.S_IMODE(mode)
    except FileNotFoundError:
        existing_mode = None
    except OSError as exc:
        raise IdeError("file.write_failed", f"Could not inspect target mode: {exc}", status=500) from exc

    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            prefix=".rocko_tmp_",
            suffix=".tmp",
            dir=str(parent),
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(data)
            handle.flush()
            if existing_mode is not None and hasattr(os, "fchmod"):
                os.fchmod(handle.fileno(), existing_mode)
            os.fsync(handle.fileno())
        if existing_mode is not None and not hasattr(os, "fchmod"):
            os.chmod(str(tmp_path), existing_mode)
        os.replace(str(tmp_path), str(target))
        tmp_path = None
    except OSError as exc:
        raise IdeError("file.write_failed", f"Atomic write failed: {exc}", status=500) from exc
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
    return data, sha256_bytes(data)


def make_unified_diff(
    rel_path: str,
    before: str,
    after: str,
    *,
    from_label: str | None = None,
    to_label: str | None = None,
    max_chars: int = MAX_DIFF_CHARS,
) -> str:
    """Build a bounded unified diff between two text snapshots."""
    lines_a = before.splitlines(keepends=True)
    lines_b = after.splitlines(keepends=True)
    diff_iter = difflib.unified_diff(
        lines_a,
        lines_b,
        fromfile=from_label or f"a/{rel_path}",
        tofile=to_label or f"b/{rel_path}",
        n=3,
    )
    diff_text = "".join(diff_iter)
    if len(diff_text) > max_chars:
        diff_text = diff_text[:max_chars] + "\n... [diff truncated]\n"
    return diff_text


def ensure_safe_tmp_dir(data_dir: Path, *, create: bool = True) -> Path:
    """Return a temporary directory strictly off C: / /mnt/c; avoid mkdir when create=False."""
    candidate = (data_dir / "tmp").resolve(strict=False)
    if is_c_drive_path(str(candidate)):
        candidate = Path("/var/tmp/rocko-code-ide-tmp")
    if not create:
        if candidate.is_dir():
            return candidate
        for key in ("TMPDIR", "TEMP", "TMP"):
            env_tmp = os.environ.get(key, "").strip()
            if env_tmp and not is_c_drive_path(env_tmp):
                env_path = Path(env_tmp).resolve(strict=False)
                if env_path.is_dir() and not is_c_drive_path(str(env_path)):
                    return env_path
        var_tmp = Path("/var/tmp")
        if var_tmp.is_dir():
            return var_tmp
        return candidate
    candidate.mkdir(parents=True, exist_ok=True)
    return candidate


def resolve_data_dir(explicit: str | Path | None = None, *, create: bool = True) -> Path:
    """Resolve the app's persistent data directory."""
    if explicit is not None:
        base = Path(explicit)
    else:
        env_dir = (
            os.environ.get("ROCKO_APP_DATA_DIR")
            or os.environ.get("ROCKO_DATA_DIR")
            or os.environ.get("ROCKO_IDE_DATA_DIR")
        )
        if env_dir:
            base = Path(env_dir)
        else:
            base = Path(__file__).resolve().parent.parent / "data"

    if is_c_drive_path(str(base)):
        raise IdeError(
            "storage.forbidden",
            "App data directory must not reside on C: or /mnt/c.",
            status=403,
        )
    if create:
        base.mkdir(parents=True, exist_ok=True)
    return base
