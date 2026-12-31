"""Read-only symbol outline extraction and multi-file refactor preview for Rocko Code IDE."""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

try:
    from .runner import (
        DEFAULT_SEARCH_TIMEOUT_SECONDS,
        MAX_SEARCH_FILE_BYTES,
        MAX_WALK_FILES,
        _iter_workspace_files,
        _matches_search_glob,
    )
    from .workspace import (
        IdeError,
        detect_language,
        make_unified_diff,
        read_utf8_file,
        resolve_workspace_path,
    )
except ImportError:
    from runner import (
        DEFAULT_SEARCH_TIMEOUT_SECONDS,
        MAX_SEARCH_FILE_BYTES,
        MAX_WALK_FILES,
        _iter_workspace_files,
        _matches_search_glob,
    )
    from workspace import (
        IdeError,
        detect_language,
        make_unified_diff,
        read_utf8_file,
        resolve_workspace_path,
    )

SYMBOL_KINDS = frozenset(
    {
        "class",
        "function",
        "async_function",
        "method",
        "interface",
        "export",
        "css_rule",
        "json_key",
    }
)

_PY_EXTS = frozenset({".py", ".pyi", ".pyw"})
_JS_TS_EXTS = frozenset({".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx"})
_RS_EXTS = frozenset({".rs"})
_GO_EXTS = frozenset({".go"})
_CSS_EXTS = frozenset({".css", ".scss", ".less"})
_JSON_EXTS = frozenset({".json", ".jsonc"})

_JS_CONTROL_WORDS = frozenset(
    {
        "if",
        "for",
        "while",
        "switch",
        "catch",
        "return",
        "new",
        "typeof",
        "delete",
        "else",
        "do",
        "try",
        "finally",
        "with",
        "super",
    }
)

_JS_INTERFACE_RE = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?(?:declare\s+)?(interface|type)\s+([A-Za-z_$][\w$]*)\b"
)
_JS_CLASS_RE = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)\b"
)
_JS_FUNC_RE = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?(async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*\("
)
_JS_ARROW_RE = re.compile(
    r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*(async\s+)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>"
)
_JS_EXPORT_CONST_RE = re.compile(
    r"^\s*export\s+(?:default\s+)?(?:const|let|var|enum)\s+([A-Za-z_$][\w$]*)\b"
)
_JS_EXPORT_LIST_RE = re.compile(r"^\s*export\s*\{([^}]+)\}")
_JS_METHOD_RE = re.compile(
    r"^\s*(?:(?:public|private|protected|static|readonly|override|get|set|async)\s+)*([A-Za-z_$#][\w$]*)\s*\([^)]*\)\s*(?::\s*[^\{;]+)?\{"
)

_RS_TYPE_RE = re.compile(
    r"^\s*(?:pub(?:\([^)]*\))?\s+)?(struct|enum)\s+([A-Za-z_]\w*)\b"
)
_RS_TRAIT_RE = re.compile(
    r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:unsafe\s+)?trait\s+([A-Za-z_]\w*)\b"
)
_RS_IMPL_RE = re.compile(
    r"^\s*(?:unsafe\s+)?impl(?:\s*<[^>]*>)?\s+(?:[A-Za-z_][\w:<>, '\s]*?\s+for\s+)?(?:[A-Za-z_]\w*::)*([A-Za-z_]\w*)"
)
_RS_FN_RE = re.compile(
    r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:const\s+)?(?:unsafe\s+)?(async\s+)?fn\s+([A-Za-z_]\w*)\b"
)
_RS_EXPORT_RE = re.compile(
    r"^\s*pub(?:\([^)]*\))?\s+(?:use|const|static|type)\s+([A-Za-z_][\w:]*)\b"
)

_GO_STRUCT_RE = re.compile(r"^\s*type\s+([A-Za-z_]\w*)\s+(?:\[[^\]]+\]\s*)?struct\b")
_GO_IFACE_RE = re.compile(r"^\s*type\s+([A-Za-z_]\w*)\s+(?:\[[^\]]+\]\s*)?interface\b")
_GO_METHOD_RE = re.compile(
    r"^\s*func\s*\(\s*[A-Za-z_]\w*\s+\*?([A-Za-z_]\w*)(?:\[[^\]]+\])?\s*\)\s*([A-Za-z_]\w*)\s*\("
)
_GO_FUNC_RE = re.compile(r"^\s*func\s+([A-Za-z_]\w*)\s*(?:\[[^\]]+\])?\s*\(")

