"""Implementation and dispatcher for all 16 Rocko Code IDE backend tools."""

from __future__ import annotations

import os
import shutil
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Callable

try:
    from .code_intel import SYMBOL_KINDS, extract_symbol_outline, preview_refactor
    from .runner import (
        check_diagnostics,
        get_git_status,
        probe_vscode_server_status,
        run_bounded_command,
        run_git_action,
        search_workspace,
    )
    from .store import IdeStore
    from .workspace import (
        MAX_DIFF_CHARS,
        MAX_READ_CHARS,
        SKIP_DIRS,
        IdeError,
        _check_sensitive_rocko_path,
        atomic_write_utf8,
        detect_language,
        file_mutation_lock,
        get_allowed_roots,
        guarded_write_target,
        make_unified_diff,
        normalize_rel_path,
        read_utf8_file,
        read_utf8_file_slice,
        resolve_data_dir,
        resolve_workspace_path,
        validate_workspace_root,
    )
except ImportError:
    from code_intel import SYMBOL_KINDS, extract_symbol_outline, preview_refactor
    from runner import (
        check_diagnostics,
        get_git_status,
        probe_vscode_server_status,
        run_bounded_command,
        run_git_action,
        search_workspace,
    )
    from store import IdeStore
    from workspace import (
        MAX_DIFF_CHARS,
        MAX_READ_CHARS,
        SKIP_DIRS,
        IdeError,
        _check_sensitive_rocko_path,
        atomic_write_utf8,
        detect_language,
        file_mutation_lock,
        get_allowed_roots,
        guarded_write_target,
        make_unified_diff,
        normalize_rel_path,
        read_utf8_file,
        read_utf8_file_slice,
        resolve_data_dir,
        resolve_workspace_path,
        validate_workspace_root,
    )


def _check_allowed_keys(args: dict[str, Any], allowed: set[str]) -> None:
    extra = sorted(set(args.keys()) - allowed)
    if extra:
        raise IdeError(
            "input.unknown_fields",
            f"Unexpected argument(s): {', '.join(extra)}",
            status=400,
        )


def _req_str(args: dict[str, Any], key: str, *, max_length: int = 500, allow_empty: bool = False) -> str:
    if key not in args:
        raise IdeError("input.missing_field", f"Missing required field '{key}'.", status=400)
    val = args[key]
    if not isinstance(val, str):
        raise IdeError("input.invalid_type", f"Field '{key}' must be a string.", status=400)
    if not allow_empty and len(val) == 0:
        raise IdeError("input.invalid_value", f"Field '{key}' must be non-empty.", status=400)
    if len(val) > max_length:
        raise IdeError(
            "input.too_long",
            f"Field '{key}' exceeds maximum length ({max_length}).",
            status=400,
        )
    return val


def _opt_str(
    args: dict[str, Any], key: str, default: str = "", *, max_length: int = 500
) -> str:
    if key not in args or args[key] is None:
        return default
    val = args[key]
    if not isinstance(val, str):
        raise IdeError("input.invalid_type", f"Field '{key}' must be a string.", status=400)
    if len(val) > max_length:
        raise IdeError(
            "input.too_long",
            f"Field '{key}' exceeds maximum length ({max_length}).",
            status=400,
        )
    return val


def _opt_bool(args: dict[str, Any], key: str, default: bool = False) -> bool:
    if key not in args or args[key] is None:
        return default
    val = args[key]
    if not isinstance(val, bool):
        raise IdeError("input.invalid_type", f"Field '{key}' must be a boolean.", status=400)
    return val


def _opt_int(
    args: dict[str, Any],
    key: str,
    default: int | None = None,
    *,
    minimum: int = 0,
    maximum: int = 1000000,
) -> int | None:
    if key not in args or args[key] is None:
        return default
    val = args[key]
    if isinstance(val, bool) or not isinstance(val, int):
        raise IdeError("input.invalid_type", f"Field '{key}' must be an integer.", status=400)
    if val < minimum or val > maximum:
        raise IdeError(
            "input.out_of_range",
            f"Field '{key}' must be between {minimum} and {maximum}.",
            status=400,
        )
    return val


def _resolve_actor(args: dict[str, Any], default_actor: str) -> str:
    actor = _opt_str(args, "actor", "", max_length=80).strip()
    return actor or default_actor


def _require_active_workspace(store: IdeStore) -> tuple[dict, Path]:
    active_ws = store.get_active_workspace()
    if active_ws is None:
        raise IdeError(
            "workspace.none_active",
            "No active workspace is open. Call workspace_open first.",
            status=400,
        )
    root = validate_workspace_root(active_ws["path"])
    return active_ws, root


def tool_workspace_list(
    args: dict[str, Any], store: IdeStore, data_dir: Path, default_actor: str
) -> dict:
    _check_allowed_keys(args, {"actor"})
    _resolve_actor(args, default_actor)
    workspaces, active_ws, recent_files, revision = store.list_workspaces()
    result: dict[str, Any] = {
        "ok": True,
        "workspaces": workspaces,
        "recent_files": recent_files,
        "allowed_roots": [str(r) for r in get_allowed_roots()],
        "revision": revision,
    }
    if active_ws is not None:
        result["active_workspace"] = active_ws
    return result


def tool_workspace_open(
    args: dict[str, Any], store: IdeStore, data_dir: Path, default_actor: str
) -> dict:
    _check_allowed_keys(args, {"path", "name", "actor"})
    raw_path = _req_str(args, "path", max_length=1000)
    name = _opt_str(args, "name", "", max_length=120)
    actor = _resolve_actor(args, default_actor)

    resolved = validate_workspace_root(raw_path)
    ws, revision = store.open_workspace(resolved, name=name or None, actor=actor)
    return {
        "ok": True,
        "workspace": ws,
        "revision": revision,
    }


