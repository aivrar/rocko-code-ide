"""Unit tests for Rocko Code IDE v0.1.6 symbol_outline, refactor_preview, and signal cleanup."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest import mock

if __package__:
    from .test_rocko_code_ide import BackendTestBase, ide_main, validate_against_schema
else:
    from test_rocko_code_ide import BackendTestBase, ide_main, validate_against_schema


class TestSymbolOutlineAndRefactorPreview(BackendTestBase):
    """Comprehensive tests for strictly read-only symbol_outline and refactor_preview."""

    def _call_checked(self, tool: str, args: dict | None = None, *, read_only: bool = False) -> dict:
        res = ide_main.invoke(
            tool,
            args or {},
            {"db_path": str(self.data_dir / "ide.sqlite3"), "read_only": read_only},
        )
        errors = validate_against_schema(res, self.output_schemas[tool])
        self.assertEqual(errors, [], f"{tool} schema errors: {errors}\nresp={res}")
        encoded = json.dumps(res, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        self.assertLessEqual(len(encoded), 36_000)
        return res

    def test_preview_rejects_bad_patterns_and_bounds_backtracking(self):
        self.open_default_workspace()
        (self.workspace_dir / "sample.txt").write_text("a" * 64 + "!", encoding="utf8")
        for pattern, repl, code in (
            ("a{99999999999999999}", "", "invalid_regex"),
            ("(a)", r"\g<missing>", "invalid_replacement"),
            ("(a+)+$", "", "timeout"),
        ):
            with self.subTest(pattern=pattern):
                result = self._call_checked("refactor_preview", {
                    "query": pattern, "replacement": repl, "regex": True,
                }, read_only=True)
                self.assertEqual(result["error"]["code"], "refactor." + code)

    def test_preview_expansion_and_diff_caps(self):
        self.open_default_workspace()
        for name in ("one", "two"):
            (self.workspace_dir / name).write_text("a" * 2500, encoding="utf8")
        args = {"query": "a", "replacement": "b", "max_diff_chars": 256}
        result = self._call_checked("refactor_preview", args)
        self.assertTrue(result["truncated"])
        self.assertLessEqual(sum(len(f["diff"]) for f in result["files"]), 256)
        captures = dict(args, regex=True, query="(a+)", replacement=r"\1" * 1000)
        (self.workspace_dir / "big").write_text("a" * 5000, encoding="utf8")
        self.assertEqual(self._call_checked("refactor_preview", captures)["error"]["status"], 413)
        args["replacement"] = "b" * 2000
        self.assertEqual(self._call_checked("refactor_preview", args)["error"]["status"], 413)

    def test_host_budget_marks_utf8_truncation_and_keeps_counts(self):
        result = ide_main._fit_host_budget({
            "files": [{"diff": "\U0001f334" * 1000, "replacements": 2, "rel_path": "p" * 400}
                      for _ in range(100)],
            "matched_files": 100, "total_replacements": 200, "truncated": False,
        })
        self.assertTrue(result["truncated"])
        self.assertEqual(result["total_replacements"], 2 * len(result["files"]))
        self.assertLessEqual(ide_main._json_byte_len(result), 36000)
        result = ide_main._fit_host_budget({"files": [{"diff": "x" * 40000}], "truncated": False})
        self.assertTrue(result["truncated"])

    def test_no_store_initialization_or_sidecars(self):
        for tool, args in (("symbol_outline", {"rel_path": "a.py"}),
                           ("refactor_preview", {"query": "a", "replacement": "b"})):
            self.assertEqual(self.call(tool, args)["error"]["code"], "workspace.none_active")
            self.assertEqual(list(self.data_dir.iterdir()), [])
        self.open_default_workspace()
        db = self.data_dir / "ide.sqlite3"
        before = (db.stat().st_mtime_ns, db.read_bytes())
        (self.workspace_dir / "a.py").write_text("a = 1", encoding="utf8")
        self.assertTrue(self.call("symbol_outline", {"rel_path": "a.py"})["ok"])
        self.assertTrue(self.call("refactor_preview", {"query": "a", "replacement": "b"})["ok"])
        self.assertEqual(list(self.data_dir.iterdir()), [db])
        self.assertEqual((db.stat().st_mtime_ns, db.read_bytes()), before)

    def test_compact_json_and_parser_limits(self):
        self.open_default_workspace()
        def outline(path, content):
            (self.workspace_dir / path).write_text(content, encoding="utf8")
            return self._call_checked("symbol_outline", {"rel_path": path}, read_only=True)
        result = outline("a.json", '{"a":{"b":1},"c":[{"ignore":2}]}')
        self.assertEqual([(s["name"], s["parent"]) for s in result["symbols"]],
                         [("a", ""), ("b", "a"), ("c", "")])
        self.assertTrue(outline("a.json", json.dumps({str(i): i for i in range(510)}))["truncated"])
        self.assertIn("parse_warning", outline("a.jsonc", "[" * 4100))
        with mock.patch("json.loads", side_effect=RecursionError):
            self.assertIn("parse_warning", outline("a.json", "{}"))
        with mock.patch("ast.parse", side_effect=RecursionError):
            self.assertIn("parse_warning", outline("a.py", "x = 1"))
        self.assertTrue(outline("a.ts", "interface " + "x" * 40000 + " {}")["ok"])

    def test_whole_word_regex_and_scope(self):
        self.open_default_workspace()
        (self.workspace_dir / "a.txt").write_text("foo food bar barbar", encoding="utf8")
        args = {"query": "(?i)FOO|bar", "regex": True, "whole_word": True, "replacement": "x"}
        self.assertEqual(self._call_checked("refactor_preview", args)["total_replacements"], 2)
        paths = ["../outside", ".git/config"]
        if os.name == "nt":
            paths.extend(["a.txt:stream", ".git./config", "NUL"])
        for path in paths:
            for tool, payload in (("symbol_outline", {}), ("refactor_preview", args)):
                result = self._call_checked(tool, dict(payload, rel_path=path))
                self.assertEqual(result["error"]["status"], 403, result)

    def test_outline_ignores_late_results_under_strict_csp(self):
        import shutil
        ui = Path(__file__).resolve().parents[1] / "ui"
        html = (ui / "index.html").read_text(encoding="utf8")
        self.assertNotIn("unsafe-inline", html)
        self.assertNotRegex(html, r"(?i)\s(?:on\w+|style)=")
        js = (ui / "app.js").read_text(encoding="utf8")
        refresh = js[js.index("let outlineRequest"):js.index("async function runRefactorPreview")]
        node_bin = shutil.which("node")
        if not node_bin:
            return
        subprocess.run([node_bin, "--input-type=module"], input=refresh + """
            const state = {}, activeWorkspacePath = () => 'ws', isCurrentWorkspace = () => true;
            const renderOutlinePanel = () => {}, normalizeRelPath = x => x;
            const pending = [], callTool = () => new Promise(resolve => pending.push(resolve));
            const first = refreshSymbolOutline('first'), last = refreshSymbolOutline('last');
            pending[1]({symbols: ['new']}); await last;
            pending[0]({symbols: ['old']}); await first;
            if (state.outlinePath !== 'last' || state.outlineSymbols[0] !== 'new') process.exit(1);
        """, text=True, check=True)

    def test_symbol_outline_python_ast_and_read_only_invariance(self) -> None:
        self.open_default_workspace()
        py_src = (
            "class Engine:\n"
            "    def start(self, host: str) -> None:\n"
            "        pass\n"
            "\n"
            "    async def fetch(self, url: str) -> str:\n"
            "        return url\n"
            "\n"
            "def helper(x, y):\n"
            "    def inner(z):\n"
            "        return z\n"
            "    return inner(x + y)\n"
            "\n"
            "async def run_job(job_id: str):\n"
            "    return job_id\n"
        )
        (self.workspace_dir / "engine.py").write_text(py_src, encoding="utf-8")

        before = self.call("ide_session_state", {"action": "get"})
        res = self._call_checked("symbol_outline", {"rel_path": "engine.py"}, read_only=True)
        after = self.call("ide_session_state", {"action": "get"})

        self.assertTrue(res["ok"], res)
        self.assertEqual(res["parser"], "ast")
        self.assertEqual(res["language"], "python")
        self.assertFalse(res["truncated"])
        # Strictly read-only: no revision bump, no tab opened, no activity entry added
        self.assertEqual(after["revision"], before["revision"])
        self.assertEqual(after["open_tabs"], before["open_tabs"])
        self.assertEqual(len(after["activity"]), len(before["activity"]))

        got = [(s["kind"], s["name"], s["parent"], s["line"], s["end_line"]) for s in res["symbols"]]
        self.assertEqual(
            got,
            [
                ("class", "Engine", "", 1, 6),
                ("method", "start", "Engine", 2, 3),
                ("method", "fetch", "Engine", 5, 6),
                ("function", "helper", "", 8, 11),
                ("function", "inner", "helper", 9, 10),
                ("async_function", "run_job", "", 13, 14),
            ],
        )

        # Filtering by kinds works cleanly
        only_methods = self._call_checked(
            "symbol_outline",
            {"rel_path": "engine.py", "kinds": ["method"]},
        )
        self.assertTrue(only_methods["ok"])
        self.assertEqual([s["name"] for s in only_methods["symbols"]], ["start", "fetch"])

        # Broken Python syntax yields graceful warning without crashing
        (self.workspace_dir / "broken.py").write_text("def oops(:\n  pass\n", encoding="utf-8")
        broken = self._call_checked("symbol_outline", {"rel_path": "broken.py"})
        self.assertTrue(broken["ok"])
        self.assertEqual(broken["symbols"], [])
        self.assertIn("SyntaxError", broken.get("parse_warning", ""))

    def test_symbol_outline_ts_js_rust_go_css_json(self) -> None:
        self.open_default_workspace()

        # TypeScript / TSX
        (self.workspace_dir / "widget.tsx").write_text(
            "export interface UserCardProps {\n"
            "  name: string;\n"
            "}\n"
            "export const VERSION = '1.0';\n"
            "export class UserService {\n"
            "  async loadUser(id: string) {\n"
            "    return id;\n"
            "  }\n"
            "}\n"
            "export async function fetchAll() {\n"
            "  return [];\n"
            "}\n"
            "export function renderCard(p: UserCardProps) {\n"
            "  return p.name;\n"
            "}\n",
            encoding="utf-8",
        )
        ts_res = self._call_checked("symbol_outline", {"rel_path": "widget.tsx"})
        self.assertTrue(ts_res["ok"])
        ts_pairs = {(s["kind"], s["name"], s["parent"]) for s in ts_res["symbols"]}
        self.assertIn(("interface", "UserCardProps", ""), ts_pairs)
        self.assertIn(("export", "VERSION", ""), ts_pairs)
        self.assertIn(("class", "UserService", ""), ts_pairs)
        self.assertIn(("method", "loadUser", "UserService"), ts_pairs)
        self.assertIn(("async_function", "fetchAll", ""), ts_pairs)
        self.assertIn(("function", "renderCard", ""), ts_pairs)

        # Rust
        (self.workspace_dir / "lib.rs").write_text(
            "pub const LIMIT: usize = 64;\n"
            "pub struct Counter {\n"
            "    val: i32,\n"
            "}\n"
            "pub trait Resettable {\n"
            "    fn reset(&mut self);\n"
            "}\n"
            "impl Counter {\n"
            "    pub fn inc(&mut self) {\n"
            "        self.val += 1;\n"
            "    }\n"
            "}\n"
            "pub async fn serve() {\n"
            "}\n",
            encoding="utf-8",
        )
        rs_res = self._call_checked("symbol_outline", {"rel_path": "lib.rs"})
        self.assertTrue(rs_res["ok"])
        rs_pairs = {(s["kind"], s["name"], s["parent"]) for s in rs_res["symbols"]}
        self.assertIn(("export", "LIMIT", ""), rs_pairs)
        self.assertIn(("class", "Counter", ""), rs_pairs)
        self.assertIn(("interface", "Resettable", ""), rs_pairs)
        self.assertIn(("method", "inc", "Counter"), rs_pairs)
        self.assertIn(("async_function", "serve", ""), rs_pairs)

        # Go
        (self.workspace_dir / "server.go").write_text(
            "package main\n"
            "type Config struct {\n"
            "    Port int\n"
            "}\n"
            "type Runner interface {\n"
            "    Run() error\n"
            "}\n"
            "func (c *Config) Addr() string {\n"
            "    return ':8080'\n"
            "}\n"
            "func main() {\n"
            "}\n",
            encoding="utf-8",
        )
        go_res = self._call_checked("symbol_outline", {"rel_path": "server.go"})
        self.assertTrue(go_res["ok"])
        go_pairs = {(s["kind"], s["name"], s["parent"]) for s in go_res["symbols"]}
        self.assertIn(("class", "Config", ""), go_pairs)
        self.assertIn(("interface", "Runner", ""), go_pairs)
        self.assertIn(("method", "Addr", "Config"), go_pairs)
        self.assertIn(("function", "main", ""), go_pairs)

        # CSS
        (self.workspace_dir / "theme.css").write_text(
            "/* comment */\n"
            ".panel {\n"
            "  color: #fff;\n"
            "}\n"
            "@media (max-width: 720px) {\n"
            "  .panel {\n"
            "    display: block;\n"
            "  }\n"
            "}\n",
            encoding="utf-8",
        )
        css_res = self._call_checked("symbol_outline", {"rel_path": "theme.css"})
        self.assertTrue(css_res["ok"])
        self.assertEqual(css_res["parser"], "css")
        css_names = [s["name"] for s in css_res["symbols"]]
        self.assertIn(".panel", css_names)
        self.assertIn("@media (max-width: 720px)", css_names)
        self.assertTrue(all(s["kind"] == "css_rule" for s in css_res["symbols"]))

        # JSON
        (self.workspace_dir / "pkg.json").write_text(
            '{\n'
            '  "name": "demo",\n'
            '  "scripts": {\n'
            '    "test": "pytest"\n'
            '  }\n'
            '}\n',
            encoding="utf-8",
        )
        json_res = self._call_checked("symbol_outline", {"rel_path": "pkg.json"})
        self.assertTrue(json_res["ok"])
        self.assertEqual(json_res["parser"], "json")
        json_pairs = [(s["name"], s["parent"]) for s in json_res["symbols"]]
        self.assertIn(("name", ""), json_pairs)
        self.assertIn(("scripts", ""), json_pairs)
        self.assertIn(("test", "scripts"), json_pairs)

    def test_symbol_outline_enforces_workspace_containment(self) -> None:
        self.open_default_workspace()
        (self.workspace_dir / ".git").mkdir()
        (self.workspace_dir / ".git" / "config").write_text("[core]\n", encoding="utf-8")
        for bad in ("../outside/secret.py", ".git/config", r"C:\Windows\win.ini", "/mnt/c/test.py"):
            with self.subTest(bad=bad):
                res = self._call_checked("symbol_outline", {"rel_path": bad})
                self.assertFalse(res["ok"])
                self.assertEqual(res["error"]["status"], 403)

    def test_refactor_preview_exact_regex_whole_word_and_never_mutates_disk(self) -> None:
        self.open_default_workspace()
        (self.workspace_dir / "src").mkdir()
        a_path = self.workspace_dir / "src" / "alpha.py"
        b_path = self.workspace_dir / "src" / "beta.py"
        skip_path = self.workspace_dir / "notes.md"
        git_cfg = self.workspace_dir / ".git" / "config"
        git_cfg.parent.mkdir()

        a_orig = "def old_api(x):\n    return old_api_helper(x) + old_api(x)\n"
        b_orig = "from alpha import old_api\nVAL = old_api(1)\n"
        skip_orig = "old_api mentioned in docs\n"
        git_orig = "old_api in git\n"

        a_path.write_text(a_orig, encoding="utf-8")
        b_path.write_text(b_orig, encoding="utf-8")
        skip_path.write_text(skip_orig, encoding="utf-8")
        git_cfg.write_text(git_orig, encoding="utf-8")

        before = self.call("ide_session_state", {"action": "get"})

        # Whole-word + glob filter: matches old_api in .py, skips old_api_helper, skips notes.md & .git/config
        res = self._call_checked(
            "refactor_preview",
            {
                "query": "old_api",
                "replacement": "new_api",
                "whole_word": True,
                "glob": "*.py",
            },
            read_only=True,
        )
        after = self.call("ide_session_state", {"action": "get"})

        self.assertTrue(res["ok"], res)
        self.assertTrue(res["read_only"])
        self.assertEqual(res["matched_files"], 2)
        self.assertEqual(res["total_replacements"], 4)
        self.assertEqual(sorted(f["rel_path"] for f in res["files"]), ["src/alpha.py", "src/beta.py"])
        for entry in res["files"]:
            self.assertEqual(len(entry["content_sha256"]), 64)
            self.assertIn("-def old_api" if entry["rel_path"].endswith("alpha.py") else "-from alpha", entry["diff"])
            self.assertIn("+def new_api" if entry["rel_path"].endswith("alpha.py") else "+from alpha", entry["diff"])
            self.assertNotIn("new_api_helper", entry["diff"])

        # Verify ZERO disk mutation and ZERO session mutation!
        self.assertEqual(a_path.read_text(encoding="utf-8"), a_orig)
        self.assertEqual(b_path.read_text(encoding="utf-8"), b_orig)
        self.assertEqual(skip_path.read_text(encoding="utf-8"), skip_orig)
        self.assertEqual(git_cfg.read_text(encoding="utf-8"), git_orig)
        self.assertEqual(after["revision"], before["revision"])
        self.assertEqual(len(after["activity"]), len(before["activity"]))

        # Regex capture group preview works cleanly
        rx = self._call_checked(
            "refactor_preview",
            {
                "query": r"old_api(_\w+)?",
                "replacement": r"v2_api\1",
                "regex": True,
                "rel_path": "src/alpha.py",
            },
        )
        self.assertTrue(rx["ok"], rx)
        self.assertEqual(rx["matched_files"], 1)
        self.assertEqual(rx["total_replacements"], 3)
        self.assertIn("v2_api_helper", rx["files"][0]["diff"])
        self.assertEqual(a_path.read_text(encoding="utf-8"), a_orig)

        # Invalid regex & invalid replacement template return structured 400
        bad_rx = self._call_checked(
            "refactor_preview", {"query": "[unclosed", "replacement": "x", "regex": True}
        )
        self.assertFalse(bad_rx["ok"])
        self.assertEqual(bad_rx["error"]["code"], "refactor.invalid_regex")

        bad_repl = self._call_checked(
            "refactor_preview", {"query": "old_api", "replacement": r"\9", "regex": True}
        )
        self.assertFalse(bad_repl["ok"])
        self.assertEqual(bad_repl["error"]["code"], "refactor.invalid_replacement")

        # Literal replacement treats backslashes literally (never raises regex error)
        lit = self._call_checked(
            "refactor_preview",
            {"query": "old_api", "replacement": r"new\1api", "regex": False, "rel_path": "src/beta.py"},
        )
        self.assertTrue(lit["ok"], lit)
        self.assertIn(r"new\1api", lit["files"][0]["diff"])

        # Preview SHA-256 plugs straight into file_patch cleanly!
        beta_entry = next(f for f in res["files"] if f["rel_path"] == "src/beta.py")
        patched = self.call(
            "file_patch",
            {
                "rel_path": "src/beta.py",
                "expected_sha256": beta_entry["content_sha256"],
                "target": "old_api",
                "replacement": "new_api",
                "replace_all": True,
            },
        )
        self.assertTrue(patched["ok"], patched)
        self.assertEqual(patched["replacements"], 2)

    def test_wave10_symbol_outline_destructured_params_memo_asi_rust_lifetimes_and_python_blocks(self) -> None:
        self.open_default_workspace()

        # 1) JS/TS: destructured params, memo(() => { ... }), and ASI top-level declaration boundary
        (self.workspace_dir / "components.tsx").write_text(
            "export const VERSION = '1.0'\n"
            "export function renderCard({ title, count }: { title: string; count: number }) {\n"
            "  return `${title}: ${count}`;\n"
            "}\n"
            "export const MemoCard = memo(() => {\n"
            "  return 1;\n"
            "});\n"
            "export const MemoPropsCard = memo(({ a, b }) => {\n"
            "  return a + b;\n"
            "});\n"
            "export class Panel {\n"
            "  draw({ width, height }) {\n"
            "    return width * height;\n"
            "  }\n"
            "}\n",
            encoding="utf-8",
        )
        ts_res = self._call_checked("symbol_outline", {"rel_path": "components.tsx"}, read_only=True)
        self.assertTrue(ts_res["ok"], ts_res)
        ts_by_name = {s["name"]: s for s in ts_res["symbols"]}
        self.assertEqual((ts_by_name["VERSION"]["line"], ts_by_name["VERSION"]["end_line"]), (1, 1))
        self.assertEqual((ts_by_name["renderCard"]["line"], ts_by_name["renderCard"]["end_line"]), (2, 4))
        self.assertEqual((ts_by_name["MemoCard"]["line"], ts_by_name["MemoCard"]["end_line"]), (5, 7))
        self.assertEqual((ts_by_name["MemoPropsCard"]["line"], ts_by_name["MemoPropsCard"]["end_line"]), (8, 10))
        self.assertEqual((ts_by_name["Panel"]["line"], ts_by_name["Panel"]["end_line"]), (11, 15))
        self.assertEqual((ts_by_name["draw"]["line"], ts_by_name["draw"]["end_line"]), (12, 14))
        self.assertEqual(ts_by_name["draw"]["parent"], "Panel")

        # 2) Rust: lifetimes ('a) vs char literals ('{', '\''), and impl<'a> Lexer { ... }
        (self.workspace_dir / "lexer.rs").write_text(
            "pub struct Lexer<'a> {\n"
            "    src: &'a str,\n"
            "}\n"
            "impl<'a> Lexer<'a> {\n"
            "    pub fn is_open(&self, c: char) -> bool {\n"
            "        c == '{' || c == '\\''\n"
            "    }\n"
            "    pub fn slice(&self) -> &'a str {\n"
            "        self.src\n"
            "    }\n"
            "}\n"
            "impl<'a> SimpleLexer {\n"
            "    pub fn reset(&mut self) {\n"
            "    }\n"
            "}\n",
            encoding="utf-8",
        )
        rs_res = self._call_checked("symbol_outline", {"rel_path": "lexer.rs"}, read_only=True)
        self.assertTrue(rs_res["ok"], rs_res)
        rs_by_name = {s["name"]: s for s in rs_res["symbols"]}
        self.assertEqual((rs_by_name["Lexer"]["line"], rs_by_name["Lexer"]["end_line"]), (1, 3))
        self.assertEqual(rs_by_name["is_open"]["kind"], "method")
        self.assertEqual(rs_by_name["is_open"]["parent"], "Lexer")
        self.assertEqual((rs_by_name["is_open"]["line"], rs_by_name["is_open"]["end_line"]), (5, 7))
        self.assertEqual(rs_by_name["slice"]["kind"], "method")
        self.assertEqual(rs_by_name["slice"]["parent"], "Lexer")
        self.assertEqual((rs_by_name["slice"]["line"], rs_by_name["slice"]["end_line"]), (8, 10))
        self.assertEqual(rs_by_name["reset"]["kind"], "method")
        self.assertEqual(rs_by_name["reset"]["parent"], "SimpleLexer")
        self.assertEqual((rs_by_name["reset"]["line"], rs_by_name["reset"]["end_line"]), (13, 14))

        # 3) Python: If / Try / Except / Else / Finally / With traversal preserving parent
        (self.workspace_dir / "compat.py").write_text(
            "import os\n"
            "if os.name == 'nt':\n"
            "    def win_helper():\n"
            "        return 1\n"
            "else:\n"
            "    def posix_helper():\n"
            "        return 2\n"
            "try:\n"
            "    def fast_path():\n"
            "        return 3\n"
            "except Exception:\n"
            "    def fallback_path():\n"
            "        return 4\n"
            "else:\n"
            "    def ok_path():\n"
            "        return 5\n"
            "finally:\n"
            "    def cleanup_path():\n"
            "        return 6\n"
            "class Runner:\n"
            "    with open('x') as _f:\n"
            "        def run_inside_with(self):\n"
            "            return 7\n",
            encoding="utf-8",
        )
        py_res = self._call_checked("symbol_outline", {"rel_path": "compat.py"}, read_only=True)
        self.assertTrue(py_res["ok"], py_res)
        py_pairs = {(s["kind"], s["name"], s["parent"]) for s in py_res["symbols"]}
        for expected in (
            ("function", "win_helper", ""),
            ("function", "posix_helper", ""),
            ("function", "fast_path", ""),
            ("function", "fallback_path", ""),
            ("function", "ok_path", ""),
            ("function", "cleanup_path", ""),
            ("class", "Runner", ""),
            ("method", "run_inside_with", "Runner"),
        ):
            self.assertIn(expected, py_pairs)

    def test_wave10_sigterm_kills_active_child_process_tree_zero_orphans(self) -> None:
        import signal
        import sys
        import time

        self.open_default_workspace()
        src_dir = Path(__file__).resolve().parents[1] / "src"

        if os.name == "posix":
            # Live POSIX integration test: worker runs _run_subprocess spawning a child that spawns a
            # grandchild sleeper; sending SIGTERM to worker must kill BOTH child AND grandchild cleanly!
            pid_file = self.workspace_dir / "grandchild.pid"
            grandchild_script = self.workspace_dir / "spawn_tree.py"
            grandchild_script.write_text(
                "import subprocess, sys, time\n"
                "gc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                f"open({str(pid_file)!r}, 'w').write(str(gc.pid))\n"
                "time.sleep(60)\n",
                encoding="utf-8",
            )
            worker_code = (
                f"import sys; from pathlib import Path; sys.path.insert(0, {str(src_dir)!r})\n"
                "import runner\n"
                f"runner._run_subprocess([sys.executable, {str(grandchild_script)!r}], "
                f"cwd=Path({str(self.workspace_dir)!r}), data_dir=Path({str(self.data_dir)!r}), timeout_seconds=30)\n"
            )
            worker = subprocess.Popen([sys.executable, "-c", worker_code])
            try:
                deadline = time.monotonic() + 10.0
                while not pid_file.is_file() or not pid_file.read_text(encoding="utf-8").strip():
                    if time.monotonic() > deadline:
                        self.fail("Grandchild PID file was not written in time")
                    time.sleep(0.05)
                gc_pid = int(pid_file.read_text(encoding="utf-8").strip())
                worker.send_signal(signal.SIGTERM)
                worker.wait(timeout=5.0)
                # Poll briefly for grandchild exit (must NOT survive as an orphan!)
                alive = True
                for _ in range(30):
                    try:
                        os.kill(gc_pid, 0)
                    except ProcessLookupError:
                        alive = False
                        break
                    except PermissionError:
                        alive = True
                    time.sleep(0.05)
                if alive:
                    try:
                        os.kill(gc_pid, signal.SIGKILL)
                    except OSError:
                        pass
                self.assertFalse(alive, f"Grandchild PID {gc_pid} escaped as orphan after worker SIGTERM!")
            finally:
                if worker.poll() is None:
                    worker.kill()
                    worker.wait(timeout=2.0)
        else:
            # Windows verification: verify signal handler installation, active child registration, and
            # _terminate_active_children invoking _terminate_process_tree on SIGTERM before exiting.
            if __package__:
                from .test_rocko_code_ide import ide_runner
            else:
                from test_rocko_code_ide import ide_runner

            installed: dict[int, object] = {}
            orig_signal = signal.signal

            def fake_signal(sig, handler):
                prev = installed.get(sig, signal.SIG_DFL)
                installed[sig] = handler
                return prev

            orig_popen = subprocess.Popen
            real_wait = orig_popen.wait
            terminated: list[int] = []

            def fake_terminate(proc):
                terminated.append(proc.pid)
                proc.kill()
                real_wait(proc, timeout=2.0)

            child_script = self.workspace_dir / "sleep_short.py"
            child_script.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")

            captured_proc: list[subprocess.Popen] = []

            def intercept_popen(*a, **kw):
                p = orig_popen(*a, **kw)
                captured_proc.append(p)
                return p

            def trigger_sigterm_wait(self_proc, timeout=None):
                handler = installed.get(signal.SIGTERM)
                self.assertTrue(callable(handler), "SIGTERM handler must be installed during _run_subprocess")
                self.assertIn(self_proc.pid, ide_runner._ACTIVE_CHILDREN)
                handler(signal.SIGTERM, None)

            with mock.patch.object(ide_runner.signal, "signal", side_effect=fake_signal), \
                 mock.patch.object(ide_runner, "_terminate_process_tree", side_effect=fake_terminate), \
                 mock.patch.object(orig_popen, "wait", trigger_sigterm_wait), \
                 mock.patch.object(ide_runner.subprocess, "Popen", side_effect=intercept_popen):
                with self.assertRaises(SystemExit) as cm:
                    ide_runner._run_subprocess(
                        [sys.executable, str(child_script)],
                        cwd=self.workspace_dir,
                        data_dir=self.data_dir,
                        timeout_seconds=10,
                    )
            self.assertEqual(cm.exception.code, 128 + int(signal.SIGTERM))
            self.assertTrue(captured_proc)
            self.assertIn(captured_proc[0].pid, terminated)
            self.assertNotIn(captured_proc[0].pid, ide_runner._ACTIVE_CHILDREN)
            self.assertIsNotNone(captured_proc[0].poll())


if __name__ == "__main__":
    unittest.main()