_RS_CHAR_LIT_RE = re.compile(r"'(?:\\.[^'\n]*|[^'\\\n])'")
_JS_DECL_START_RE = re.compile(
    r"^(?:export\b|declare\b|abstract\b|async\s+function\b|function\b|class\b|interface\b|type\b|const\b|let\b|var\b|enum\b)"
)
_RS_DECL_START_RE = re.compile(
    r"^(?:pub(?:\([^)]*\))?\s+)?(?:unsafe\s+)?(?:const\s+)?(?:async\s+)?(?:fn|struct|enum|trait|impl|type|mod|use|static)\b"
)
_GO_DECL_START_RE = re.compile(r"^(?:func|type|var|const|import|package)\b")


def _strip_c_style_comments_and_strings(
    text: str, *, allow_backtick: bool = True, rust_mode: bool = False
) -> list[str]:
    """Replace comments and string contents with spaces while keeping line count & braces intact."""
    out: list[str] = []
    i = 0
    n = len(text)
    state = "code"
    quote = ""
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if state == "code":
            if ch == "/" and nxt == "/":
                out.append("  ")
                i += 2
                state = "line_comment"
            elif ch == "/" and nxt == "*":
                out.append("  ")
                i += 2
                state = "block_comment"
            elif rust_mode and ch == "'":
                cm = _RS_CHAR_LIT_RE.match(text, i)
                if cm:
                    out.append(" " * (cm.end() - cm.start()))
                    i = cm.end()
                else:
                    out.append(ch)
                    i += 1
            elif ch in ("'", '"') or (allow_backtick and ch == "`"):
                quote = ch
                out.append(" ")
                i += 1
                state = "string"
            else:
                out.append(ch)
                i += 1
        elif state == "line_comment":
            if ch == "\n":
                out.append("\n")
                state = "code"
            else:
                out.append(" ")
            i += 1
        elif state == "block_comment":
            if ch == "*" and nxt == "/":
                out.append("  ")
                i += 2
                state = "code"
            elif ch == "\n":
                out.append("\n")
                i += 1
            else:
                out.append(" ")
                i += 1
        else:  # string
            if ch == "\\" and i + 1 < n:
                out.append(" " if nxt != "\n" else " \n")
                i += 2
            elif ch == quote:
                out.append(" ")
                i += 1
                state = "code"
            elif ch == "\n":
                out.append("\n")
                i += 1
                if quote != "`":
                    state = "code"
            else:
                out.append(" ")
                i += 1
    return "".join(out).splitlines()


def _last_nonblank_1idx(clean_lines: list[str], start_idx: int, before_idx: int) -> int:
    for j in range(before_idx - 1, start_idx - 1, -1):
        if clean_lines[j].strip():
            return j + 1
    return start_idx + 1


def _find_brace_end_line(
    clean_lines: list[str],
    start_idx: int,
    *,
    after_paren: bool = False,
    start_col: int = 0,
    decl_re: re.Pattern[str] | None = None,
) -> int:
    """Find the 1-indexed closing brace line for a block starting at or shortly after start_idx."""
    depth = 0
    opened = False
    paren_depth = 0
    saw_paren = False
    seen_arrow = False
    params_closed_idx = start_idx
    n = len(clean_lines)

    for idx in range(start_idx, n):
        line = clean_lines[idx]
        if not opened:
            if idx > start_idx:
                in_params = paren_depth > 0
                if not in_params:
                    if decl_re is not None and decl_re.match(line):
                        return _last_nonblank_1idx(clean_lines, start_idx, idx)
                    if idx > params_closed_idx + 4:
                        return start_idx + 1
                elif idx > start_idx + 24:
                    return start_idx + 1

        seg = line[start_col:] if idx == start_idx and start_col > 0 else line
        j = 0
        seg_len = len(seg)
        while j < seg_len:
            ch = seg[j]
            if not opened:
                if ch == "=" and j + 1 < seg_len and seg[j + 1] == ">":
                    seen_arrow = True
                    j += 2
                    continue
                if ch == "(":
                    paren_depth += 1
                    saw_paren = True
                elif ch == ")":
                    if paren_depth > 0:
                        paren_depth -= 1
                        if paren_depth == 0:
                            params_closed_idx = idx
                elif ch == "{":
                    can_open = (saw_paren and paren_depth == 0) if after_paren else (paren_depth == 0 or seen_arrow)
                    if can_open:
                        depth = 1
                        opened = True
                elif ch == ";" and paren_depth == 0 and (not after_paren or saw_paren):
                    return idx + 1
            else:
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth <= 0:
                        return idx + 1
            j += 1
    return start_idx + 1


