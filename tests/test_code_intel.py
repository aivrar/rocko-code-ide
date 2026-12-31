"""Unit tests for Rocko Code IDE v0.1.5 symbol_outline and refactor_preview tools."""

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


if __name__ == "__main__":
    unittest.main()