def tool_tree_list(
    args: dict[str, Any], store: IdeStore, data_dir: Path, default_actor: str
) -> dict:
    _check_allowed_keys(args, {"rel_path", "depth", "limit", "include_hidden", "actor"})
    _resolve_actor(args, default_actor)
    _ws, root = _require_active_workspace(store)

    raw_rel = _opt_str(args, "rel_path", "", max_length=500)
    max_depth = _opt_int(args, "depth", 3, minimum=1, maximum=8) or 3
    limit = _opt_int(args, "limit", 300, minimum=1, maximum=1000) or 300
    include_hidden = _opt_bool(args, "include_hidden", False)

    norm_rel, base_dir = resolve_workspace_path(root, raw_rel, allow_empty=True, forbid_git=True)
    if not base_dir.exists():
        raise IdeError("path.not_found", f"Directory not found: {norm_rel or '.'}", status=404)
    if not base_dir.is_dir():
        raise IdeError("path.not_dir", f"Path is not a directory: {norm_rel}", status=400)

    root_resolved = root.resolve(strict=True)
    entries: list[dict] = []
    truncated = False
    visited_dirs: set[tuple[int, int]] = set()
    try:
        base_st = os.stat(base_dir)
        if base_st.st_ino:
            visited_dirs.add((base_st.st_dev, base_st.st_ino))
    except OSError:
        pass

    def walk(current_dir: Path, depth: int) -> None:
        nonlocal truncated
        if depth > max_depth or truncated:
            return
        try:
            items = list(os.scandir(str(current_dir)))
        except OSError:
            return

        # Sort directories first, then files, alphabetically.
        def sort_key(entry: os.DirEntry[str]) -> tuple[int, str]:
            try:
                is_d = entry.is_dir(follow_symlinks=False)
            except OSError:
                is_d = False
            return (0 if is_d else 1, entry.name.lower())

        items.sort(key=sort_key)

        for entry in items:
            if truncated:
                return
            name = entry.name
            if name in SKIP_DIRS or name.lower() == ".git":
                continue
            if not include_hidden and name.startswith("."):
                continue

            entry_path = Path(entry.path)
            try:
                _check_sensitive_rocko_path(entry_path)
            except IdeError:
                continue

            is_link = entry.is_symlink()
            if is_link:
                try:
                    resolved_link = entry_path.resolve(strict=False)
                except (OSError, RuntimeError):
                    continue
                if not resolved_link.is_relative_to(root_resolved):
                    continue
                if any(p.lower() == ".git" for p in resolved_link.relative_to(root_resolved).parts):
                    continue
                try:
                    _check_sensitive_rocko_path(resolved_link)
                except IdeError:
                    continue
                is_dir = resolved_link.is_dir()
                try:
                    size = 0 if is_dir else int(resolved_link.stat().st_size)
                except OSError:
                    size = 0
            else:
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                    st_entry = entry.stat(follow_symlinks=False)
                    size = 0 if is_dir else int(st_entry.st_size)
                except OSError:
                    continue

            rel_posix = entry_path.relative_to(root_resolved).as_posix()
            if len(entries) >= limit:
                truncated = True
                return

            entries.append(
                {
                    "rel_path": rel_posix,
                    "name": name,
                    "type": "dir" if is_dir else "file",
                    "is_dir": is_dir,
                    "size_bytes": size,
                }
            )
            if is_dir and not is_link and depth < max_depth:
                dir_key: tuple[int, int] | None = None
                try:
                    dir_st = os.stat(entry_path)
                    if dir_st.st_ino:
                        dir_key = (dir_st.st_dev, dir_st.st_ino)
                except OSError:
                    dir_key = None
                if dir_key is not None:
                    if dir_key in visited_dirs:
                        continue
                    visited_dirs.add(dir_key)
                walk(entry_path, depth + 1)

    walk(base_dir, 1)
    return {
        "ok": True,
        "workspace_path": str(root_resolved),
        "rel_path": norm_rel,
        "entries": entries,
        "total": len(entries),
        "truncated": truncated,
    }


def tool_file_read(
    args: dict[str, Any], store: IdeStore, data_dir: Path, default_actor: str
) -> dict:
    _check_allowed_keys(args, {"rel_path", "start_line", "end_line", "actor"})
    raw_rel = _req_str(args, "rel_path", max_length=500)
    start_line = _opt_int(args, "start_line", None, minimum=1, maximum=1000000)
    end_line = _opt_int(args, "end_line", None, minimum=1, maximum=1000000)
    actor = _resolve_actor(args, default_actor)

    if start_line is not None and end_line is not None and end_line < start_line:
        raise IdeError(
            "input.invalid_range",
            f"end_line ({end_line}) must be >= start_line ({start_line}).",
            status=400,
        )

    ws, root = _require_active_workspace(store)
    norm_rel, target = resolve_workspace_path(root, raw_rel, allow_empty=False, forbid_git=True)
    selected, content_sha, line_count, size_bytes, truncated = read_utf8_file_slice(
        target,
        start_line=start_line,
        end_line=end_line,
        max_chars=MAX_READ_CHARS,
    )

    if store.read_only:
        revision = store.get_session_state()["revision"]
    else:
        revision = store.record_file_read(
            workspace_id=ws["workspace_id"],
            rel_path=norm_rel,
            content_sha256=content_sha,
            actor=actor,
        )
    return {
        "ok": True,
        "rel_path": norm_rel,
        "content": selected,
        "content_sha256": content_sha,
        "line_count": line_count,
        "size_bytes": size_bytes,
        "language": detect_language(norm_rel),
        "truncated": truncated,
        "revision": revision,
    }