def _py_signature(node: ast.AST) -> str:
    if isinstance(node, ast.ClassDef):
        bases = []
        for b in node.bases[:3]:
            try:
                bases.append(ast.unparse(b))
            except Exception:
                pass
        suffix = f"({', '.join(bases)})" if bases else ""
        return f"class {node.name}{suffix}"[:120]
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
        arg_names = [a.arg for a in node.args.posonlyargs]
        arg_names.extend(a.arg for a in node.args.args)
        if node.args.vararg:
            arg_names.append(f"*{node.args.vararg.arg}")
        arg_names.extend(a.arg for a in node.args.kwonlyargs)
        if node.args.kwarg:
            arg_names.append(f"**{node.args.kwarg.arg}")
        return f"{prefix} {node.name}({', '.join(arg_names)})"[:120]
    return ""


def _outline_python(text: str, rel_path: str) -> tuple[list[dict[str, Any]], str]:
    try:
        tree = ast.parse(text, filename=rel_path)
    except RecursionError:
        return [], "Python expression exceeds parser recursion limit."
    except SyntaxError as exc:
        return [], f"SyntaxError at line {exc.lineno or 1}: {exc.msg}"

    symbols: list[dict[str, Any]] = []

    def visit_body(body: list[ast.stmt], parent_kind: str, parent_name: str) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                end_line = int(getattr(node, "end_lineno", None) or node.lineno)
                symbols.append(
                    {
                        "name": node.name,
                        "kind": "class",
                        "line": int(node.lineno),
                        "end_line": end_line,
                        "parent": parent_name,
                        "detail": _py_signature(node),
                    }
                )
                visit_body(node.body, "class", node.name)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                end_line = int(getattr(node, "end_lineno", None) or node.lineno)
                if parent_kind == "class":
                    kind = "method"
                elif isinstance(node, ast.AsyncFunctionDef):
                    kind = "async_function"
                else:
                    kind = "function"
                symbols.append(
                    {
                        "name": node.name,
                        "kind": kind,
                        "line": int(node.lineno),
                        "end_line": end_line,
                        "parent": parent_name,
                        "detail": _py_signature(node),
                    }
                )
                visit_body(node.body, "function", node.name)
            elif isinstance(node, ast.If):
                visit_body(node.body, parent_kind, parent_name)
                visit_body(node.orelse, parent_kind, parent_name)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                visit_body(node.body, parent_kind, parent_name)
            elif isinstance(node, ast.Try) or (hasattr(ast, "TryStar") and isinstance(node, ast.TryStar)):
                visit_body(node.body, parent_kind, parent_name)
                for handler in node.handlers:
                    visit_body(handler.body, parent_kind, parent_name)
                visit_body(node.orelse, parent_kind, parent_name)
                visit_body(node.finalbody, parent_kind, parent_name)

    visit_body(tree.body, "", "")
    return symbols, ""


