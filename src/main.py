"""Entrypoint for the Rocko Code IDE Tier 2 Agent Rocko App backend."""

from __future__ import annotations

import argparse
from collections.abc import Mapping
import copy
import json
import sys
from pathlib import Path
from typing import Any

# Ensure sibling modules in src/ are importable when invoked as `python src/main.py`.
_SRC_DIR = str(Path(__file__).resolve().parent)
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

try:
    from .tools import TOOL_HANDLERS, dispatch_tool
    from .workspace import IdeError
except ImportError:
    from tools import TOOL_HANDLERS, dispatch_tool
    from workspace import IdeError

MAX_HOST_RESULT_BYTES = 36_000
MAX_STDIN_BYTES = 4 * 1024 * 1024


def _json_byte_len(payload: Any) -> int:
    return len(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def _trim_utf8_chars(text: str, target_bytes: int, suffix: str = "") -> str:
    if target_bytes <= 0:
        return ""
    suffix_bytes = len(suffix.encode("utf-8"))
    if target_bytes <= suffix_bytes:
        return text.encode("utf-8")[:target_bytes].decode("utf-8", errors="ignore")
    budget = target_bytes - suffix_bytes
    encoded = text.encode("utf-8")
    if len(encoded) <= target_bytes:
        return text
    return encoded[:budget].decode("utf-8", errors="ignore") + suffix


def _fit_host_budget(result: dict[str, Any], max_bytes: int = MAX_HOST_RESULT_BYTES) -> dict[str, Any]:
    """Ensure responses returned to Agent Rocko's 40 KiB sync host bridge never exceed budget.

    Never introduces undeclared keys so closed output schemas remain strictly valid.
    """
    if _json_byte_len(result) <= max_bytes:
        return result

    out = copy.deepcopy(result)

    # 1. Trim diff_preview on error payloads first.
    err_obj = out.get("error")
    if isinstance(err_obj, dict) and isinstance(err_obj.get("diff_preview"), str):
        excess = _json_byte_len(out) - max_bytes
        if excess > 0:
            cur_bytes = len(err_obj["diff_preview"].encode("utf-8"))
            target = max(512, cur_bytes - excess - 256)
            err_obj["diff_preview"] = _trim_utf8_chars(
                err_obj["diff_preview"], target, "\n... [diff truncated]\n"
            )
        if _json_byte_len(out) <= max_bytes:
            return out

    # 2. Trim nested diff strings inside ide_session_state recent_diffs/activity and refactor_preview files before dropping rows.
    for list_key in ("activity", "recent_diffs", "files"):
        items = out.get(list_key)
        if isinstance(items, list):
            for cap in (2048, 512, 128, 0):
                if _json_byte_len(out) <= max_bytes:
                    return out
                for item in items:
                    if isinstance(item, dict) and isinstance(item.get("diff"), str) and len(item["diff"].encode("utf-8")) > cap:
                        item["diff"] = (
                            "" if cap == 0 else _trim_utf8_chars(item["diff"], cap, "\n... [truncated]")
                        )
                        if list_key == "files" and "truncated" in out:
                            out["truncated"] = True

    # 3. Trim large top-level text fields while preserving schema keys.
    for text_key, suffix in (
        ("content", ""),
        ("diff", "\n... [diff truncated]\n"),
        ("stdout", "\n... [output truncated]\n"),
        ("stderr", "\n... [output truncated]\n"),
    ):
        if _json_byte_len(out) <= max_bytes:
            return out
        val = out.get(text_key)
        if isinstance(val, str) and len(val) > 512:
            excess = _json_byte_len(out) - max_bytes
            cur_bytes = len(val.encode("utf-8"))
            target = max(512, cur_bytes - excess - 512)
            out[text_key] = _trim_utf8_chars(val, target, suffix)
            if "truncated" in out and isinstance(out["truncated"], bool):
                out["truncated"] = True

    # 4. Proportionally trim large lists (entries, results, symbols, files, diagnostics, activity, recent_diffs, git lists).
    list_priority = (
        "entries",
        "results",
        "symbols",
        "files",
        "diagnostics",
        "activity",
        "recent_diffs",
        "untracked",
        "unstaged",
        "staged",
        "commits",
        "open_tabs",
        "recent_files",
        "workspaces",
    )
    for _ in range(32):
        if _json_byte_len(out) <= max_bytes:
            return out
        candidates = [
            k for k in list_priority if isinstance(out.get(k), list) and len(out[k]) > 1
        ]
        if not candidates:
            break
        largest_key = max(candidates, key=lambda k: _json_byte_len(out[k]))
        seq = out[largest_key]
        new_len = max(1, (len(seq) * 3) // 4)
        if new_len == len(seq):
            new_len = len(seq) - 1
        out[largest_key] = seq[:new_len]
        if largest_key in ("entries", "results", "symbols") and "total" in out:
            out["total"] = len(out[largest_key])
        if largest_key == "files" and "matched_files" in out:
            out["matched_files"] = len(out[largest_key])
            if "total_replacements" in out:
                out["total_replacements"] = sum(row["replacements"] for row in out["files"])
        if "truncated" in out and isinstance(out["truncated"], bool):
            out["truncated"] = True

    # 5. Last resort: trim remaining top-level strings down further.
    for text_key in ("content", "diff", "stdout", "stderr"):
        if _json_byte_len(out) <= max_bytes:
            return out
        val = out.get(text_key)
        if isinstance(val, str) and val:
            out[text_key] = _trim_utf8_chars(val, 256, "\n... [truncated]\n")
            if "truncated" in out and isinstance(out["truncated"], bool):
                out["truncated"] = True

    return out


def handle_tool(
    tool_name: str,
    arguments: dict[str, Any] | None = None,
    *,
    data_dir: str | Path | None = None,
    default_actor: str | None = None,
    read_only: bool = False,
) -> dict:
    """Invoke a Rocko Code IDE tool directly in-process."""
    return dispatch_tool(
        tool_name,
        arguments,
        data_dir=data_dir,
        default_actor=default_actor,
        read_only=read_only,
    )


def invoke(
    tool: str,
    arguments: dict[str, Any] | None = None,
    context: Mapping[str, Any] | None = None,
    *,
    data_dir: str | Path | None = None,
    default_actor: str | None = None,
) -> dict:
    """Agent Rocko Tier 2 entrypoint: invoke(tool, arguments, context)."""
    eff_data_dir = data_dir
    eff_actor = default_actor
    read_only = False

    if isinstance(context, Mapping):
        if eff_data_dir is None:
            ctx_db = context.get("db_path")
            if isinstance(ctx_db, (str, Path)) and str(ctx_db).strip():
                eff_data_dir = Path(str(ctx_db)).parent
        read_only = bool(context.get("read_only"))
        if eff_actor is None:
            ctx_actor = context.get("actor")
            if isinstance(ctx_actor, str) and ctx_actor.strip():
                eff_actor = ctx_actor.strip()
            elif isinstance(ctx_actor, Mapping):
                eff_actor = str(
                    ctx_actor.get("id") or ctx_actor.get("label") or ""
                ).strip() or None

    result = handle_tool(
        tool,
        arguments,
        data_dir=eff_data_dir,
        default_actor=eff_actor,
        read_only=read_only,
    )
    if context is not None:
        return _fit_host_budget(result)
    return result


def _handle_envelope(envelope: Any, default_data_dir: str | None = None) -> dict:
    if not isinstance(envelope, dict):
        return IdeError("request.invalid", "Request payload must be a JSON object.", status=400).to_response()

    tool_name = envelope.get("tool") or envelope.get("name") or ""
    if "arguments" in envelope:
        tool_args = envelope.get("arguments")
    elif "input" in envelope:
        tool_args = envelope.get("input")
    elif "args" in envelope:
        tool_args = envelope.get("args")
    else:
        tool_args = {}

    # Never let an untrusted request envelope override an explicit CLI --data-dir.
    data_dir = default_data_dir if default_data_dir is not None else envelope.get("data_dir")
    actor = envelope.get("actor") if isinstance(envelope.get("actor"), str) else None
    result = handle_tool(
        str(tool_name),
        tool_args,
        data_dir=data_dir,
        default_actor=actor,
    )
    if "request_id" in envelope and isinstance(envelope["request_id"], str):
        return {"request_id": envelope["request_id"], "result": result}
    return result


def main(argv: list[str] | None = None) -> int:
    """CLI / JSON stdio entrypoint for Agent Rocko Tier 2 runtime."""
    parser = argparse.ArgumentParser(description="Rocko Code IDE backend entrypoint")
    parser.add_argument("--tool", help="Tool name to invoke")
    parser.add_argument("--arguments", help="JSON object string of tool arguments")
    parser.add_argument("--data-dir", help="Override app data directory")
    parser.add_argument("--list-tools", action="store_true", help="Print supported tool names as JSON")
    parsed = parser.parse_args(argv)

    if parsed.list_tools:
        print(json.dumps({"ok": True, "tools": sorted(TOOL_HANDLERS.keys())}))
        return 0

    if parsed.tool:
        raw_args = parsed.arguments or "{}"
        try:
            args_obj = json.loads(raw_args)
        except json.JSONDecodeError as exc:
            resp = IdeError("request.invalid_json", f"Invalid --arguments JSON: {exc}", status=400).to_response()
            print(json.dumps(resp))
            return 0
        resp = handle_tool(parsed.tool, args_obj, data_dir=parsed.data_dir)
        print(json.dumps(resp))
        return 0

    raw_stdin = sys.stdin.read(MAX_STDIN_BYTES + 1)
    if len(raw_stdin.encode("utf-8")) > MAX_STDIN_BYTES:
        resp = IdeError(
            "request.too_large",
            f"Stdin payload exceeds {MAX_STDIN_BYTES} byte limit.",
            status=413,
        ).to_response()
        print(json.dumps(resp))
        return 0

    stripped = raw_stdin.strip()
    if not stripped:
        resp = IdeError("request.empty", "No request JSON supplied on stdin.", status=400).to_response()
        print(json.dumps(resp))
        return 0

    # Support single JSON object (compact or pretty-printed) first.
    try:
        payload = json.loads(stripped)
        print(json.dumps(_handle_envelope(payload, default_data_dir=parsed.data_dir)))
        return 0
    except json.JSONDecodeError:
        pass

    # Fallback: NDJSON (one JSON request object per non-empty line).
    for line in stripped.splitlines():
        item = line.strip()
        if not item:
            continue
        try:
            payload = json.loads(item)
            resp = _handle_envelope(payload, default_data_dir=parsed.data_dir)
        except json.JSONDecodeError as exc:
            resp = IdeError("request.invalid_json", f"Invalid JSON line: {exc}", status=400).to_response()
        print(json.dumps(resp))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