def tool_file_write(
    args: dict[str, Any], store: IdeStore, data_dir: Path, default_actor: str
) -> dict:
    _check_allowed_keys(args, {"rel_path", "content", "expected_sha256", "create_parents", "actor"})
    raw_rel = _req_str(args, "rel_path", max_length=500)
    content = _req_str(args, "content", max_length=2000000, allow_empty=True)
    if "expected_sha256" in args and args["expected_sha256"] is not None:
        expected_sha = _opt_str(args, "expected_sha256", "", max_length=64).strip()
        if not expected_sha:
            raise IdeError(
                "input.invalid_value",
                "Field 'expected_sha256' must be non-empty when provided.",
                status=400,
            )
    else:
        expected_sha = ""
    create_parents = _opt_bool(args, "create_parents", False)
    actor = _resolve_actor(args, default_actor)

    ws, root = _require_active_workspace(store)
    if create_parents:
        if root != Path(ws["path"]):
            raise IdeError("path.symlink", "Workspace root changed since opening.", status=403)
        norm_rel = normalize_rel_path(raw_rel)
        target = root / norm_rel
    else:
        norm_rel, target = resolve_workspace_path(root, raw_rel)

    for _attempt in range(2):
        guard = (
            guarded_write_target(root, norm_rel, mkdir=not expected_sha)
            if create_parents else nullcontext(target)
        )
        with file_mutation_lock(data_dir, target), guard as entry:
            if not create_parents:
                norm_rel, current_target = resolve_workspace_path(root, raw_rel)
                if current_target != target:
                    target = current_target
                    continue
                if not target.parent.exists():
                    raise IdeError(
                        "file.parent_missing",
                        f"Parent directory does not exist for '{norm_rel}'. Set create_parents=true to create it.",
                        status=404,
                    )

            created = entry is None or not os.path.lexists(entry)
            previous_text = ""
            previous_sha = ""

            if not created:
                previous_text, _prev_raw, previous_sha = read_utf8_file(entry)
                if expected_sha and expected_sha != previous_sha:
                    preview = make_unified_diff(
                        norm_rel,
                        previous_text,
                        content,
                        from_label=f"disk/{norm_rel}",
                        to_label=f"proposed/{norm_rel}",
                    )
                    raise IdeError(
                        "file.conflict",
                        f"SHA-256 mismatch on '{norm_rel}': expected {expected_sha[:12]}, current is {previous_sha[:12]}.",
                        status=409,
                        current_sha256=previous_sha,
                        diff_preview=preview,
                    )
            elif expected_sha:
                preview = make_unified_diff(
                    norm_rel,
                    "",
                    content,
                    from_label=f"disk/{norm_rel}",
                    to_label=f"proposed/{norm_rel}",
                )
                raise IdeError(
                    "file.conflict",
                    f"Expected SHA-256 '{expected_sha[:12]}' for '{norm_rel}', but file does not exist on disk.",
                    status=409,
                    current_sha256="",
                    diff_preview=preview,
                )

            raw_bytes, new_sha = atomic_write_utf8(entry, content)
            diff_text = make_unified_diff(norm_rel, previous_text, content)
            line_count = len(content.splitlines()) if content else 0

            summary = f"{'Created' if created else 'Wrote'} {norm_rel} ({len(raw_bytes)} bytes)"
            revision = store.record_file_mutation(
                workspace_id=ws["workspace_id"],
                rel_path=norm_rel,
                content_sha256=new_sha,
                actor=actor,
                action="file_write",
                summary=summary,
                diff=diff_text,
            )
            return {
                "ok": True,
                "rel_path": norm_rel,
                "content_sha256": new_sha,
                "previous_sha256": previous_sha,
                "size_bytes": len(raw_bytes),
                "line_count": line_count,
                "created": created,
                "diff": diff_text,
                "revision": revision,
            }

    raise IdeError(
        "file.conflict",
        f"Target path '{norm_rel}' changed concurrently during write.",
        status=409,
    )


def _replace_nth(text: str, target: str, replacement: str, occurrence: int) -> str:
    start = 0
    for idx in range(occurrence):
        pos = text.find(target, start)
        if pos == -1:
            raise IdeError("patch.target_not_found", "Target occurrence not found.", status=422)
        if idx == occurrence - 1:
            return text[:pos] + replacement + text[pos + len(target) :]
        start = pos + len(target)
    raise IdeError("patch.target_not_found", "Target occurrence not found.", status=422)