def _outline_js_ts(text: str) -> list[dict[str, Any]]:
    raw_lines = text.splitlines()
    clean_lines = _strip_c_style_comments_and_strings(text, allow_backtick=True)
    symbols: list[dict[str, Any]] = []
    class_stack: list[tuple[str, int]] = []  # (class_name, end_line_1idx)

    for idx, raw_line in enumerate(raw_lines):
        line_no = idx + 1
        while class_stack and line_no > class_stack[-1][1]:
            class_stack.pop()
        clean_line = clean_lines[idx] if idx < len(clean_lines) else ""
        stripped = clean_line.strip()
        if not stripped:
            continue

        m = _JS_INTERFACE_RE.match(raw_line)
        if m:
            kw, name = m.group(1), m.group(2)
            end_line = _find_brace_end_line(clean_lines, idx, start_col=m.end(), decl_re=_JS_DECL_START_RE)
            symbols.append(
                {
                    "name": name,
                    "kind": "interface",
                    "line": line_no,
                    "end_line": end_line,
                    "parent": "",
                    "detail": f"{kw} {name}",
                }
            )
            continue

        m = _JS_CLASS_RE.match(raw_line)
        if m:
            name = m.group(1)
            end_line = _find_brace_end_line(clean_lines, idx, start_col=m.end(), decl_re=_JS_DECL_START_RE)
            symbols.append(
                {
                    "name": name,
                    "kind": "class",
                    "line": line_no,
                    "end_line": end_line,
                    "parent": "",
                    "detail": raw_line.strip()[:120],
                }
            )
            class_stack.append((name, end_line))
            continue

        m = _JS_FUNC_RE.match(raw_line)
        if m:
            is_async = bool(m.group(1))
            name = m.group(2)
            end_line = _find_brace_end_line(
                clean_lines, idx, after_paren=True, start_col=m.end(2), decl_re=_JS_DECL_START_RE
            )
            symbols.append(
                {
                    "name": name,
                    "kind": "async_function" if is_async else "function",
                    "line": line_no,
                    "end_line": end_line,
                    "parent": class_stack[-1][0] if class_stack else "",
                    "detail": raw_line.strip()[:120],
                }
            )
            continue

        m = _JS_ARROW_RE.match(raw_line)
        if m:
            name = m.group(1)
            is_async = bool(m.group(2))
            end_line = _find_brace_end_line(clean_lines, idx, start_col=m.end(), decl_re=_JS_DECL_START_RE)
            symbols.append(
                {
                    "name": name,
                    "kind": "async_function" if is_async else "function",
                    "line": line_no,
                    "end_line": end_line,
                    "parent": "",
                    "detail": raw_line.strip()[:120],
                }
            )
            continue

        m = _JS_EXPORT_CONST_RE.match(raw_line)
        if m:
            name = m.group(1)
            end_line = _find_brace_end_line(clean_lines, idx, start_col=m.end(), decl_re=_JS_DECL_START_RE)
            symbols.append(
                {
                    "name": name,
                    "kind": "export",
                    "line": line_no,
                    "end_line": end_line,
                    "parent": "",
                    "detail": raw_line.strip()[:120],
                }
            )
            continue

        m = _JS_EXPORT_LIST_RE.match(raw_line)
        if m:
            exported = [
                part.strip().split()[-1]
                for part in m.group(1).split(",")
                if part.strip()
            ]
            for name in exported[:16]:
                if re.fullmatch(r"[A-Za-z_$][\w$]*", name):
                    symbols.append(
                        {
                            "name": name,
                            "kind": "export",
                            "line": line_no,
                            "end_line": line_no,
                            "parent": "",
                            "detail": raw_line.strip()[:120],
                        }
                    )
            continue

        if class_stack:
            m = _JS_METHOD_RE.match(raw_line)
            if m:
                name = m.group(1)
                if name not in _JS_CONTROL_WORDS:
                    end_line = _find_brace_end_line(
                        clean_lines, idx, after_paren=True, start_col=m.end(1), decl_re=_JS_DECL_START_RE
                    )
                    symbols.append(
                        {
                            "name": name,
                            "kind": "method",
                            "line": line_no,
                            "end_line": end_line,
                            "parent": class_stack[-1][0],
                            "detail": raw_line.strip()[:120],
                        }
                    )

    return symbols


def _outline_rust(text: str) -> list[dict[str, Any]]:
    raw_lines = text.splitlines()
    clean_lines = _strip_c_style_comments_and_strings(text, allow_backtick=False, rust_mode=True)
    symbols: list[dict[str, Any]] = []
    scope_stack: list[tuple[str, int]] = []

    for idx, raw_line in enumerate(raw_lines):
        line_no = idx + 1
        while scope_stack and line_no > scope_stack[-1][1]:
            scope_stack.pop()
        clean_line = clean_lines[idx] if idx < len(clean_lines) else ""
        if not clean_line.strip():
            continue

        m = _RS_TYPE_RE.match(raw_line)
        if m:
            kw, name = m.group(1), m.group(2)
            end_line = _find_brace_end_line(clean_lines, idx, start_col=m.end(), decl_re=_RS_DECL_START_RE)
            symbols.append(
                {
                    "name": name,
                    "kind": "class",
                    "line": line_no,
                    "end_line": end_line,
                    "parent": "",
                    "detail": f"{kw} {name}",
                }
            )
            continue

        m = _RS_TRAIT_RE.match(raw_line)
        if m:
            name = m.group(1)
            end_line = _find_brace_end_line(clean_lines, idx, start_col=m.end(), decl_re=_RS_DECL_START_RE)
            symbols.append(
                {
                    "name": name,
                    "kind": "interface",
                    "line": line_no,
                    "end_line": end_line,
                    "parent": "",
                    "detail": f"trait {name}",
                }
            )
            scope_stack.append((name, end_line))
            continue

        m = _RS_IMPL_RE.match(clean_line)
        if m:
            name = m.group(1)
            end_line = _find_brace_end_line(clean_lines, idx, start_col=m.end(), decl_re=_RS_DECL_START_RE)
            scope_stack.append((name, end_line))
            continue

        m = _RS_FN_RE.match(raw_line)
        if m:
            is_async = bool(m.group(1))
            name = m.group(2)
            end_line = _find_brace_end_line(
                clean_lines, idx, after_paren=True, start_col=m.end(2), decl_re=_RS_DECL_START_RE
            )
            parent = scope_stack[-1][0] if scope_stack else ""
            kind = "method" if parent else ("async_function" if is_async else "function")
            symbols.append(
                {
                    "name": name,
                    "kind": kind,
                    "line": line_no,
                    "end_line": end_line,
                    "parent": parent,
                    "detail": raw_line.strip()[:120],
                }
            )
            continue

        m = _RS_EXPORT_RE.match(raw_line)
        if m and not scope_stack:
            name = m.group(1)
            symbols.append(
                {
                    "name": name,
                    "kind": "export",
                    "line": line_no,
                    "end_line": line_no,
                    "parent": "",
                    "detail": raw_line.strip()[:120],
                }
            )

    return symbols


def _outline_go(text: str) -> list[dict[str, Any]]:
    raw_lines = text.splitlines()
    clean_lines = _strip_c_style_comments_and_strings(text, allow_backtick=True)
    symbols: list[dict[str, Any]] = []

    for idx, raw_line in enumerate(raw_lines):
        line_no = idx + 1
        if not (clean_lines[idx] if idx < len(clean_lines) else "").strip():
            continue

        m = _GO_STRUCT_RE.match(raw_line)
        if m:
            name = m.group(1)
            end_line = _find_brace_end_line(clean_lines, idx, start_col=m.end(), decl_re=_GO_DECL_START_RE)
            symbols.append(
                {
                    "name": name,
                    "kind": "class",
                    "line": line_no,
                    "end_line": end_line,
                    "parent": "",
                    "detail": f"type {name} struct",
                }
            )
            continue

        m = _GO_IFACE_RE.match(raw_line)
        if m:
            name = m.group(1)
            end_line = _find_brace_end_line(clean_lines, idx, start_col=m.end(), decl_re=_GO_DECL_START_RE)
            symbols.append(
                {
                    "name": name,
                    "kind": "interface",
                    "line": line_no,
                    "end_line": end_line,
                    "parent": "",
                    "detail": f"type {name} interface",
                }
            )
            continue

        m = _GO_METHOD_RE.match(raw_line)
        if m:
            recv, name = m.group(1), m.group(2)
            end_line = _find_brace_end_line(
                clean_lines, idx, after_paren=True, start_col=m.end(2), decl_re=_GO_DECL_START_RE
            )
            symbols.append(
                {
                    "name": name,
                    "kind": "method",
                    "line": line_no,
                    "end_line": end_line,
                    "parent": recv,
                    "detail": raw_line.strip()[:120],
                }
            )
            continue

        m = _GO_FUNC_RE.match(raw_line)
        if m:
            name = m.group(1)
            end_line = _find_brace_end_line(
                clean_lines, idx, after_paren=True, start_col=m.end(1), decl_re=_GO_DECL_START_RE
            )
            symbols.append(
                {
                    "name": name,
                    "kind": "function",
                    "line": line_no,
                    "end_line": end_line,
                    "parent": "",
                    "detail": raw_line.strip()[:120],
                }
            )

    return symbols