def _apply_patch_text(
    previous_text: str,
    *,
    norm_rel: str,
    has_target: bool,
    target_text: str | None,
    replacement: str,
    occurrence: int | None,
    replace_all: bool,
    start_line: int | None,
    end_line: int | None,
) -> tuple[str, int]:
    if has_target:
        assert isinstance(target_text, str)
        count = previous_text.count(target_text)
        if count == 0:
            raise IdeError(
                "patch.target_not_found",
                f"Target snippet not found in '{norm_rel}'.",
                status=422,
            )
        if replace_all:
            return previous_text.replace(target_text, replacement), count
        if occurrence is not None:
            if occurrence > count:
                raise IdeError(
                    "patch.occurrence_out_of_range",
                    f"Requested occurrence {occurrence}, but only {count} match(es) exist.",
                    status=422,
                )
            return _replace_nth(previous_text, target_text, replacement, occurrence), 1
        if count > 1:
            raise IdeError(
                "patch.ambiguous_target",
                f"Target snippet matched {count} times in '{norm_rel}'. "
                "Provide 'occurrence', set 'replace_all=true', or include more context.",
                status=422,
            )
        return previous_text.replace(target_text, replacement, 1), 1

    assert start_line is not None
    eff_end = end_line if end_line is not None else start_line
    lines = previous_text.splitlines(keepends=True)
    total_lines = len(lines)
    if total_lines == 0:
        raise IdeError("patch.invalid_range", f"Cannot line-patch empty file '{norm_rel}'.", status=422)
    if start_line > eff_end or eff_end > total_lines:
        raise IdeError(
            "patch.invalid_range",
            f"Line range {start_line}..{eff_end} is out of bounds for '{norm_rel}' ({total_lines} lines).",
            status=422,
        )
    slice_lines = lines[start_line - 1 : eff_end]
    eol = "\r\n" if "\r\n" in previous_text else "\n"
    last_had_eol = bool(slice_lines) and (
        slice_lines[-1].endswith("\n") or slice_lines[-1].endswith("\r")
    )
    rep_text = replacement
    if rep_text and not rep_text.endswith(("\n", "\r")) and (last_had_eol or eff_end < total_lines):
        rep_text = rep_text + eol
    new_text = "".join(lines[: start_line - 1]) + rep_text + "".join(lines[eff_end:])
    return new_text, 1


def _bound_diff_preview(text: str, max_chars: int = MAX_DIFF_CHARS) -> str:
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + "\n... [diff truncated]\n"


def _find_recent_disk_diff(store: IdeStore, norm_rel: str, current_sha: str) -> str:
    try:
        state = store.get_session_state()
    except Exception:
        return ""
    for item in state.get("recent_diffs", []):
        if item.get("rel_path") == norm_rel and item.get("content_sha256") == current_sha:
            diff_str = str(item.get("diff") or "")
            if diff_str.strip():
                return diff_str
    return ""


def _build_patch_conflict_preview(
    *,
    store: IdeStore,
    norm_rel: str,
    previous_text: str,
    current_sha: str,
    has_target: bool,
    target_text: str | None,
    replacement: str,
    occurrence: int | None,
    replace_all: bool,
    start_line: int | None,
    end_line: int | None,
) -> str:
    sections: list[str] = []
    recent_disk_diff = _find_recent_disk_diff(store, norm_rel, current_sha)

    proposed_diff = ""
    try:
        proposed_text, _reps = _apply_patch_text(
            previous_text,
            norm_rel=norm_rel,
            has_target=has_target,
            target_text=target_text,
            replacement=replacement,
            occurrence=occurrence,
            replace_all=replace_all,
            start_line=start_line,
            end_line=end_line,
        )
        proposed_diff = make_unified_diff(
            norm_rel,
            previous_text,
            proposed_text,
            from_label=f"disk/{norm_rel}",
            to_label=f"proposed/{norm_rel}",
        )
    except IdeError:
        if has_target and isinstance(target_text, str) and target_text:
            if previous_text.count(target_text) > 0:
                fallback_text = previous_text.replace(target_text, replacement, 1)
                proposed_diff = make_unified_diff(
                    norm_rel,
                    previous_text,
                    fallback_text,
                    from_label=f"disk/{norm_rel}",
                    to_label=f"proposed/{norm_rel}",
                )
            else:
                proposed_diff = make_unified_diff(
                    norm_rel,
                    target_text,
                    replacement,
                    from_label=f"expected_target/{norm_rel}",
                    to_label=f"proposed_replacement/{norm_rel}",
                )
                if not proposed_diff:
                    proposed_diff = (
                        f"--- expected_target/{norm_rel}\n"
                        f"+++ proposed_replacement/{norm_rel}\n"
                        f"@@ target snippet not found on disk (sha256 {current_sha[:12]}) @@\n"
                    )
        elif start_line is not None:
            lines = previous_text.splitlines(keepends=True)
            total_lines = len(lines)
            eff_end = end_line if end_line is not None else start_line
            s_idx = min(max(start_line - 1, 0), total_lines)
            e_idx = min(max(eff_end, start_line), total_lines)
            eol = "\r\n" if "\r\n" in previous_text else "\n"
            rep_text = replacement
            if rep_text and not rep_text.endswith(("\n", "\r")) and e_idx < total_lines:
                rep_text = rep_text + eol
            fallback_text = "".join(lines[:s_idx]) + rep_text + "".join(lines[e_idx:])
            proposed_diff = make_unified_diff(
                norm_rel,
                previous_text,
                fallback_text,
                from_label=f"disk/{norm_rel}",
                to_label=f"proposed/{norm_rel}",
            )

    if recent_disk_diff:
        sections.append(recent_disk_diff.rstrip("\n"))
    if proposed_diff:
        sections.append(proposed_diff.rstrip("\n"))

    if not sections:
        snippet = previous_text[:4096]
        sections.append(
            f"--- disk/{norm_rel} (sha256 {current_sha[:12]})\n"
            f"+++ proposed/{norm_rel}\n"
            f"@@ current disk content differs from expected_sha256 @@\n"
            + snippet
        )

    return _bound_diff_preview("\n".join(sections) + "\n")