def _outline_css(text: str) -> list[dict[str, Any]]:
    clean_lines = _strip_c_style_comments_and_strings(text, allow_backtick=False)
    raw_lines = text.splitlines()
    symbols: list[dict[str, Any]] = []
    depth = 0
    parent_at_rule = ""
    parent_end_line = 0
    selector_buf: list[str] = []
    selector_start_line = 0

    for idx, clean in enumerate(clean_lines):
        line_no = idx + 1
        if parent_at_rule and line_no > parent_end_line:
            parent_at_rule = ""
            parent_end_line = 0

        raw = raw_lines[idx] if idx < len(raw_lines) else ""
        stripped = clean.strip()
        if not stripped:
            continue

        if "{" in clean:
            before_brace = raw.split("{", 1)[0].strip()
            if before_brace:
                if not selector_buf:
                    selector_start_line = line_no
                selector_buf.append(before_brace)
            selector = " ".join(selector_buf).strip()
            selector = re.sub(r"\s+", " ", selector)
            start_ln = selector_start_line or line_no
            end_ln = _find_brace_end_line(clean_lines, idx)
            if selector and (depth == 0 or (depth == 1 and parent_at_rule)):
                symbols.append(
                    {
                        "name": selector[:100],
                        "kind": "css_rule",
                        "line": start_ln,
                        "end_line": end_ln,
                        "parent": parent_at_rule if depth == 1 else "",
                        "detail": selector[:120],
                    }
                )
                if depth == 0 and selector.startswith("@"):
                    parent_at_rule = selector[:60]
                    parent_end_line = end_ln
            selector_buf = []
            selector_start_line = 0
        elif depth == 0 or (depth == 1 and parent_at_rule):
            if ";" not in clean and "}" not in clean:
                if not selector_buf:
                    selector_start_line = line_no
                selector_buf.append(raw.strip())
            else:
                selector_buf = []
                selector_start_line = 0

        depth += clean.count("{") - clean.count("}")
        if depth < 0:
            depth = 0
            selector_buf = []

    return symbols


def _outline_json(text: str, *, strict_json: bool = True) -> tuple[list[dict[str, Any]], str]:
    parse_warning = ""
    if strict_json:
        try:
            json.loads(text)
        except json.JSONDecodeError as exc:
            parse_warning = f"JSONDecodeError at line {exc.lineno}: {exc.msg}"
        except (ValueError, RecursionError) as exc:
            parse_warning = f"JSON parse limit: {exc}"

    # Track containers in one pass, including compact JSON and JSONC comments.
    symbols: list[dict[str, Any]] = []
    stack: list[tuple[str, dict[str, Any] | None]] = []
    pending = None
    tokens = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:[^"\\]|\\.)*"|[{}\[\]:,]|\n|[^\s"{},:\[\]/]+', re.S)
    colon = re.compile(r"\s*:")
    line = 1
    for match in tokens.finditer(text):
        token = match.group()
        start = line
        line += token.count("\n")
        if token.startswith("/") or token in ("\n", ":"):
            continue
        if token in ("{", "["):
            if len(stack) >= 4096:
                return symbols, "JSON nesting exceeds outline limit."
            stack.append((token, pending))
        elif token in ("}", "]"):
            if stack:
                _, owner = stack.pop()
                if owner is not None:
                    owner["end_line"] = line
        elif (token.startswith('"') and 1 <= len(stack) <= 2
              and all(kind == "{" for kind, _ in stack)
              and colon.match(text, match.end())):
            owner = stack[-1][1]
            key = token[1:-1][:100]
            pending = {
                "name": key, "kind": "json_key", "line": start, "end_line": line,
                "parent": owner["name"] if owner else "",
                "detail": text[match.start():match.start()+120].split("\n", 1)[0],
            }
            if len(symbols) < 501:  # Keep one extra row to signal truncation.
                symbols.append(pending)
            continue
        pending = None

    return symbols, parse_warning


def extract_symbol_outline(
    workspace_root: Path,
    rel_path: str,
    *,
    max_symbols: int = 200,
    kinds: list[str] | None = None,
) -> dict[str, Any]:
    """Extract a bounded, structured symbol outline from one file inside workspace_root."""
    norm_rel, target = resolve_workspace_path(
        workspace_root, rel_path, allow_empty=False, forbid_git=True
    )
    text, _raw, _sha = read_utf8_file(target)
    ext = target.suffix.lower()
    language = detect_language(norm_rel)

    parse_warning = ""
    if ext in _PY_EXTS:
        parser = "ast"
        symbols, parse_warning = _outline_python(text, norm_rel)
    elif ext in _JS_TS_EXTS:
        parser = "regex"
        symbols = _outline_js_ts(text)
    elif ext in _RS_EXTS:
        parser = "regex"
        symbols = _outline_rust(text)
    elif ext in _GO_EXTS:
        parser = "regex"
        symbols = _outline_go(text)
    elif ext in _CSS_EXTS:
        parser = "css"
        symbols = _outline_css(text)
    elif ext in _JSON_EXTS:
        parser = "json"
        symbols, parse_warning = _outline_json(text, strict_json=(ext == ".json"))
    else:
        parser = "regex"
        symbols = []
        parse_warning = f"No symbol parser registered for extension '{ext or '(none)'}'."

    if kinds:
        allowed = set(kinds)
        symbols = [s for s in symbols if s["kind"] in allowed]

    for symbol in symbols:
        for field in ("name", "parent", "detail"):
            symbol[field] = symbol[field][:500]
    symbols.sort(key=lambda s: (s["line"], s["end_line"], s["name"]))
    cap = max(1, min(500, int(max_symbols)))
    truncated = len(symbols) > cap
    if truncated:
        symbols = symbols[:cap]

    res: dict[str, Any] = {
        "ok": True,
        "rel_path": norm_rel,
        "language": language,
        "parser": parser,
        "symbols": symbols,
        "total": len(symbols),
        "truncated": truncated,
    }
    if parse_warning:
        res["parse_warning"] = parse_warning[:300]
    return res


def preview_refactor(*, workspace_root: Path, **options: Any) -> dict[str, Any]:
    if not options.get("regex"):
        return _preview_refactor(workspace_root=workspace_root, **options)

    # A Python re match can hold the GIL indefinitely. A thread deadline cannot stop it.
    bootstrap = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "from code_intel import _regex_worker; _regex_worker()"
    )
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-S", "-c", bootstrap, str(Path(__file__).resolve().parent)],
            input=json.dumps([str(workspace_root), options]).encode("ascii"),
            capture_output=True, timeout=5,
        )
    except subprocess.TimeoutExpired as exc:
        raise IdeError("refactor.timeout", "Regex preview exceeded 5 seconds.", status=408) from exc
    if result.returncode:
        raise IdeError("refactor.failed", "Regex preview failed.", status=400)
    return json.loads(result.stdout)


def _regex_worker() -> None:
    root, options = json.load(sys.stdin.buffer)
    try:
        result = _preview_refactor(workspace_root=Path(root), **options)
    except IdeError as exc:
        result = exc.to_response()
    sys.stdout.buffer.write(json.dumps(result).encode("ascii"))