def tool_file_patch(
    args: dict[str, Any], store: IdeStore, data_dir: Path, default_actor: str
) -> dict:
    _check_allowed_keys(
        args,
        {
            "rel_path",
            "expected_sha256",
            "replacement",
            "target",
            "occurrence",
            "replace_all",
            "start_line",
            "end_line",
            "actor",
        },
    )
    raw_rel = _req_str(args, "rel_path", max_length=500)
    expected_sha = _req_str(args, "expected_sha256", max_length=64).strip()
    replacement = _req_str(args, "replacement", max_length=2000000, allow_empty=True)
    target_text = args.get("target")
    occurrence = _opt_int(args, "occurrence", None, minimum=1, maximum=100000)
    replace_all = _opt_bool(args, "replace_all", False)
    start_line = _opt_int(args, "start_line", None, minimum=1, maximum=1000000)
    end_line = _opt_int(args, "end_line", None, minimum=1, maximum=1000000)
    actor = _resolve_actor(args, default_actor)

    has_target = target_text is not None
    has_lines = start_line is not None or end_line is not None
    if has_target and has_lines:
        raise IdeError(
            "patch.invalid_mode",
            "Specify either exact-target ('target') OR line-range ('start_line'/'end_line'), not both.",
            status=400,
        )
    if not has_target and not has_lines:
        raise IdeError(
            "patch.invalid_mode",
            "Specify either 'target' or 'start_line' for file_patch.",
            status=400,
        )
    if has_target:
        if not isinstance(target_text, str) or len(target_text) == 0:
            raise IdeError("patch.invalid_target", "'target' must be a non-empty string.", status=400)
        if len(target_text) > 500000:
            raise IdeError("input.too_long", "'target' exceeds maximum length (500000).", status=400)
    else:
        if start_line is None:
            raise IdeError("patch.invalid_range", "'start_line' is required for line-range patching.", status=400)
        if end_line is not None and start_line > end_line:
            raise IdeError(
                "patch.invalid_range",
                f"Line range {start_line}..{end_line} is invalid (start_line > end_line).",
                status=400,
            )

    ws, root = _require_active_workspace(store)
    norm_rel, target_path = resolve_workspace_path(root, raw_rel, allow_empty=False, forbid_git=True)

    for _attempt in range(2):
        with file_mutation_lock(data_dir, target_path):
            norm_rel, current_target = resolve_workspace_path(
                root, raw_rel, allow_empty=False, forbid_git=True
            )
            if current_target != target_path:
                target_path = current_target
                continue

            previous_text, _prev_raw, current_sha = read_utf8_file(target_path)

            # Fail-closed optimistic concurrency check with bounded recovery preview.
            if current_sha != expected_sha:
                preview = _build_patch_conflict_preview(
                    store=store,
                    norm_rel=norm_rel,
                    previous_text=previous_text,
                    current_sha=current_sha,
                    has_target=has_target,
                    target_text=target_text,
                    replacement=replacement,
                    occurrence=occurrence,
                    replace_all=replace_all,
                    start_line=start_line,
                    end_line=end_line,
                )
                raise IdeError(
                    "file.conflict",
                    f"SHA-256 mismatch on '{norm_rel}': expected {expected_sha[:12]}, current is {current_sha[:12]}.",
                    status=409,
                    current_sha256=current_sha,
                    diff_preview=preview,
                )

            new_text, replacements = _apply_patch_text(
                previous_text,
                norm_rel=norm_rel,
                has_target=has_target,
                target_text=target_text,
                replacement=replacement,
                occurrence=occurrence,
                replace_all=replace_all,
                start_line=start_line,
                end_line=end_line,
            )

            raw_bytes, new_sha = atomic_write_utf8(target_path, new_text)
            diff_text = make_unified_diff(norm_rel, previous_text, new_text)
            line_count = len(new_text.splitlines()) if new_text else 0

            summary = f"Patched {norm_rel} ({replacements} change{'s' if replacements != 1 else ''})"
            revision = store.record_file_mutation(
                workspace_id=ws["workspace_id"],
                rel_path=norm_rel,
                content_sha256=new_sha,
                actor=actor,
                action="file_patch",
                summary=summary,
                diff=diff_text,
            )
            return {
                "ok": True,
                "rel_path": norm_rel,
                "content_sha256": new_sha,
                "previous_sha256": current_sha,
                "replacements": replacements,
                "size_bytes": len(raw_bytes),
                "line_count": line_count,
                "diff": diff_text,
                "revision": revision,
            }

    raise IdeError(
        "file.conflict",
        f"Target path '{norm_rel}' changed concurrently during patch.",
        status=409,
    )