def _preview_refactor(
    *,
    workspace_root: Path,
    query: str,
    replacement: str,
    regex: bool = False,
    case_sensitive: bool = True,
    whole_word: bool = False,
    glob: str | None = None,
    rel_path: str = "",
    max_files: int = 25,
    max_diff_chars: int = 12000,
) -> dict[str, Any]:
    """Strictly read-only multi-file exact or regex refactor preview with unified diffs."""
    if not query:
        raise IdeError("refactor.invalid_query", "Query must be non-empty.", status=400)

    flags = 0 if case_sensitive else re.IGNORECASE
    if regex:
        pattern_text = query
        if whole_word:
            # Global flags must stay at the beginning of the expression.
            prefix = re.match(r"(?:\(\?[aiLmsux]+\))*", query).group()
            pattern_text = rf"{prefix}(?<!\w)(?:{query[len(prefix):]})(?!\w)"
    else:
        escaped = re.escape(query)
        pattern_text = rf"(?<!\w){escaped}(?!\w)" if whole_word else escaped

    try:
        compiled = re.compile(pattern_text, flags)
    except (re.error, OverflowError, RecursionError, ValueError) as exc:
        raise IdeError("refactor.invalid_regex", f"Invalid regular expression: {exc}", status=400) from exc

    norm_rel, search_target = resolve_workspace_path(
        workspace_root, rel_path, allow_empty=True, forbid_git=True
    )
    if not search_target.exists():
        raise IdeError("path.not_found", f"Refactor scope does not exist: {norm_rel}", status=404)

    root_resolved = workspace_root.resolve(strict=True)
    deadline = time.monotonic() + DEFAULT_SEARCH_TIMEOUT_SECONDS
    walk_state: dict[str, bool] = {"truncated": False}
    file_cap = max(1, min(100, int(max_files)))
    diff_budget = max(256, min(24000, int(max_diff_chars)))
    diff_used = 0

    files_scanned = 0
    total_replacements = 0
    truncated = False
    matched_entries: list[dict[str, Any]] = []

    if regex:
        try:
            compiled.sub(replacement, "")  # Validate even when the scope is empty.
        except (re.error, IndexError, OverflowError, ValueError) as exc:
            raise IdeError("refactor.invalid_replacement", f"Invalid regex replacement template: {exc}", status=400) from exc

    template = (re.findall(r"\\(?:g<[^>]+>|[0-7]{3}|[1-9][0-9]?|0[0-7]?|.)|[^\\]+", replacement, re.S)
                if regex else [replacement])

    def replace(match: re.Match[str]) -> str:
        nonlocal expanded
        # Expand one escape at a time so repeated references to a large
        # capture cannot allocate gigabytes before the size check.
        parts = []
        for token in template:
            value = match.expand(token) if regex and token.startswith("\\") else token
            expanded += len(value)
            if expanded > 2 * MAX_SEARCH_FILE_BYTES:
                raise IdeError("refactor.too_large", "Replacement expansion exceeds preview limit.", status=413)
            parts.append(value)
        return "".join(parts)

    for rel, fpath in _iter_workspace_files(
        root_resolved,
        search_target,
        max_files=MAX_WALK_FILES,
        deadline=deadline,
        state=walk_state,
    ):
        if time.monotonic() >= deadline:
            truncated = True
            break
        if not _matches_search_glob(rel, fpath.name, glob):
            continue
        try:
            if fpath.stat().st_size > MAX_SEARCH_FILE_BYTES:
                continue
        except OSError:
            continue

        try:
            text, _raw, content_sha = read_utf8_file(fpath, max_bytes=MAX_SEARCH_FILE_BYTES)
        except IdeError:
            continue

        files_scanned += 1
        expanded = 0
        new_text, count = compiled.subn(replace, text)
        if count <= 0:
            continue

        if len(matched_entries) >= file_cap:
            truncated = True
            break

        remaining = diff_budget - diff_used
        raw_diff = make_unified_diff(rel, text, new_text) if remaining else ""
        if not remaining or len(raw_diff) > remaining:
            marker = "\n... [diff truncated]\n"
            raw_diff = (raw_diff[:max(0, remaining - len(marker))] + marker)[:remaining]
            truncated = True
        diff_preview = raw_diff
        diff_used += len(diff_preview)

        total_replacements += count
        matched_entries.append(
            {
                "rel_path": rel,
                "content_sha256": content_sha,
                "replacements": count,
                "diff": diff_preview,
            }
        )

    if walk_state["truncated"]:
        truncated = True

    return {
        "ok": True,
        "read_only": True,
        "query": query,
        "replacement": replacement,
        "regex": regex,
        "case_sensitive": case_sensitive,
        "whole_word": whole_word,
        "files_scanned": files_scanned,
        "matched_files": len(matched_entries),
        "total_replacements": total_replacements,
        "truncated": truncated,
        "files": matched_entries,
    }