def tool_file_manage(
    args: dict[str, Any], store: IdeStore, data_dir: Path, default_actor: str
) -> dict:
    _check_allowed_keys(args, {"action", "rel_path", "new_path", "actor"})
    action = _req_str(args, "action", max_length=32)
    raw_rel = _req_str(args, "rel_path", max_length=500)
    raw_new = _opt_str(args, "new_path", "", max_length=500)
    actor = _resolve_actor(args, default_actor)

    if action not in {"create_file", "create_dir", "rename", "delete"}:
        raise IdeError("file.invalid_action", f"Unsupported file_manage action: {action}", status=400)

    ws, root = _require_active_workspace(store)
    root_resolved = root.resolve(strict=True)
    norm_rel, target = resolve_workspace_path(
        root, raw_rel, allow_empty=False, forbid_git=True, follow_final_symlink=False
    )
    if target == root_resolved:
        raise IdeError("path.forbidden", "Cannot manage the workspace root directory itself.", status=403)

    lock_paths = [target]
    norm_new: str | None = None
    dest: Path | None = None
    if action == "rename":
        if not raw_new:
            raise IdeError("input.missing_field", "rename requires 'new_path'.", status=400)
        norm_new, dest = resolve_workspace_path(
            root, raw_new, allow_empty=False, forbid_git=True, follow_final_symlink=False
        )
        if dest == root_resolved:
            raise IdeError("path.forbidden", "Cannot rename onto workspace root.", status=403)
        lock_paths.append(dest)

    with file_mutation_lock(data_dir, *lock_paths):
        norm_rel, target = resolve_workspace_path(
            root, raw_rel, allow_empty=False, forbid_git=True, follow_final_symlink=False
        )
        if target == root_resolved:
            raise IdeError("path.forbidden", "Cannot manage the workspace root directory itself.", status=403)

        if action == "create_file":
            if target.exists() or target.is_symlink():
                raise IdeError("file.exists", f"Path already exists: {norm_rel}", status=409)
            target.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_utf8(target, "")
        elif action == "create_dir":
            if target.is_symlink() or (target.exists() and not target.is_dir()):
                raise IdeError("file.exists", f"File already exists at path: {norm_rel}", status=409)
            target.mkdir(parents=True, exist_ok=True)
        elif action == "rename":
            norm_new, dest = resolve_workspace_path(
                root, raw_new, allow_empty=False, forbid_git=True, follow_final_symlink=False
            )
            if dest == root_resolved:
                raise IdeError("path.forbidden", "Cannot rename onto workspace root.", status=403)
            if not target.exists() and not target.is_symlink():
                raise IdeError("file.not_found", f"Source path does not exist: {norm_rel}", status=404)
            if dest.exists() or dest.is_symlink():
                raise IdeError("file.exists", f"Destination already exists: {norm_new}", status=409)
            dest.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.rename(str(target), str(dest))
            except OSError as exc:
                raise IdeError("file.rename_failed", f"Rename failed: {exc}", status=500) from exc
        elif action == "delete":
            if not target.exists() and not target.is_symlink():
                raise IdeError("file.not_found", f"Path does not exist: {norm_rel}", status=404)
            try:
                if target.is_dir() and not target.is_symlink():
                    shutil.rmtree(str(target))
                else:
                    target.unlink()
            except OSError as exc:
                raise IdeError("file.delete_failed", f"Delete failed: {exc}", status=500) from exc

        revision = store.record_file_manage(
            workspace_id=ws["workspace_id"],
            action=action,
            rel_path=norm_rel,
            new_path=norm_new,
            actor=actor,
        )
    out: dict[str, Any] = {
        "ok": True,
        "action": action,
        "rel_path": norm_rel,
        "revision": revision,
    }
    if norm_new is not None:
        out["new_path"] = norm_new
    return out


def tool_code_search(
    args: dict[str, Any], store: IdeStore, data_dir: Path, default_actor: str
) -> dict:
    _check_allowed_keys(
        args, {"query", "regex", "case_sensitive", "glob", "max_results", "rel_path", "actor"}
    )
    query = _req_str(args, "query", max_length=500)
    regex = _opt_bool(args, "regex", False)
    case_sensitive = _opt_bool(args, "case_sensitive", False)
    glob = _opt_str(args, "glob", "", max_length=200) or None
    max_results = _opt_int(args, "max_results", 100, minimum=1, maximum=500) or 100
    rel_path = _opt_str(args, "rel_path", "", max_length=500)
    actor = _resolve_actor(args, default_actor)

    ws, root = _require_active_workspace(store)
    res = search_workspace(
        workspace_root=root,
        data_dir=data_dir,
        query=query,
        regex=regex,
        case_sensitive=case_sensitive,
        glob=glob,
        max_results=max_results,
        rel_path=rel_path,
        read_only=store.read_only,
    )
    if not store.read_only:
        store.record_activity(
            workspace_id=ws["workspace_id"],
            actor=actor,
            action="code_search",
            rel_path=rel_path,
            summary=f"Searched '{query[:60]}' ({res['total']} hit(s))",
            bump_revision=False,
        )
    return res


def tool_git_status(
    args: dict[str, Any], store: IdeStore, data_dir: Path, default_actor: str
) -> dict:
    _check_allowed_keys(args, {"log_limit", "rel_path", "staged", "actor"})
    _resolve_actor(args, default_actor)
    log_limit = _opt_int(args, "log_limit", 10, minimum=0, maximum=50)
    rel_path = _opt_str(args, "rel_path", "", max_length=500)
    staged = _opt_bool(args, "staged", False)

    _ws, root = _require_active_workspace(store)
    return get_git_status(
        workspace_root=root,
        data_dir=data_dir,
        log_limit=10 if log_limit is None else log_limit,
        rel_path=rel_path,
        staged=staged,
        read_only=store.read_only,
    )


def tool_git_action(
    args: dict[str, Any], store: IdeStore, data_dir: Path, default_actor: str
) -> dict:
    _check_allowed_keys(args, {"action", "paths", "staged", "actor"})
    action = _req_str(args, "action", max_length=32)
    staged = _opt_bool(args, "staged", False)
    actor = _resolve_actor(args, default_actor)

    raw_paths = args.get("paths")
    if not isinstance(raw_paths, list) or not (1 <= len(raw_paths) <= 100):
        raise IdeError(
            "input.invalid_paths",
            "'paths' must be a list of 1 to 100 relative path strings.",
            status=400,
        )
    paths: list[str] = []
    for item in raw_paths:
        if not isinstance(item, str) or not item or len(item) > 500:
            raise IdeError("input.invalid_paths", "Each item in 'paths' must be a non-empty string.", status=400)
        paths.append(item)

    ws, root = _require_active_workspace(store)
    clean_paths, diff_text, message = run_git_action(
        workspace_root=root,
        data_dir=data_dir,
        action=action,
        paths=paths,
        staged=staged,
        read_only=store.read_only,
    )
    if store.read_only:
        revision = store.get_session_state()["revision"]
    else:
        revision = store.record_activity(
            workspace_id=ws["workspace_id"],
            actor=actor,
            action=f"git_{action}",
            rel_path=clean_paths[0] if len(clean_paths) == 1 else "",
            summary=f"git {action}: {', '.join(clean_paths[:3])}",
            diff=diff_text if action == "diff_file" else "",
            bump_revision=(action != "diff_file"),
        )
    return {
        "ok": True,
        "action": action,
        "paths": clean_paths,
        "diff": diff_text,
        "message": message,
        "revision": revision,
    }


def tool_diagnostics_check(
    args: dict[str, Any], store: IdeStore, data_dir: Path, default_actor: str
) -> dict:
    _check_allowed_keys(args, {"rel_path", "max_files", "actor"})
    rel_path = _opt_str(args, "rel_path", "", max_length=500)
    max_files = _opt_int(args, "max_files", 50, minimum=1, maximum=200) or 50
    actor = _resolve_actor(args, default_actor)

    ws, root = _require_active_workspace(store)
    res = check_diagnostics(
        workspace_root=root,
        data_dir=data_dir,
        rel_path=rel_path,
        max_files=max_files,
        read_only=store.read_only,
    )
    if not store.read_only:
        store.record_activity(
            workspace_id=ws["workspace_id"],
            actor=actor,
            action="diagnostics_check",
            rel_path=rel_path,
            summary=(
                f"Diagnostics ({rel_path or 'workspace'}): "
                f"{res['error_count']} error(s), {res['warning_count']} warning(s)"
            ),
            bump_revision=False,
        )
    return res


def tool_command_run(
    args: dict[str, Any], store: IdeStore, data_dir: Path, default_actor: str
) -> dict:
    _check_allowed_keys(args, {"preset", "args", "timeout_seconds", "actor"})
    preset = _req_str(args, "preset", max_length=32)
    timeout_seconds = _opt_int(args, "timeout_seconds", 60, minimum=1, maximum=120) or 60
    actor = _resolve_actor(args, default_actor)

    raw_cmd_args = args.get("args")
    cmd_args: list[str] = []
    if raw_cmd_args is not None:
        if not isinstance(raw_cmd_args, list) or len(raw_cmd_args) > 64:
            raise IdeError("input.invalid_args", "'args' must be a list of at most 64 strings.", status=400)
        for item in raw_cmd_args:
            if not isinstance(item, str) or len(item) > 500:
                raise IdeError("input.invalid_args", "Each command arg must be a string <= 500 chars.", status=400)
            cmd_args.append(item)

    ws, root = _require_active_workspace(store)
    res = run_bounded_command(
        workspace_root=root,
        data_dir=data_dir,
        preset=preset,
        args=cmd_args,
        timeout_seconds=timeout_seconds,
    )
    store.record_activity(
        workspace_id=ws["workspace_id"],
        actor=actor,
        action="command_run",
        rel_path="",
        summary=f"Ran {preset} (exit {res['exit_code']}, {res['duration_ms']}ms)",
        bump_revision=True,
    )
    return res


def tool_ide_session_state(
    args: dict[str, Any], store: IdeStore, data_dir: Path, default_actor: str
) -> dict:
    _check_allowed_keys(args, {"action", "rel_path", "line", "col", "expected_revision", "actor"})
    action = _opt_str(args, "action", "get", max_length=32) or "get"
    raw_rel = _opt_str(args, "rel_path", "", max_length=500)
    line = _opt_int(args, "line", None, minimum=1, maximum=1000000)
    col = _opt_int(args, "col", None, minimum=1, maximum=100000)
    expected_revision = _opt_int(
        args, "expected_revision", None, minimum=0, maximum=9007199254740991
    )
    actor = _resolve_actor(args, default_actor)

    if action == "get":
        return store.get_session_state()

    norm_rel: str | None = None
    if raw_rel:
        norm_rel = normalize_rel_path(raw_rel, allow_empty=False)

    return store.mutate_session_state(
        action=action,
        rel_path=norm_rel,
        line=line,
        col=col,
        expected_revision=expected_revision,
        actor=actor,
    )


def tool_vscode_server_status(
    args: dict[str, Any], store: IdeStore, data_dir: Path, default_actor: str
) -> dict:
    _check_allowed_keys(args, {"actor"})
    _resolve_actor(args, default_actor)
    return probe_vscode_server_status(data_dir, read_only=store.read_only)


def tool_symbol_outline(
    args: dict[str, Any], store: IdeStore, data_dir: Path, default_actor: str
) -> dict:
    _check_allowed_keys(args, {"rel_path", "max_symbols", "kinds", "actor"})
    raw_rel = _req_str(args, "rel_path", max_length=500)
    max_symbols = _opt_int(args, "max_symbols", 200, minimum=1, maximum=500) or 200
    _resolve_actor(args, default_actor)

    raw_kinds = args.get("kinds")
    kinds: list[str] | None = None
    if raw_kinds is not None:
        if not isinstance(raw_kinds, list) or len(raw_kinds) > 16:
            raise IdeError(
                "input.invalid_kinds",
                "'kinds' must be a list of at most 16 symbol kind strings.",
                status=400,
            )
        kinds = []
        for item in raw_kinds:
            if not isinstance(item, str) or item not in SYMBOL_KINDS:
                raise IdeError(
                    "input.invalid_kinds",
                    f"Unsupported symbol kind: {item!r}.",
                    status=400,
                )
            kinds.append(item)

    _ws, root = _require_active_workspace(store)
    return extract_symbol_outline(
        root,
        raw_rel,
        max_symbols=max_symbols,
        kinds=kinds,
    )


def tool_refactor_preview(
    args: dict[str, Any], store: IdeStore, data_dir: Path, default_actor: str
) -> dict:
    _check_allowed_keys(
        args,
        {
            "query",
            "replacement",
            "regex",
            "case_sensitive",
            "whole_word",
            "glob",
            "rel_path",
            "max_files",
            "max_diff_chars",
            "actor",
        },
    )
    query = _req_str(args, "query", max_length=500)
    replacement = _req_str(args, "replacement", max_length=2000, allow_empty=True)
    regex = _opt_bool(args, "regex", False)
    case_sensitive = _opt_bool(args, "case_sensitive", True)
    whole_word = _opt_bool(args, "whole_word", False)
    glob = _opt_str(args, "glob", "", max_length=200) or None
    rel_path = _opt_str(args, "rel_path", "", max_length=500)
    max_files = _opt_int(args, "max_files", 25, minimum=1, maximum=100) or 25
    max_diff_chars = _opt_int(args, "max_diff_chars", 12000, minimum=256, maximum=24000) or 12000
    _resolve_actor(args, default_actor)

    _ws, root = _require_active_workspace(store)
    return preview_refactor(
        workspace_root=root,
        query=query,
        replacement=replacement,
        regex=regex,
        case_sensitive=case_sensitive,
        whole_word=whole_word,
        glob=glob,
        rel_path=rel_path,
        max_files=max_files,
        max_diff_chars=max_diff_chars,
    )


ToolFn = Callable[[dict[str, Any], IdeStore, Path, str], dict]

TOOL_HANDLERS: dict[str, ToolFn] = {
    "workspace_list": tool_workspace_list,
    "workspace_open": tool_workspace_open,
    "tree_list": tool_tree_list,
    "file_read": tool_file_read,
    "file_write": tool_file_write,
    "file_patch": tool_file_patch,
    "file_manage": tool_file_manage,
    "code_search": tool_code_search,
    "git_status": tool_git_status,
    "git_action": tool_git_action,
    "diagnostics_check": tool_diagnostics_check,
    "command_run": tool_command_run,
    "ide_session_state": tool_ide_session_state,
    "vscode_server_status": tool_vscode_server_status,
    "symbol_outline": tool_symbol_outline,
    "refactor_preview": tool_refactor_preview,
}


READ_ONLY_TOOLS = frozenset(
    {
        "workspace_list",
        "tree_list",
        "file_read",
        "code_search",
        "git_status",
        "diagnostics_check",
        "vscode_server_status",
        "symbol_outline",
        "refactor_preview",
    }
)


def dispatch_tool(
    tool_name: str,
    arguments: dict[str, Any] | None = None,
    *,
    data_dir: str | Path | None = None,
    default_actor: str | None = None,
    read_only: bool = False,
) -> dict:
    """Validate and dispatch a single Rocko Code IDE tool invocation."""
    try:
        if not isinstance(tool_name, str) or not tool_name.strip():
            raise IdeError("tool.invalid", "Tool name must be a non-empty string.", status=400)
        clean_tool = tool_name.strip()
        handler = TOOL_HANDLERS.get(clean_tool)
        if handler is None:
            raise IdeError("tool.unknown", f"Unknown tool: {tool_name}", status=404)

        if arguments is None:
            args_dict: dict[str, Any] = {}
        elif isinstance(arguments, dict):
            args_dict = arguments
        else:
            raise IdeError("input.invalid_type", "Tool arguments must be a JSON object.", status=400)

        if read_only:
            if clean_tool == "ide_session_state":
                req_action = args_dict.get("action")
                if req_action not in (None, "", "get"):
                    raise IdeError(
                        "tool.read_only",
                        f"Tool '{clean_tool}' action '{req_action}' is not permitted in read-only mode.",
                        status=403,
                    )
            elif clean_tool == "git_action":
                req_action = args_dict.get("action")
                if req_action != "diff_file":
                    raise IdeError(
                        "tool.read_only",
                        f"Tool '{clean_tool}' action '{req_action}' is not permitted in read-only mode.",
                        status=403,
                    )
            elif clean_tool not in READ_ONLY_TOOLS:
                raise IdeError(
                    "tool.read_only",
                    f"Tool '{clean_tool}' is not permitted in read-only mode.",
                    status=403,
                )

        read_only = read_only or clean_tool in {"symbol_outline", "refactor_preview"}
        resolved_data = resolve_data_dir(data_dir, create=not read_only)
        store = IdeStore(resolved_data, read_only=read_only)
        actor = (
            default_actor
            or os.environ.get("ROCKO_APP_ACTOR")
            or os.environ.get("ROCKO_ACTOR")
            or "agent"
        )
        return handler(args_dict, store, resolved_data, actor)
    except IdeError as exc:
        return exc.to_response()
    except Exception as exc:  # pragma: no cover - defensive fallback
        return IdeError("internal.error", f"Unexpected error: {exc}", status=500).to_response()
