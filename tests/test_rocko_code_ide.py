"""Comprehensive pure-stdlib unittest suite for Rocko Code IDE."""

from __future__ import annotations

import gc
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import warnings
from pathlib import Path
from unittest import mock

APP_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = APP_ROOT / "src"
UI_DIR = APP_ROOT / "ui"
MANIFEST_PATH = APP_ROOT / "rocko-app.json"

if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import main as ide_main  # noqa: E402
import runner as ide_runner  # noqa: E402
import store as ide_store  # noqa: E402
import tools as ide_tools  # noqa: E402
import workspace as ide_workspace  # noqa: E402


def _find_js_test_command() -> list[str] | None:
    """Return bundled verified JS runtime command when available, or node on PATH."""
    try:
        from agent_rocko.javascript_runtime import javascript_test_command

        cmd = list(javascript_test_command())
        if cmd:
            return cmd
    except Exception:
        pass
    node_bin = shutil.which("node")
    if node_bin:
        return [node_bin]
    return None

EXPECTED_TOOLS = {
    "workspace_list",
    "workspace_open",
    "tree_list",
    "file_read",
    "file_write",
    "file_patch",
    "file_manage",
    "code_search",
    "git_status",
    "git_action",
    "diagnostics_check",
    "command_run",
    "ide_session_state",
    "vscode_server_status",
    "symbol_outline",
    "refactor_preview",
}


def validate_against_schema(value, schema: dict, path: str = "$") -> list[str]:
    """Minimal recursive JSON Schema validator for verifying manifest contracts."""
    errors: list[str] = []
    expected_type = schema.get("type")
    if expected_type == "object":
        if not isinstance(value, dict):
            return [f"{path}: expected object, got {type(value).__name__}"]
        props = schema.get("properties", {})
        for req in schema.get("required", []):
            if req not in value:
                errors.append(f"{path}: missing required key '{req}'")
        if schema.get("additionalProperties") is False:
            for key in value:
                if key not in props:
                    errors.append(f"{path}: unexpected key '{key}'")
        for key, item_val in value.items():
            if key in props:
                errors.extend(validate_against_schema(item_val, props[key], f"{path}.{key}"))
    elif expected_type == "array":
        if not isinstance(value, list):
            return [f"{path}: expected array, got {type(value).__name__}"]
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for idx, elem in enumerate(value):
                errors.extend(validate_against_schema(elem, item_schema, f"{path}[{idx}]"))
    elif expected_type == "string":
        if not isinstance(value, str):
            return [f"{path}: expected string, got {type(value).__name__}"]
        if "enum" in schema and value not in schema["enum"]:
            errors.append(f"{path}: '{value}' not in enum {schema['enum']}")
    elif expected_type == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            return [f"{path}: expected integer, got {type(value).__name__}"]
    elif expected_type == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return [f"{path}: expected number, got {type(value).__name__}"]
    elif expected_type == "boolean":
        if not isinstance(value, bool):
            return [f"{path}: expected boolean, got {type(value).__name__}"]
    return errors


class TestManifestAndStaticContracts(unittest.TestCase):
    """Verify rocko-app.json, UI sandbox/CSP rules, docs, license, and attribution hygiene."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        cls.tools_by_name = {t["name"]: t for t in cls.manifest["tools"]}

    def test_manifest_top_level_contract(self) -> None:
        m = self.manifest
        self.assertEqual(m["schema_version"], 1)
        self.assertEqual(m["app_id"], "rocko-code-ide")
        self.assertEqual(m["name"], "Rocko Code IDE")
        self.assertEqual(m["version"], "0.1.5")
        self.assertEqual(m["tier"], 2)
        self.assertEqual(m["uses_rocko_components"], [])
        self.assertIs(m["isolate_from_shared"], True)
        self.assertEqual(
            m["python"],
            {
                "version": "3.14.7",
                "entrypoint": "src/main.py",
                "requirements": [],
                "allow_source_builds": False,
            },
        )
        self.assertEqual(
            m["permissions"],
            ["data.read", "data.write", "workspace.read", "workspace.write"],
        )
        self.assertEqual(m["ui"]["entrypoint"], "ui/index.html")
        self.assertEqual(m["resources"]["gpu"], False)
        self.assertEqual(m["resources"]["min_vram_mb"], 0)
        self.assertEqual(m["resources"]["max_timeout_seconds"], 600)

    def test_manifest_all_16_tools_and_closed_schemas(self) -> None:
        tool_names = [t["name"] for t in self.manifest["tools"]]
        self.assertEqual(len(tool_names), 16)
        self.assertEqual(set(tool_names), EXPECTED_TOOLS)

        top_perms = set(self.manifest["permissions"])
        for tool in self.manifest["tools"]:
            self.assertEqual(tool["handler"], "python")
            self.assertTrue(set(tool["permissions"]).issubset(top_perms), tool["name"])
            self._assert_closed_and_bounded(tool["input_schema"], f"{tool['name']}.input", is_input=True, depth=0)
            self._assert_closed_and_bounded(tool["output_schema"], f"{tool['name']}.output", is_input=False, depth=0)
            self.assertIn("ok", tool["output_schema"].get("required", []))

    def _assert_closed_and_bounded(self, schema: dict, label: str, *, is_input: bool, depth: int) -> None:
        self.assertLessEqual(depth, 4, f"Schema too deep at {label}")
        allowed_schema_keys = {
            "type", "properties", "required", "additionalProperties",
            "items", "enum", "minimum", "maximum", "maxLength", "maxItems", "description",
        }
        unknown_keys = set(schema.keys()) - allowed_schema_keys
        self.assertEqual(unknown_keys, set(), f"Unsupported Agent Rocko schema keys at {label}: {unknown_keys}")
        for forbidden in ("$ref", "oneOf", "anyOf", "allOf", "patternProperties"):
            self.assertNotIn(forbidden, schema, f"Forbidden keyword {forbidden} at {label}")

        t = schema.get("type")
        if t == "object":
            self.assertIs(schema.get("additionalProperties"), False, f"Missing additionalProperties:false at {label}")
            for k, prop in schema.get("properties", {}).items():
                self._assert_closed_and_bounded(prop, f"{label}.{k}", is_input=is_input, depth=depth + 1)
        elif t == "array":
            if is_input:
                self.assertIn("maxItems", schema, f"Missing maxItems at {label}")
            self.assertIn("items", schema, f"Missing items at {label}")
            self._assert_closed_and_bounded(schema["items"], f"{label}[]", is_input=is_input, depth=depth + 1)
        elif t == "string" and is_input:
            self.assertTrue(
                "maxLength" in schema or "enum" in schema,
                f"Input string missing maxLength/enum at {label}",
            )
        elif t in ("integer", "number") and is_input:
            self.assertIn("minimum", schema, f"Input number missing minimum at {label}")
            self.assertIn("maximum", schema, f"Input number missing maximum at {label}")

    def test_ui_bridge_and_csp_static_contract(self) -> None:
        bridge_text = (UI_DIR / "bridge.js").read_text(encoding="utf-8")
        app_text = (UI_DIR / "app.js").read_text(encoding="utf-8")

        # Bridge must send "arguments" (never "args") in app.invoke envelope.
        invoke_match = re.search(r"type:\s*['\"]app\.invoke['\"][\s\S]{0,400}\}", bridge_text)
        self.assertIsNotNone(invoke_match, "Could not locate app.invoke envelope in ui/bridge.js")
        envelope_block = invoke_match.group(0)
        self.assertIn("arguments:", envelope_block)
        self.assertNotRegex(envelope_block, r"\bargs\s*:")

        # Scan all UI assets for forbidden patterns.
        ui_files = sorted(UI_DIR.glob("*"))
        self.assertGreaterEqual(len(ui_files), 5)
        for fpath in ui_files:
            content = fpath.read_text(encoding="utf-8")
            self.assertNotIn("innerHTML", content, f"innerHTML found in {fpath.name}")
            self.assertNotIn("outerHTML", content, f"outerHTML found in {fpath.name}")
            self.assertNotIn("document.write", content, f"document.write found in {fpath.name}")
            self.assertNotRegex(content, r"\beval\s*\(", f"eval() found in {fpath.name}")
            self.assertNotRegex(content, r"\bnew\s+Function\b", f"new Function found in {fpath.name}")
            self.assertNotRegex(content, r"\bfetch\s*\(", f"fetch() found in {fpath.name}")
            self.assertNotRegex(content, r"https?://", f"External URL found in {fpath.name}")

            if fpath.suffix == ".js":
                for m in re.finditer(r"replaceChildren\([^\n;]+\)", content):
                    self.assertIn(
                        ".filter(Boolean)",
                        m.group(0),
                        f"replaceChildren without .filter(Boolean) in {fpath.name}: {m.group(0)}",
                    )

        # Every tool invoked by ui/app.js must exist in rocko-app.json.
        invoked_tools = set(re.findall(r"callTool\(\s*['\"]([a-z0-9_]+)['\"]", app_text))
        self.assertTrue(invoked_tools, "Expected UI to invoke backend tools")
        self.assertTrue(
            invoked_tools.issubset(EXPECTED_TOOLS),
            f"UI invokes unknown tools: {invoked_tools - EXPECTED_TOOLS}",
        )
        self.assertEqual(invoked_tools, EXPECTED_TOOLS, "All 16 backend tools should be wired into ui/app.js")

    def test_no_shell_true_and_docs_and_license(self) -> None:
        for py_file in SRC_DIR.glob("*.py"):
            src = py_file.read_text(encoding="utf-8")
            self.assertNotRegex(src, r"shell\s*=\s*True", f"shell=True found in {py_file.name}")

        skill = (APP_ROOT / "docs" / "SKILL.md").read_text(encoding="utf-8")
        readme = (APP_ROOT / "README.md").read_text(encoding="utf-8")
        lic = (APP_ROOT / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("file_patch", skill)
        self.assertIn("expected_sha256", skill)
        self.assertIn("rocko-code-ide", readme)
        self.assertIn("MIT License", lic)

        # Zero Co-Authored-By trailers across authored files.
        for path in [
            MANIFEST_PATH,
            APP_ROOT / "README.md",
            APP_ROOT / "LICENSE",
            APP_ROOT / "docs" / "SKILL.md",
            *SRC_DIR.glob("*.py"),
        ]:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("Co-Authored-By:", text, f"Attribution trailer found in {path.name}")

    def test_skill_side_effects_and_repaired_ui_static_contracts(self) -> None:
        skill = (APP_ROOT / "docs" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("Actual Tool Side Effects", skill)
        self.assertIn("Strictly read-only", skill)
        self.assertIn("`file_read`", skill)
        self.assertIn("`workspace_list`", skill)
        self.assertIn("`tree_list`", skill)
        self.assertIn("`git_status`", skill)
        self.assertIn("increments `revision`", skill)

        bridge_text = (UI_DIR / "bridge.js").read_text(encoding="utf-8")
        self.assertIn("deadline = now + timeoutMs", bridge_text)
        self.assertIn("pruneExpiredQueued", bridge_text)
        self.assertIn("remainingMs = job.deadline - now", bridge_text)
        self.assertIn("if (remainingMs <= 0)", bridge_text)

        app_text = (UI_DIR / "app.js").read_text(encoding="utf-8")
        self.assertIn("const submittedContent = tab.content;", app_text)
        self.assertIn("tab.savedContent = submittedContent;", app_text)
        self.assertIn("tab.dirty = tab.content !== tab.savedContent;", app_text)
        self.assertIn("if (!tab.loaded)", app_text)
        self.assertIn("if (tab.truncated)", app_text)
        self.assertIn("switchWorkspaceContext", app_text)
        self.assertIn("isCurrentWorkspace", app_text)
        self.assertIn("reloadIfClean: true", app_text)
        self.assertIn("modifiedDuringRead", app_text)
        self.assertIn("liveTabHashes", app_text)
        self.assertIn("getLatestDiffsByPath", app_text)
        self.assertIn("runGitAction('diff_file', item.path, { staged: true })", app_text)
        self.assertIn("runGitAction('diff_file', item.path, { staged: false })", app_text)


class BackendTestBase(unittest.TestCase):
    """Base test fixture with isolated temp allowed root, workspace, and SQLite data dir."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        cls.output_schemas = {t["name"]: t["output_schema"] for t in cls.manifest["tools"]}

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory(prefix="rocko_ide_test_")
        self.base = Path(self._tmpdir.name).resolve()
        self.allowed_root = self.base / "allowed"
        self.outside_root = self.base / "outside"
        self.data_dir = self.base / "app_data"
        self.workspace_dir = self.allowed_root / "sample_project"

        self.allowed_root.mkdir(parents=True)
        self.outside_root.mkdir(parents=True)
        self.data_dir.mkdir(parents=True)
        self.workspace_dir.mkdir(parents=True)

        self._prev_allowed = os.environ.get("ROCKO_IDE_ALLOWED_ROOTS")
        os.environ["ROCKO_IDE_ALLOWED_ROOTS"] = str(self.allowed_root)

    def tearDown(self) -> None:
        if self._prev_allowed is None:
            os.environ.pop("ROCKO_IDE_ALLOWED_ROOTS", None)
        else:
            os.environ["ROCKO_IDE_ALLOWED_ROOTS"] = self._prev_allowed
        self._tmpdir.cleanup()

    def call(self, tool: str, args: dict | None = None, *, validate_schema: bool = True) -> dict:
        res = ide_main.handle_tool(tool, args or {}, data_dir=self.data_dir)
        if validate_schema and tool in self.output_schemas:
            errs = validate_against_schema(res, self.output_schemas[tool], f"{tool}.output")
            self.assertEqual(errs, [], f"Schema validation failed for {tool}: {errs}")
        return res

    def open_default_workspace(self, name: str = "Sample Project") -> dict:
        res = self.call("workspace_open", {"path": str(self.workspace_dir), "name": name, "actor": "tester"})
        self.assertTrue(res["ok"], res)
        return res


class TestPathContainmentAndWorkspace(BackendTestBase):
    """Test strict path containment, C: / traversal / symlink / .git / secret guards."""

    def test_workspace_open_rejects_unsafe_paths(self) -> None:
        bad_paths = [
            "C:\\Windows\\System32",
            "c:/Users/test",
            "/mnt/c/Windows",
            "/mnt/C/Users",
            str(self.allowed_root / ".." / "outside"),
            str(self.outside_root),
            str(self.workspace_dir) + "\x00bad",
            "relative/path",
        ]
        for bad in bad_paths:
            res = self.call("workspace_open", {"path": bad})
            self.assertFalse(res["ok"], f"Expected rejection for {bad!r}")
            self.assertIn(res["error"]["status"], (400, 403))

        # Reject symlink root pointing outside allowed roots.
        escaping_ws = self.allowed_root / "escape_ws"
        escaping_ws.symlink_to(self.outside_root)
        res = self.call("workspace_open", {"path": str(escaping_ws)})
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"]["code"], "path.outside_allowed_roots")

        # Reject sensitive /var/lib/agent-rocko secret/auth internals directly.
        with self.assertRaises(ide_workspace.IdeError) as ctx:
            ide_workspace._check_sensitive_rocko_path(Path("/var/lib/agent-rocko/secrets/key.pem"))
        self.assertEqual(ctx.exception.status, 403)
        with self.assertRaises(ide_workspace.IdeError):
            ide_workspace._check_sensitive_rocko_path(Path("/var/lib/agent-rocko/credentials/tok"))
        with self.assertRaises(ide_workspace.IdeError):
            ide_workspace._check_sensitive_rocko_path(Path("/var/lib/agent-rocko/cli-sign-in.json"))
        with self.assertRaises(ide_workspace.IdeError):
            ide_workspace._check_sensitive_rocko_path(Path("/var/lib/agent-rocko"))

    def test_workspace_list_open_and_tree_list_skips_ignored(self) -> None:
        res0 = self.call("workspace_list")
        self.assertTrue(res0["ok"])
        self.assertEqual(res0["workspaces"], [])
        self.assertIn(str(self.allowed_root), res0["allowed_roots"])

        (self.workspace_dir / "src").mkdir()
        (self.workspace_dir / "src" / "app.py").write_text("print('hi')\n", encoding="utf-8")
        (self.workspace_dir / ".env").write_text("KEY=1\n", encoding="utf-8")
        for skipped in (".git", "node_modules", ".venv", "__pycache__", ".pytest_cache"):
            d = self.workspace_dir / skipped
            d.mkdir()
            (d / "ignored.txt").write_text("skip\n", encoding="utf-8")

        # Escaping symlink inside workspace should be skipped by tree_list.
        secret = self.outside_root / "outside_secret.txt"
        secret.write_text("top-secret", encoding="utf-8")
        (self.workspace_dir / "bad_link.txt").symlink_to(secret)

        self.open_default_workspace()
        res_list = self.call("workspace_list")
        self.assertEqual(len(res_list["workspaces"]), 1)
        self.assertEqual(res_list["active_workspace"]["name"], "Sample Project")

        tree = self.call("tree_list", {"depth": 4, "include_hidden": False})
        self.assertTrue(tree["ok"])
        rels = {e["rel_path"] for e in tree["entries"]}
        self.assertIn("src", rels)
        self.assertIn("src/app.py", rels)
        self.assertNotIn(".env", rels)
        self.assertNotIn("bad_link.txt", rels)
        for skipped in (".git", "node_modules", ".venv", "__pycache__", ".pytest_cache"):
            self.assertNotIn(skipped, rels)

        # With include_hidden=True, .env appears, but .git still never appears.
        tree_hidden = self.call("tree_list", {"depth": 4, "include_hidden": True})
        rels_hidden = {e["rel_path"] for e in tree_hidden["entries"]}
        self.assertIn(".env", rels_hidden)
        self.assertNotIn(".git", rels_hidden)

    def test_file_containment_blocks_git_traversal_and_symlinks(self) -> None:
        self.open_default_workspace()
        (self.workspace_dir / ".git").mkdir()
        (self.workspace_dir / ".git" / "config").write_text("[core]\n", encoding="utf-8")

        secret = self.outside_root / "secret.txt"
        secret.write_text("nope", encoding="utf-8")
        (self.workspace_dir / "link.txt").symlink_to(secret)
        (self.workspace_dir / "linkdir").symlink_to(self.outside_root)

        for bad_rel in ("../outside/secret.txt", "/etc/passwd", "C:\\evil.txt", ".git/config", "link.txt", "linkdir/new.txt"):
            r_read = self.call("file_read", {"rel_path": bad_rel})
            self.assertFalse(r_read["ok"], f"file_read should block {bad_rel}")
            r_write = self.call("file_write", {"rel_path": bad_rel, "content": "x", "create_parents": True})
            self.assertFalse(r_write["ok"], f"file_write should block {bad_rel}")
            r_del = self.call("file_manage", {"action": "delete", "rel_path": bad_rel})
            self.assertFalse(r_del["ok"], f"file_manage delete should block {bad_rel}")


class TestFileOperationsAndConcurrency(BackendTestBase):
    """Test file_read, file_write, file_patch, file_manage, and SHA-256 409 conflicts."""

    def test_read_write_and_sha256_conflict(self) -> None:
        self.open_default_workspace()

        # Missing parent rejected when create_parents=False.
        fail_parent = self.call("file_write", {"rel_path": "pkg/mod.py", "content": "x = 1\n", "create_parents": False})
        self.assertFalse(fail_parent["ok"])
        self.assertEqual(fail_parent["error"]["code"], "file.parent_missing")

        # Create with create_parents=True.
        w1 = self.call(
            "file_write",
            {"rel_path": "pkg/mod.py", "content": "x = 1\ny = 2\nz = 3\n", "create_parents": True, "actor": "worker-1"},
        )
        self.assertTrue(w1["ok"])
        self.assertTrue(w1["created"])
        expected_sha = hashlib.sha256(b"x = 1\ny = 2\nz = 3\n").hexdigest()
        self.assertEqual(w1["content_sha256"], expected_sha)

        # Read full file + line slice.
        r_full = self.call("file_read", {"rel_path": "pkg/mod.py", "actor": "reviewer"})
        self.assertTrue(r_full["ok"])
        self.assertEqual(r_full["content_sha256"], expected_sha)
        self.assertEqual(r_full["language"], "python")
        self.assertEqual(r_full["line_count"], 3)

        r_slice = self.call("file_read", {"rel_path": "pkg/mod.py", "start_line": 2, "end_line": 3})
        self.assertTrue(r_slice["ok"])
        self.assertEqual(r_slice["content"], "y = 2\nz = 3\n")
        self.assertEqual(r_slice["content_sha256"], expected_sha)

        # Write with matching expected_sha256 succeeds.
        w2 = self.call(
            "file_write",
            {"rel_path": "pkg/mod.py", "content": "x = 10\ny = 2\nz = 3\n", "expected_sha256": expected_sha},
        )
        self.assertTrue(w2["ok"])
        self.assertFalse(w2["created"])
        self.assertNotEqual(w2["content_sha256"], expected_sha)

        # Write with stale expected_sha256 returns 409 file.conflict + current_sha256 + diff_preview.
        conflict = self.call(
            "file_write",
            {"rel_path": "pkg/mod.py", "content": "x = 999\n", "expected_sha256": expected_sha},
        )
        self.assertFalse(conflict["ok"])
        self.assertEqual(conflict["error"]["code"], "file.conflict")
        self.assertEqual(conflict["error"]["status"], 409)
        self.assertEqual(conflict["error"]["current_sha256"], w2["content_sha256"])
        self.assertIn("x = 999", conflict["error"]["diff_preview"])

        # Reject binary files cleanly.
        (self.workspace_dir / "bin.dat").write_bytes(b"\x89PNG\x00\x01\x02")
        r_bin = self.call("file_read", {"rel_path": "bin.dat"})
        self.assertFalse(r_bin["ok"])
        self.assertEqual(r_bin["error"]["code"], "file.binary")

    def test_file_patch_target_occurrence_replace_all_lines_and_conflict(self) -> None:
        self.open_default_workspace()
        w = self.call(
            "file_write",
            {"rel_path": "notes.py", "content": "a = 'foo'\nb = 'foo'\nc = 'bar'\n", "actor": "worker"},
        )
        sha = w["content_sha256"]

        # Ambiguous target fails closed without occurrence/replace_all.
        ambig = self.call(
            "file_patch",
            {"rel_path": "notes.py", "expected_sha256": sha, "target": "foo", "replacement": "baz"},
        )
        self.assertFalse(ambig["ok"])
        self.assertEqual(ambig["error"]["code"], "patch.ambiguous_target")

        # Patch 2nd occurrence specifically.
        p1 = self.call(
            "file_patch",
            {"rel_path": "notes.py", "expected_sha256": sha, "target": "foo", "replacement": "second", "occurrence": 2},
        )
        self.assertTrue(p1["ok"])
        self.assertEqual(p1["replacements"], 1)
        self.assertEqual((self.workspace_dir / "notes.py").read_text(encoding="utf-8"), "a = 'foo'\nb = 'second'\nc = 'bar'\n")

        # Stale SHA-256 fails closed with 409 file.conflict.
        stale = self.call(
            "file_patch",
            {"rel_path": "notes.py", "expected_sha256": sha, "target": "bar", "replacement": "qux"},
        )
        self.assertFalse(stale["ok"])
        self.assertEqual(stale["error"]["code"], "file.conflict")
        self.assertEqual(stale["error"]["status"], 409)
        self.assertEqual(stale["error"]["current_sha256"], p1["content_sha256"])

        # Line-range patch (1-indexed lines 2..3).
        p2 = self.call(
            "file_patch",
            {
                "rel_path": "notes.py",
                "expected_sha256": p1["content_sha256"],
                "start_line": 2,
                "end_line": 3,
                "replacement": "b = 'updated'\nc = 'updated'",
            },
        )
        self.assertTrue(p2["ok"])
        self.assertEqual((self.workspace_dir / "notes.py").read_text(encoding="utf-8"), "a = 'foo'\nb = 'updated'\nc = 'updated'\n")

        # replace_all replaces both 'updated' occurrences.
        p3 = self.call(
            "file_patch",
            {
                "rel_path": "notes.py",
                "expected_sha256": p2["content_sha256"],
                "target": "updated",
                "replacement": "final",
                "replace_all": True,
            },
        )
        self.assertTrue(p3["ok"])
        self.assertEqual(p3["replacements"], 2)
        self.assertEqual((self.workspace_dir / "notes.py").read_text(encoding="utf-8"), "a = 'foo'\nb = 'final'\nc = 'final'\n")

    def test_file_manage_lifecycle(self) -> None:
        self.open_default_workspace()

        cdir = self.call("file_manage", {"action": "create_dir", "rel_path": "sub/nested"})
        self.assertTrue(cdir["ok"])
        self.assertTrue((self.workspace_dir / "sub" / "nested").is_dir())

        cfile = self.call("file_manage", {"action": "create_file", "rel_path": "sub/nested/a.py"})
        self.assertTrue(cfile["ok"])
        self.assertTrue((self.workspace_dir / "sub" / "nested" / "a.py").is_file())

        # Open tab before renaming to verify session tab path updates.
        self.call("file_read", {"rel_path": "sub/nested/a.py"})
        ren = self.call("file_manage", {"action": "rename", "rel_path": "sub/nested/a.py", "new_path": "sub/nested/b.py"})
        self.assertTrue(ren["ok"])
        self.assertEqual(ren["new_path"], "sub/nested/b.py")
        self.assertFalse((self.workspace_dir / "sub" / "nested" / "a.py").exists())
        self.assertTrue((self.workspace_dir / "sub" / "nested" / "b.py").is_file())

        sess = self.call("ide_session_state", {"action": "get"})
        self.assertEqual(sess["active_tab"], "sub/nested/b.py")

        delf = self.call("file_manage", {"action": "delete", "rel_path": "sub"})
        self.assertTrue(delf["ok"])
        self.assertFalse((self.workspace_dir / "sub").exists())


class TestSearchGitDiagnosticsRunnerSession(BackendTestBase):
    """Test code_search, git_status/git_action, diagnostics_check, command_run, session & Stage 2."""

    def test_code_search_python_fallback_and_filters(self) -> None:
        self.open_default_workspace()
        (self.workspace_dir / "alpha.py").write_text("def compute_value():\n    return 42\n", encoding="utf-8")
        (self.workspace_dir / "beta.txt").write_text("COMPUTE_VALUE = 100\n", encoding="utf-8")
        (self.workspace_dir / "node_modules").mkdir()
        (self.workspace_dir / "node_modules" / "skip.js").write_text("compute_value()\n", encoding="utf-8")

        # Force pure-Python fallback to guarantee offline coverage even if rg is present.
        with mock.patch("runner.shutil.which", return_value=None):
            res_ci = self.call("code_search", {"query": "compute_value", "case_sensitive": False})
            self.assertTrue(res_ci["ok"])
            self.assertEqual(res_ci["engine"], "python")
            files_found = {r["file"] for r in res_ci["results"]}
            self.assertEqual(files_found, {"alpha.py", "beta.txt"})

            res_cs = self.call("code_search", {"query": "compute_value", "case_sensitive": True, "glob": "*.py"})
            self.assertEqual(len(res_cs["results"]), 1)
            self.assertEqual(res_cs["results"][0]["file"], "alpha.py")
            self.assertEqual(res_cs["results"][0]["line"], 1)

            res_re = self.call("code_search", {"query": r"return\s+\d+", "regex": True})
            self.assertEqual(len(res_re["results"]), 1)
            self.assertEqual(res_re["results"][0]["line"], 2)

            bad_re = self.call("code_search", {"query": "[unclosed", "regex": True})
            self.assertFalse(bad_re["ok"])
            self.assertEqual(bad_re["error"]["code"], "search.invalid_regex")

    def test_git_status_and_local_git_actions(self) -> None:
        self.open_default_workspace()

        # Non-git directory returns cleanly.
        non_git = self.call("git_status", {"log_limit": 5})
        self.assertTrue(non_git["ok"])
        self.assertFalse(non_git["is_git_repo"])

        # Initialize temporary git repository.
        git_env = dict(os.environ)
        git_env["GIT_AUTHOR_NAME"] = "Test User"
        git_env["GIT_AUTHOR_EMAIL"] = "test@example.com"
        git_env["GIT_COMMITTER_NAME"] = "Test User"
        git_env["GIT_COMMITTER_EMAIL"] = "test@example.com"
        subprocess.run(["git", "init"], cwd=self.workspace_dir, env=git_env, check=True, capture_output=True)
        (self.workspace_dir / "hello.py").write_text("print('v1')\n", encoding="utf-8")
        subprocess.run(["git", "add", "hello.py"], cwd=self.workspace_dir, env=git_env, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "initial commit"], cwd=self.workspace_dir, env=git_env, check=True, capture_output=True)

        # Modify tracked file and create untracked file.
        (self.workspace_dir / "hello.py").write_text("print('v2')\n", encoding="utf-8")
        (self.workspace_dir / "new.txt").write_text("hello\n", encoding="utf-8")

        gs = self.call("git_status", {"log_limit": 5, "rel_path": "hello.py"})
        self.assertTrue(gs["ok"])
        self.assertTrue(gs["is_git_repo"])
        self.assertEqual(len(gs["commits"]), 1)
        self.assertEqual(gs["commits"][0]["subject"], "initial commit")
        self.assertEqual([u["path"] for u in gs["unstaged"]], ["hello.py"])
        self.assertEqual([u["path"] for u in gs["untracked"]], ["new.txt"])
        self.assertIn("print('v2')", gs["diff"])

        # Stage hello.py and verify diff_file works even on staged changes.
        st = self.call("git_action", {"action": "stage", "paths": ["hello.py"], "actor": "worker"})
        self.assertTrue(st["ok"])
        gs2 = self.call("git_status", {"log_limit": 5})
        self.assertEqual([s["path"] for s in gs2["staged"]], ["hello.py"])

        df = self.call("git_action", {"action": "diff_file", "paths": ["hello.py"]})
        self.assertTrue(df["ok"])
        self.assertIn("print('v2')", df["diff"])

        # Unstage, then discard working-tree changes.
        un = self.call("git_action", {"action": "unstage", "paths": ["hello.py"]})
        self.assertTrue(un["ok"])
        disc = self.call("git_action", {"action": "discard_file", "paths": ["hello.py"]})
        self.assertTrue(disc["ok"])
        self.assertEqual((self.workspace_dir / "hello.py").read_text(encoding="utf-8"), "print('v1')\n")

    def test_diagnostics_check_valid_and_broken_python_and_json(self) -> None:
        self.open_default_workspace()
        (self.workspace_dir / "good.py").write_text("def ok(x: int) -> int:\n    return x + 1\n", encoding="utf-8")
        (self.workspace_dir / "good.json").write_text('{"ok": true}\n', encoding="utf-8")
        (self.workspace_dir / "broken.py").write_text("def bad(:\n    pass\n", encoding="utf-8")
        (self.workspace_dir / "broken.json").write_text('{"a": [1, 2,}\n', encoding="utf-8")

        d_good_py = self.call("diagnostics_check", {"rel_path": "good.py"})
        self.assertTrue(d_good_py["ok"])
        self.assertEqual(d_good_py["error_count"], 0)

        d_good_json = self.call("diagnostics_check", {"rel_path": "good.json"})
        self.assertEqual(d_good_json["error_count"], 0)

        d_bad_py = self.call("diagnostics_check", {"rel_path": "broken.py"})
        self.assertTrue(d_bad_py["ok"])
        self.assertGreaterEqual(d_bad_py["error_count"], 1)
        self.assertEqual(d_bad_py["diagnostics"][0]["code"], "PY-SYNTAX")
        self.assertEqual(d_bad_py["diagnostics"][0]["line"], 1)

        d_bad_json = self.call("diagnostics_check", {"rel_path": "broken.json"})
        self.assertGreaterEqual(d_bad_json["error_count"], 1)
        self.assertEqual(d_bad_json["diagnostics"][0]["code"], "JSON-SYNTAX")

    def test_command_run_allowlist_injection_and_tmpdir_pinning(self) -> None:
        self.open_default_workspace()

        # Verify TMPDIR / TEMP / TMP are pinned to data_dir/tmp (never C:) using a workspace script.
        (self.workspace_dir / "check_tmp.py").write_text(
            "import os; print(os.environ['TMPDIR'], os.environ['TEMP'], os.environ['TMP'])\n",
            encoding="utf-8",
        )
        res = self.call(
            "command_run",
            {
                "preset": "custom_safe",
                "args": ["python", "check_tmp.py"],
                "timeout_seconds": 15,
            },
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["exit_code"], 0)
        expected_tmp = str((self.data_dir / "tmp").resolve())
        self.assertEqual(res["tmp_dir"], expected_tmp)
        self.assertIn(expected_tmp, res["stdout"])
        self.assertFalse(ide_workspace.is_c_drive_path(res["tmp_dir"]))

        # Disallowed executables and shell-injection attempts must be rejected.
        for bad_args in (
            ["sh", "-c", "echo pwned"],
            ["bash", "-c", "id"],
            ["rm", "-rf", "/"],
            ["curl", "http://example.com"],
            ["/bin/sh", "-c", "echo hi"],
            ["python;echo", "--version"],
            ["python", "-c", "print('pwned')"],
            ["python3", "-c", "print('pwned')"],
            ["node", "-e", "console.log('pwned')"],
            ["node", "--eval", "console.log('pwned')"],
            ["node", "-p", "1+1"],
            ["git", "push", "origin", "main"],
            ["git", "remote", "-v"],
            ["git", "--exec-path=" + str(self.workspace_dir), "status"],
            ["git", "diff", "--no-index", "/dev/null", "/etc/passwd"],
            ["git", "--git-dir=/tmp", "status"],
            ["git", "--work-tree=/tmp", "status"],
            ["git", "--config-env=core.sshCommand=ENV", "status"],
            ["git", "-c", "core.sshCommand=id", "status"],
            ["git", "-C", "/tmp", "status"],
            ["git", "log", "--output=/tmp/out.txt"],
            ["git", "diff", "--ext-diff"],
            ["git", "show", "--textconv"],
            ["git", "ls-remote", "https://example.com"],
            ["npm", "install", "left-pad"],
            ["npm", "x", "evil"],
            ["npm", "add", "evil"],
            ["npm", "create", "evil"],
            ["npm", "run", "build"],
            ["npm", "exec", "evil"],
            ["ruff", "check", "--fix", "."],
        ):
            r_bad = self.call("command_run", {"preset": "custom_safe", "args": bad_args})
            self.assertFalse(r_bad["ok"], f"Expected rejection for {bad_args}")
            self.assertEqual(r_bad["error"]["code"], "command.disallowed", f"Wrong code for {bad_args}: {r_bad}")
            self.assertEqual(r_bad["error"]["status"], 403)

        # Also block inline flags on node_test, --output on git_log, and --fix / outside paths on ruff.
        for preset, bad_preset_args in (
            ("node_test", ["-e", "console.log('pwn')"]),
            ("git_log", ["--output=" + str(self.outside_root / "leak.txt")]),
            ("ruff", ["--fix", "."]),
            ("ruff", [str(self.outside_root)]),
            ("python_check", [str(self.outside_root / "x.py")]),
        ):
            r_bad = self.call("command_run", {"preset": preset, "args": bad_preset_args})
            self.assertFalse(r_bad["ok"], f"Expected rejection for preset={preset} args={bad_preset_args}")
            self.assertEqual(r_bad["error"]["code"], "command.disallowed")
            self.assertEqual(r_bad["error"]["status"], 403)

        # Unittest preset runs cleanly inside active workspace.
        (self.workspace_dir / "test_demo.py").write_text(
            "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertEqual(2 + 2, 4)\n",
            encoding="utf-8",
        )
        u_res = self.call("command_run", {"preset": "unittest", "args": ["discover", "-s", ".", "-v"]})
        self.assertTrue(u_res["ok"])
        self.assertEqual(u_res["exit_code"], 0)

    def test_ide_session_state_revision_conflicts_and_zero_resource_warnings(self) -> None:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", ResourceWarning)

            self.open_default_workspace()
            self.call("file_write", {"rel_path": "a.py", "content": "x = 1\n", "actor": "orchestrator"})
            state1 = self.call("ide_session_state", {"action": "get"})
            self.assertTrue(state1["ok"])
            rev = state1["revision"]
            self.assertEqual(state1["active_tab"], "a.py")
            self.assertGreaterEqual(len(state1["recent_diffs"]), 1)
            self.assertGreaterEqual(len(state1["activity"]), 1)

            # Mutate with correct expected_revision.
            state2 = self.call(
                "ide_session_state",
                {"action": "set_cursor", "rel_path": "a.py", "line": 1, "col": 5, "expected_revision": rev},
            )
            self.assertTrue(state2["ok"])
            self.assertEqual(state2["revision"], rev + 1)
            self.assertEqual(state2["cursor"], {"rel_path": "a.py", "line": 1, "col": 5})

            # Mutate with stale expected_revision -> 409 revision.conflict.
            stale = self.call(
                "ide_session_state",
                {"action": "focus_tab", "rel_path": "a.py", "expected_revision": rev},
            )
            self.assertFalse(stale["ok"])
            self.assertEqual(stale["error"]["code"], "revision.conflict")
            self.assertEqual(stale["error"]["status"], 409)
            self.assertEqual(stale["error"]["current_revision"], rev + 1)

            # Clear activity & close tab cleanly.
            cleared = self.call(
                "ide_session_state",
                {"action": "clear_activity", "expected_revision": rev + 1},
            )
            self.assertTrue(cleared["ok"])
            self.assertEqual(cleared["activity"], [])
            self.assertEqual(cleared["recent_diffs"], [])

            closed = self.call(
                "ide_session_state",
                {"action": "close_tab", "rel_path": "a.py", "expected_revision": cleared["revision"]},
            )
            self.assertTrue(closed["ok"])
            self.assertEqual(closed["open_tabs"], [])

            gc.collect()
            resource_warnings = [w for w in caught if issubclass(w.category, ResourceWarning)]
            self.assertEqual(resource_warnings, [], f"Unclosed resources detected: {resource_warnings}")

    def test_vscode_server_status_read_only_probe(self) -> None:
        # Absent by default, never auto-downloads.
        s1 = self.call("vscode_server_status")
        self.assertTrue(s1["ok"])
        self.assertEqual(s1["stage"], "stage_2_optional")
        self.assertFalse(s1["installed"])
        self.assertFalse(s1["running"])
        self.assertFalse(s1["auto_download"])
        self.assertEqual(s1["license"], "MIT")
        self.assertEqual(s1["extension_registry"], "Open VSX Registry")
        self.assertTrue(len(s1["setup_steps"]) >= 2)

        # Detects installed binary when present under ROCKO_OPENVSCODE_DIR.
        mock_ovscode = self.base / "openvscode_mock"
        bin_file = mock_ovscode / "bin" / "openvscode-server"
        bin_file.parent.mkdir(parents=True)
        bin_file.write_text("#!/bin/sh\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"ROCKO_OPENVSCODE_DIR": str(mock_ovscode)}):
            s2 = self.call("vscode_server_status")
            self.assertTrue(s2["ok"])
            self.assertTrue(s2["installed"])
            self.assertEqual(s2["binary_path"], str(bin_file))

    def test_stdio_entrypoint_roundtrip(self) -> None:
        env = dict(os.environ)
        env["ROCKO_APP_DATA_DIR"] = str(self.data_dir)
        env["ROCKO_IDE_ALLOWED_ROOTS"] = str(self.allowed_root)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        payload = json.dumps({"tool": "workspace_list", "arguments": {}})
        proc = subprocess.run(
            [sys.executable, str(SRC_DIR / "main.py")],
            input=payload,
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        out = json.loads(proc.stdout.strip())
        self.assertTrue(out["ok"])
        self.assertEqual(out["workspaces"], [])

        # Unknown argument rejected by closed runtime validation.
        bad_payload = json.dumps({"tool": "workspace_list", "arguments": {"unexpected": 1}})
        proc2 = subprocess.run(
            [sys.executable, str(SRC_DIR / "main.py")],
            input=bad_payload,
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        out2 = json.loads(proc2.stdout.strip())
        self.assertFalse(out2["ok"])
        self.assertEqual(out2["error"]["code"], "input.unknown_fields")


class TestSessionRenameDeleteAndWorkspaceScoping(BackendTestBase):
    """Regressions for folder rename remapping, literal prefix deletion, and workspace-scoped active_tab."""

    def test_folder_rename_remaps_descendant_tabs_active_tab_cursor_and_recent_files(self) -> None:
        self.open_default_workspace()
        (self.workspace_dir / "pkg" / "sub").mkdir(parents=True)
        (self.workspace_dir / "pkg_extra").mkdir(parents=True)
        (self.workspace_dir / "pkg" / "sub" / "a.py").write_text("a = 1\n", encoding="utf-8")
        (self.workspace_dir / "pkg" / "sub" / "b.py").write_text("b = 1\nb = 2\nb = 3\n", encoding="utf-8")
        (self.workspace_dir / "pkg_extra" / "c.py").write_text("c = 1\n", encoding="utf-8")

        ra = self.call("file_read", {"rel_path": "pkg/sub/a.py", "actor": "worker"})
        rb = self.call("file_read", {"rel_path": "pkg/sub/b.py", "actor": "worker"})
        rc = self.call("file_read", {"rel_path": "pkg_extra/c.py", "actor": "worker"})
        self.assertTrue(ra["ok"] and rb["ok"] and rc["ok"])

        cur_state = self.call("ide_session_state", {"action": "get"})
        cur_set = self.call(
            "ide_session_state",
            {
                "action": "set_cursor",
                "rel_path": "pkg/sub/b.py",
                "line": 3,
                "col": 5,
                "expected_revision": cur_state["revision"],
            },
        )
        self.assertTrue(cur_set["ok"])

        ren = self.call("file_manage", {"action": "rename", "rel_path": "pkg", "new_path": "pkg_v2", "actor": "worker"})
        self.assertTrue(ren["ok"])
        self.assertFalse((self.workspace_dir / "pkg").exists())
        self.assertTrue((self.workspace_dir / "pkg_v2" / "sub" / "b.py").is_file())

        sess = self.call("ide_session_state", {"action": "get"})
        tabs_by_path = {t["rel_path"]: t for t in sess["open_tabs"]}
        self.assertEqual(set(tabs_by_path.keys()), {"pkg_v2/sub/a.py", "pkg_v2/sub/b.py", "pkg_extra/c.py"})
        self.assertEqual(tabs_by_path["pkg_v2/sub/a.py"]["content_sha256"], ra["content_sha256"])
        self.assertEqual(tabs_by_path["pkg_v2/sub/b.py"]["content_sha256"], rb["content_sha256"])
        self.assertEqual(tabs_by_path["pkg_v2/sub/b.py"]["cursor_line"], 3)
        self.assertEqual(tabs_by_path["pkg_v2/sub/b.py"]["cursor_col"], 5)
        self.assertEqual(sess["active_tab"], "pkg_v2/sub/b.py")
        self.assertEqual(sess["cursor"], {"rel_path": "pkg_v2/sub/b.py", "line": 3, "col": 5})

        wl = self.call("workspace_list")
        self.assertIn("pkg_v2/sub/a.py", wl["recent_files"])
        self.assertIn("pkg_v2/sub/b.py", wl["recent_files"])
        self.assertIn("pkg_extra/c.py", wl["recent_files"])
        self.assertNotIn("pkg/sub/a.py", wl["recent_files"])
        self.assertNotIn("pkg/sub/b.py", wl["recent_files"])

    def test_delete_and_rename_use_literal_prefixes_not_sql_like_wildcards(self) -> None:
        self.open_default_workspace()
        dirs = ("src_old", "srcXold", "SRC_OLD", "dir%1", "dirXYZ1")
        for d in dirs:
            (self.workspace_dir / d).mkdir()
            (self.workspace_dir / d / "item.py").write_text(f"d = {d!r}\n", encoding="utf-8")
            r = self.call("file_read", {"rel_path": f"{d}/item.py"})
            self.assertTrue(r["ok"])

        # Deleting src_old must not remove srcXold (SQL '_' wildcard) or SRC_OLD (case-insensitive LIKE).
        del1 = self.call("file_manage", {"action": "delete", "rel_path": "src_old"})
        self.assertTrue(del1["ok"])
        sess1 = self.call("ide_session_state", {"action": "get"})
        tab_paths1 = {t["rel_path"] for t in sess1["open_tabs"]}
        self.assertNotIn("src_old/item.py", tab_paths1)
        self.assertIn("srcXold/item.py", tab_paths1)
        self.assertIn("SRC_OLD/item.py", tab_paths1)
        self.assertIn("dir%1/item.py", tab_paths1)
        self.assertIn("dirXYZ1/item.py", tab_paths1)

        wl1 = self.call("workspace_list")
        self.assertNotIn("src_old/item.py", wl1["recent_files"])
        self.assertIn("srcXold/item.py", wl1["recent_files"])
        self.assertIn("SRC_OLD/item.py", wl1["recent_files"])

        # Deleting dir%1 must not remove dirXYZ1 (SQL '%' wildcard).
        del2 = self.call("file_manage", {"action": "delete", "rel_path": "dir%1"})
        self.assertTrue(del2["ok"])
        sess2 = self.call("ide_session_state", {"action": "get"})
        tab_paths2 = {t["rel_path"] for t in sess2["open_tabs"]}
        self.assertNotIn("dir%1/item.py", tab_paths2)
        self.assertIn("dirXYZ1/item.py", tab_paths2)

        # Renaming srcXold must not remap SRC_OLD.
        ren = self.call("file_manage", {"action": "rename", "rel_path": "srcXold", "new_path": "src_renamed"})
        self.assertTrue(ren["ok"])
        sess3 = self.call("ide_session_state", {"action": "get"})
        tab_paths3 = {t["rel_path"] for t in sess3["open_tabs"]}
        self.assertIn("src_renamed/item.py", tab_paths3)
        self.assertIn("SRC_OLD/item.py", tab_paths3)
        self.assertNotIn("srcXold/item.py", tab_paths3)

    def test_workspace_scoped_active_tab_survives_delayed_updates_and_legacy_migration(self) -> None:
        ws_b_dir = self.allowed_root / "project_b"
        ws_b_dir.mkdir(parents=True)
        (self.workspace_dir / "a.py").write_text("a = 1\n", encoding="utf-8")
        (self.workspace_dir / "late_a.py").write_text("late = 1\n", encoding="utf-8")
        (ws_b_dir / "b.py").write_text("b = 1\n", encoding="utf-8")

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", ResourceWarning)

            ws_a = self.call("workspace_open", {"path": str(self.workspace_dir), "name": "WS A"})["workspace"]
            self.call("file_read", {"rel_path": "a.py"})

            ws_b = self.call("workspace_open", {"path": str(ws_b_dir), "name": "WS B"})["workspace"]
            self.call("file_read", {"rel_path": "b.py"})
            self.assertEqual(self.call("ide_session_state", {"action": "get"})["active_tab"], "b.py")

            # Simulate delayed operations from workspace A completing after workspace B is active.
            store = ide_store.IdeStore(self.data_dir)
            store.record_file_read(
                workspace_id=ws_a["workspace_id"],
                rel_path="late_a.py",
                content_sha256="deadbeef",
                actor="late-worker",
            )
            store.record_file_mutation(
                workspace_id=ws_a["workspace_id"],
                rel_path="late_a.py",
                content_sha256="cafebabe",
                actor="late-worker",
                action="file_write",
                summary="late write",
                diff="",
            )

            # Workspace B's active_tab and global meta['active_tab'] must remain b.py.
            sess_b = self.call("ide_session_state", {"action": "get"})
            self.assertEqual(sess_b["active_workspace"]["workspace_id"], ws_b["workspace_id"])
            self.assertEqual(sess_b["active_tab"], "b.py")

            conn = sqlite3.connect(str(self.data_dir / "ide.sqlite3"))
            try:
                row = conn.execute("SELECT value FROM meta WHERE key = 'active_tab'").fetchone()
                self.assertEqual(row[0], "b.py")
            finally:
                conn.close()

            # Switching back to workspace A restores workspace A's scoped active_tab.
            self.call("workspace_open", {"path": str(self.workspace_dir), "name": "WS A"})
            sess_a = self.call("ide_session_state", {"action": "get"})
            self.assertEqual(sess_a["active_tab"], "late_a.py")

            # Legacy DB migration: remove scoped key while keeping legacy meta['active_tab'] and re-init store.
            conn2 = sqlite3.connect(str(self.data_dir / "ide.sqlite3"))
            try:
                conn2.execute("DELETE FROM meta WHERE key = ?", (f"active_tab:{ws_a['workspace_id']}",))
                conn2.execute("UPDATE meta SET value = 'a.py' WHERE key = 'active_tab'")
                conn2.commit()
            finally:
                conn2.close()

            migrated_store = ide_store.IdeStore(self.data_dir)
            migrated_state = migrated_store.get_session_state()
            self.assertEqual(migrated_state["active_tab"], "a.py")

            gc.collect()
            resource_warnings = [w for w in caught if issubclass(w.category, ResourceWarning)]
            self.assertEqual(resource_warnings, [], f"Unclosed resources detected: {resource_warnings}")


class TestConcurrencyFileGuardsAndModes(BackendTestBase):
    """Regressions for serialized mutations, stale patch previews, .git symlinks, FIFOs, streaming reads, and modes."""

    def test_concurrent_file_write_and_file_patch_serialize_and_return_409(self) -> None:
        self.open_default_workspace()
        w0 = self.call("file_write", {"rel_path": "shared.py", "content": "val = 'init'\n"})
        base_sha = w0["content_sha256"]

        # Deterministic overlap: hold the first writer inside atomic_write_utf8 while second thread starts.
        first_entered = threading.Event()
        release_first = threading.Event()
        real_atomic = ide_tools.atomic_write_utf8
        call_count = 0
        count_lock = threading.Lock()

        def gated_atomic(target: Path, content: str) -> tuple[bytes, str]:
            nonlocal call_count
            with count_lock:
                call_count += 1
                idx = call_count
            if idx == 1:
                first_entered.set()
                release_first.wait(timeout=5.0)
            return real_atomic(target, content)

        results: dict[str, dict] = {}
        with mock.patch.object(ide_tools, "atomic_write_utf8", side_effect=gated_atomic):
            t1 = threading.Thread(
                target=lambda: results.__setitem__(
                    "w1",
                    self.call(
                        "file_write",
                        {"rel_path": "shared.py", "content": "val = 'one'\n", "expected_sha256": base_sha},
                    ),
                )
            )
            t2 = threading.Thread(
                target=lambda: results.__setitem__(
                    "w2",
                    self.call(
                        "file_write",
                        {"rel_path": "shared.py", "content": "val = 'two'\n", "expected_sha256": base_sha},
                    ),
                )
            )
            t1.start()
            self.assertTrue(first_entered.wait(timeout=5.0))
            t2.start()
            # Give t2 time to block on file_mutation_lock before releasing t1.
            time.sleep(0.08)
            release_first.set()
            t1.join(timeout=10.0)
            t2.join(timeout=10.0)

        self.assertEqual(set(results.keys()), {"w1", "w2"})
        self.assertTrue(results["w1"]["ok"], results["w1"])
        self.assertFalse(results["w2"]["ok"], results["w2"])
        self.assertEqual(results["w2"]["error"]["code"], "file.conflict")
        self.assertEqual(results["w2"]["error"]["status"], 409)
        self.assertEqual(results["w2"]["error"]["current_sha256"], results["w1"]["content_sha256"])

        # Now serialize file_patch vs file_write sharing the updated hash.
        sha2 = results["w1"]["content_sha256"]
        first_entered.clear()
        release_first.clear()
        call_count = 0
        patch_results: dict[str, dict] = {}

        with mock.patch.object(ide_tools, "atomic_write_utf8", side_effect=gated_atomic):
            tp = threading.Thread(
                target=lambda: patch_results.__setitem__(
                    "patch",
                    self.call(
                        "file_patch",
                        {
                            "rel_path": "shared.py",
                            "expected_sha256": sha2,
                            "target": "one",
                            "replacement": "patched",
                        },
                    ),
                )
            )
            tw = threading.Thread(
                target=lambda: patch_results.__setitem__(
                    "write",
                    self.call(
                        "file_write",
                        {"rel_path": "shared.py", "content": "val = 'clobber'\n", "expected_sha256": sha2},
                    ),
                )
            )
            tp.start()
            self.assertTrue(first_entered.wait(timeout=5.0))
            tw.start()
            time.sleep(0.08)
            release_first.set()
            tp.join(timeout=10.0)
            tw.join(timeout=10.0)

        self.assertTrue(patch_results["patch"]["ok"], patch_results["patch"])
        self.assertFalse(patch_results["write"]["ok"], patch_results["write"])
        self.assertEqual(patch_results["write"]["error"]["status"], 409)
        self.assertEqual((self.workspace_dir / "shared.py").read_text(encoding="utf-8"), "val = 'patched'\n")

        # Cross-process serialization: hold file_mutation_lock in parent, launch a subprocess
        # invoking src/main.py with the old hash, mutate under lock, then release -> subprocess gets 409.
        sha3 = patch_results["patch"]["content_sha256"]
        target_file = (self.workspace_dir / "shared.py").resolve()
        env = dict(os.environ)
        env["ROCKO_APP_DATA_DIR"] = str(self.data_dir)
        env["ROCKO_IDE_ALLOWED_ROOTS"] = str(self.allowed_root)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        sub_payload = json.dumps(
            {
                "tool": "file_patch",
                "arguments": {
                    "rel_path": "shared.py",
                    "expected_sha256": sha3,
                    "target": "patched",
                    "replacement": "from_subprocess",
                },
            }
        )
        proc = None
        try:
            with ide_workspace.file_mutation_lock(self.data_dir, target_file):
                proc = subprocess.Popen(
                    [sys.executable, str(SRC_DIR / "main.py")],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=env,
                    text=True,
                )
                assert proc.stdin is not None
                proc.stdin.write(sub_payload)
                proc.stdin.close()
                time.sleep(0.15)
                # Mutate file on disk while holding the cross-process lock.
                ide_workspace.atomic_write_utf8(target_file, "val = 'parent_won'\n")
            stdout, stderr = proc.communicate(timeout=15)
            self.assertEqual(proc.returncode, 0, stderr)
            sub_res = json.loads(stdout.strip())
            self.assertFalse(sub_res["ok"], sub_res)
            self.assertEqual(sub_res["error"]["code"], "file.conflict")
            self.assertEqual(sub_res["error"]["status"], 409)
            self.assertEqual(target_file.read_text(encoding="utf-8"), "val = 'parent_won'\n")
        finally:
            if proc is not None:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)
                for pipe in (proc.stdin, proc.stdout, proc.stderr):
                    if pipe is not None and not pipe.closed:
                        pipe.close()

    def test_stale_file_patch_returns_non_empty_bounded_diff_preview(self) -> None:
        self.open_default_workspace()
        w1 = self.call("file_write", {"rel_path": "doc.py", "content": "line1\nline2\nline3\n"})
        stale_sha = w1["content_sha256"]
        w2 = self.call("file_write", {"rel_path": "doc.py", "content": "line1\nchanged_line2\nline3\n"})

        # Case 1: Target still matches on disk -> includes recent diff + dry-run proposed diff.
        c1 = self.call(
            "file_patch",
            {"rel_path": "doc.py", "expected_sha256": stale_sha, "target": "line3", "replacement": "line3_new"},
        )
        self.assertFalse(c1["ok"])
        self.assertEqual(c1["error"]["status"], 409)
        self.assertEqual(c1["error"]["current_sha256"], w2["content_sha256"])
        self.assertTrue(c1["error"]["diff_preview"].strip())
        self.assertIn("line3_new", c1["error"]["diff_preview"])

        # Case 2: Target was overwritten on disk -> fallback preview still non-empty.
        c2 = self.call(
            "file_patch",
            {"rel_path": "doc.py", "expected_sha256": stale_sha, "target": "line2", "replacement": "my_line2"},
        )
        self.assertFalse(c2["ok"])
        self.assertEqual(c2["error"]["status"], 409)
        self.assertTrue(c2["error"]["diff_preview"].strip())
        self.assertIn("my_line2", c2["error"]["diff_preview"])

        # Case 3: File shortened so line range is out of bounds -> fallback preview still non-empty & bounded.
        w3 = self.call("file_write", {"rel_path": "doc.py", "content": "short\n"})
        c3 = self.call(
            "file_patch",
            {
                "rel_path": "doc.py",
                "expected_sha256": stale_sha,
                "start_line": 2,
                "end_line": 3,
                "replacement": "x" * (ide_workspace.MAX_DIFF_CHARS + 5000),
            },
        )
        self.assertFalse(c3["ok"])
        self.assertEqual(c3["error"]["status"], 409)
        self.assertEqual(c3["error"]["current_sha256"], w3["content_sha256"])
        preview3 = c3["error"]["diff_preview"]
        self.assertTrue(preview3.strip())
        self.assertLessEqual(len(preview3), ide_workspace.MAX_DIFF_CHARS + 64)
        # Disk file remained untouched across all stale conflicts.
        self.assertEqual((self.workspace_dir / "doc.py").read_text(encoding="utf-8"), "short\n")

    def test_resolved_git_targets_blocked_through_symlinks_and_gitignore_allowed(self) -> None:
        self.open_default_workspace()
        (self.workspace_dir / ".git").mkdir()
        (self.workspace_dir / ".git" / "config").write_text("[core]\n", encoding="utf-8")
        (self.workspace_dir / ".gitignore").write_text("*.pyc\n", encoding="utf-8")
        (self.workspace_dir / "link_git_cfg").symlink_to(self.workspace_dir / ".git" / "config")
        (self.workspace_dir / "link_git_dir").symlink_to(self.workspace_dir / ".git")

        for sneaky in ("link_git_cfg", "link_git_dir/config"):
            rr = self.call("file_read", {"rel_path": sneaky})
            self.assertFalse(rr["ok"], sneaky)
            self.assertEqual(rr["error"]["code"], "path.forbidden_git")
            self.assertEqual(rr["error"]["status"], 403)

            rw = self.call("file_write", {"rel_path": sneaky, "content": "pwn\n"})
            self.assertFalse(rw["ok"], sneaky)
            self.assertEqual(rw["error"]["code"], "path.forbidden_git")

            rp = self.call(
                "file_patch",
                {"rel_path": sneaky, "expected_sha256": "0" * 64, "target": "core", "replacement": "x"},
            )
            self.assertFalse(rp["ok"], sneaky)
            self.assertEqual(rp["error"]["code"], "path.forbidden_git")

            rm = self.call("file_manage", {"action": "delete", "rel_path": sneaky})
            self.assertFalse(rm["ok"], sneaky)
            self.assertEqual(rm["error"]["code"], "path.forbidden_git")

        # tree_list hides .git symlinks even with include_hidden=True, while .gitignore remains usable.
        tree = self.call("tree_list", {"depth": 3, "include_hidden": True})
        rels = {e["rel_path"] for e in tree["entries"]}
        self.assertNotIn("link_git_cfg", rels)
        self.assertNotIn("link_git_dir", rels)
        self.assertIn(".gitignore", rels)

        gi = self.call("file_read", {"rel_path": ".gitignore"})
        self.assertTrue(gi["ok"])
        self.assertIn("*.pyc", gi["content"])

    def test_file_manage_operates_on_in_workspace_symlinks_not_referents(self) -> None:
        self.open_default_workspace()
        real_file = self.workspace_dir / "real.txt"
        real_file.write_text("keep me\n", encoding="utf-8")
        real_dir = self.workspace_dir / "real_dir"
        real_dir.mkdir()
        (real_dir / "inside.txt").write_text("safe\n", encoding="utf-8")

        alias_file = self.workspace_dir / "alias.txt"
        alias_file.symlink_to(real_file)
        alias_dir = self.workspace_dir / "alias_dir"
        alias_dir.symlink_to(real_dir)
        dangling = self.workspace_dir / "dangling.txt"
        dangling.symlink_to(self.workspace_dir / "nonexistent_inside.txt")

        # Rename symlink entry -> moves link, preserves referent.
        ren = self.call("file_manage", {"action": "rename", "rel_path": "alias.txt", "new_path": "alias2.txt"})
        self.assertTrue(ren["ok"])
        self.assertFalse(alias_file.is_symlink())
        self.assertTrue((self.workspace_dir / "alias2.txt").is_symlink())
        self.assertTrue(real_file.is_file())
        self.assertEqual(real_file.read_text(encoding="utf-8"), "keep me\n")

        # Delete file symlink, dir symlink, and dangling symlink -> removes links, leaves targets intact.
        for link_rel in ("alias2.txt", "alias_dir", "dangling.txt"):
            dres = self.call("file_manage", {"action": "delete", "rel_path": link_rel})
            self.assertTrue(dres["ok"], dres)
            self.assertFalse((self.workspace_dir / link_rel).is_symlink())

        self.assertTrue(real_file.is_file())
        self.assertEqual(real_file.read_text(encoding="utf-8"), "keep me\n")
        self.assertTrue((real_dir / "inside.txt").is_file())

        # Escaping symlink remains blocked.
        outside_file = self.outside_root / "ext.txt"
        outside_file.write_text("ext\n", encoding="utf-8")
        (self.workspace_dir / "escape_link.txt").symlink_to(outside_file)
        esc_del = self.call("file_manage", {"action": "delete", "rel_path": "escape_link.txt"})
        self.assertFalse(esc_del["ok"])
        self.assertEqual(esc_del["error"]["code"], "path.symlink_escape")

    def test_regular_file_guard_rejects_fifo_and_streaming_read_bounds_output(self) -> None:
        self.open_default_workspace()
        if hasattr(os, "mkfifo"):
            fifo_path = self.workspace_dir / "pipe.fifo"
            os.mkfifo(str(fifo_path))
            t0 = time.monotonic()
            r_fifo = self.call("file_read", {"rel_path": "pipe.fifo"})
            elapsed = time.monotonic() - t0
            self.assertFalse(r_fifo["ok"])
            self.assertEqual(r_fifo["error"]["code"], "file.not_regular")
            self.assertEqual(r_fifo["error"]["status"], 400)
            self.assertLess(elapsed, 2.0, "Reading a FIFO must fail immediately without blocking")

        # read_utf8_file rejects oversized files with 413 before buffering.
        big_path = self.workspace_dir / "big.txt"
        line = "0123456789abcdef\n"
        big_content = line * 14000  # ~238 KiB > MAX_READ_CHARS (180,000)
        big_path.write_text(big_content, encoding="utf-8")
        expected_sha = hashlib.sha256(big_content.encode("utf-8")).hexdigest()

        with self.assertRaises(ide_workspace.IdeError) as ctx:
            ide_workspace.read_utf8_file(big_path, max_bytes=1024)
        self.assertEqual(ctx.exception.code, "file.too_large")
        self.assertEqual(ctx.exception.status, 413)

        # file_read streams and caps output at MAX_READ_CHARS while keeping exact full-file SHA & line_count.
        r_big = self.call("file_read", {"rel_path": "big.txt"})
        self.assertTrue(r_big["ok"])
        self.assertTrue(r_big["truncated"])
        self.assertEqual(len(r_big["content"]), ide_workspace.MAX_READ_CHARS)
        self.assertEqual(r_big["content_sha256"], expected_sha)
        self.assertEqual(r_big["line_count"], 14000)
        self.assertEqual(r_big["size_bytes"], len(big_content.encode("utf-8")))

        # Verify CRLF split across READ_CHUNK_BYTES boundary counts lines and slices accurately.
        crlf_path = self.workspace_dir / "crlf.txt"
        crlf_text = "1234567\r\nabcdefg\r\nlastline\r\n"
        crlf_path.write_bytes(crlf_text.encode("utf-8"))
        with mock.patch.object(ide_workspace, "READ_CHUNK_BYTES", 8):
            sel, sha, lc, sz, trunc = ide_workspace.read_utf8_file_slice(
                crlf_path, start_line=2, end_line=2
            )
        self.assertEqual(sel, "abcdefg\r\n")
        self.assertEqual(lc, 3)
        self.assertEqual(sz, len(crlf_text))
        self.assertFalse(trunc)
        self.assertEqual(sha, hashlib.sha256(crlf_text.encode("utf-8")).hexdigest())

    @unittest.skipUnless(os.name == "posix", "POSIX file mode bits check")
    def test_atomic_write_and_patch_preserve_executable_file_mode(self) -> None:
        self.open_default_workspace()
        script = self.workspace_dir / "run.sh"
        script.write_text("#!/bin/sh\necho v1\n", encoding="utf-8")
        os.chmod(str(script), 0o755)
        self.assertEqual(stat.S_IMODE(os.stat(script).st_mode), 0o755)

        w = self.call("file_write", {"rel_path": "run.sh", "content": "#!/bin/sh\necho v2\n"})
        self.assertTrue(w["ok"])
        self.assertEqual(stat.S_IMODE(os.stat(script).st_mode), 0o755)

        p = self.call(
            "file_patch",
            {
                "rel_path": "run.sh",
                "expected_sha256": w["content_sha256"],
                "target": "v2",
                "replacement": "v3",
            },
        )
        self.assertTrue(p["ok"])
        self.assertEqual(stat.S_IMODE(os.stat(script).st_mode), 0o755)


class TestBoundedRunnerSearchGitDiagnosticsAndStatus(BackendTestBase):
    """Regressions for bounded runner, search exclusion, rg dotfiles/columns, git literal paths, timeouts, and PID checks."""

    def test_command_run_bounds_noisy_output_and_kills_process_tree_on_timeout(self) -> None:
        self.open_default_workspace()

        # Noisy stdout and stderr exceeding MAX_CAPTURE_BYTES are bounded during streaming.
        (self.workspace_dir / "noisy_script.py").write_text(
            "import sys\n"
            "sys.stdout.write(('\\u03b1' * 1000 + '\\n') * 200)\n"
            "sys.stderr.write(('E' * 1000 + '\\n') * 200)\n",
            encoding="utf-8",
        )
        noisy = self.call(
            "command_run",
            {
                "preset": "custom_safe",
                "args": ["python", "noisy_script.py"],
                "timeout_seconds": 15,
            },
        )
        self.assertTrue(noisy["ok"], noisy)
        self.assertEqual(noisy["exit_code"], 0)
        self.assertTrue(noisy["truncated"])
        self.assertLessEqual(len(noisy["stdout"]), ide_runner.MAX_CAPTURE_BYTES + 64)
        self.assertLessEqual(len(noisy["stderr"]), ide_runner.MAX_CAPTURE_BYTES + 64)

        # Timeout must terminate both the child process and spawned grandchild subprocesses.
        pid_file = self.workspace_dir / "grandchild.pid"
        (self.workspace_dir / "spawn_child.py").write_text(
            "import subprocess, sys, time\n"
            f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
            f"open({str(pid_file)!r}, 'w').write(str(p.pid))\n"
            "time.sleep(30)\n",
            encoding="utf-8",
        )
        res = self.call(
            "command_run",
            {
                "preset": "custom_safe",
                "args": ["python", "spawn_child.py"],
                "timeout_seconds": 1,
            },
        )
        self.assertTrue(res["ok"])
        self.assertTrue(res["timed_out"])
        self.assertEqual(res["exit_code"], -1)
        self.assertTrue(pid_file.is_file())
        grandchild_pid = int(pid_file.read_text(encoding="utf-8").strip())

        try:
            deadline = time.monotonic() + 2.0
            alive = True
            while time.monotonic() < deadline:
                try:
                    os.kill(grandchild_pid, 0)
                except ProcessLookupError:
                    alive = False
                    break
                except PermissionError:
                    alive = True
                    break
                time.sleep(0.05)
            self.assertFalse(alive, f"Grandchild PID {grandchild_pid} survived timeout kill")
        finally:
            try:
                os.kill(grandchild_pid, 9)
            except OSError:
                pass

    def test_search_and_diagnostics_exclude_protected_paths_before_reading(self) -> None:
        self.open_default_workspace()
        (self.workspace_dir / "ok.py").write_text("TOKEN = 'needle_secret'\n", encoding="utf-8")
        (self.workspace_dir / "cli-sign-in.json").write_text('{"token": "needle_secret"}\n', encoding="utf-8")
        (self.workspace_dir / ".git").mkdir()
        (self.workspace_dir / ".git" / "config").write_text("needle_secret\n", encoding="utf-8")
        (self.workspace_dir / "git_alias.py").symlink_to(self.workspace_dir / ".git" / "config")

        outside_bad = self.outside_root / "outside_broken.py"
        outside_bad.write_text("def broken(:\n    # needle_secret\n", encoding="utf-8")
        (self.workspace_dir / "escape_link.py").symlink_to(outside_bad)
        if hasattr(os, "mkfifo"):
            os.mkfifo(str(self.workspace_dir / "blocking.fifo"))

        # Python search fallback only returns ok.py and never reads protected files or blocks on FIFO.
        with mock.patch("runner.shutil.which", return_value=None):
            sres = self.call("code_search", {"query": "needle_secret"})
        self.assertTrue(sres["ok"])
        self.assertEqual([r["file"] for r in sres["results"]], ["ok.py"])

        # Ripgrep batching also receives only validated candidate paths.
        captured_argvs: list[list[str]] = []

        def fake_rg_run(argv, **_kwargs):
            captured_argvs.append(list(argv))
            return ide_runner._SubprocessResult(1, "", "", False, 1, self.data_dir / "tmp")

        with (
            mock.patch("runner.shutil.which", return_value="/usr/bin/rg"),
            mock.patch("runner._run_subprocess", side_effect=fake_rg_run),
        ):
            self.call("code_search", {"query": "needle_secret"})
        self.assertEqual(len(captured_argvs), 1)
        rg_files = captured_argvs[0][captured_argvs[0].index("--") + 2 :]
        self.assertEqual(rg_files, ["ok.py"])

        # Directory diagnostics skips outside/protected symlinks, cli-sign-in.json, and FIFOs.
        with mock.patch("runner.shutil.which", return_value=None):
            dres = self.call("diagnostics_check", {})
        self.assertTrue(dres["ok"])
        self.assertEqual(dres["error_count"], 0)
        self.assertEqual(dres["checked_files"], 1)

    def test_ripgrep_preserves_leading_dot_filenames_and_converts_multibyte_columns(self) -> None:
        self.assertEqual(ide_runner._normalize_rg_rel_path(".editorconfig"), ".editorconfig")
        self.assertEqual(ide_runner._normalize_rg_rel_path("./.editorconfig"), ".editorconfig")
        self.assertEqual(ide_runner._normalize_rg_rel_path("./sub/.env"), "sub/.env")

        # 'αβγ ' is 7 UTF-8 bytes (2+2+2+1) and 4 characters -> byte offset 7 => 1-based char column 5.
        line_text, col = ide_runner._rg_line_and_col(
            {"text": "αβγ needle\n"},
            [{"start": 7, "end": 13}],
        )
        self.assertEqual(line_text, "αβγ needle")
        self.assertEqual(col, 5)

        self.open_default_workspace()
        (self.workspace_dir / ".editorconfig").write_text("αβγ needle = true\n", encoding="utf-8")
        rg_event = json.dumps(
            {
                "type": "match",
                "data": {
                    "path": {"text": "./.editorconfig"},
                    "lines": {"text": "αβγ needle = true\n"},
                    "line_number": 1,
                    "submatches": [{"start": 7, "end": 13}],
                },
            }
        )

        with (
            mock.patch("runner.shutil.which", return_value="/usr/bin/rg"),
            mock.patch(
                "runner._run_subprocess",
                return_value=ide_runner._SubprocessResult(0, rg_event + "\n", "", False, 2, self.data_dir / "tmp"),
            ),
        ):
            rg_res = self.call("code_search", {"query": "needle"})
        self.assertTrue(rg_res["ok"])
        self.assertEqual(rg_res["engine"], "rg")
        self.assertEqual(len(rg_res["results"]), 1)
        self.assertEqual(rg_res["results"][0]["file"], ".editorconfig")
        self.assertEqual(rg_res["results"][0]["col"], 5)

        with mock.patch("runner.shutil.which", return_value=None):
            py_res = self.call("code_search", {"query": "needle"})
        self.assertEqual(py_res["results"][0]["file"], rg_res["results"][0]["file"])
        self.assertEqual(py_res["results"][0]["col"], rg_res["results"][0]["col"])

    def test_git_isolated_from_parent_repo_and_uses_literal_pathspecs(self) -> None:
        git_env = dict(os.environ)
        git_env["GIT_AUTHOR_NAME"] = "Test User"
        git_env["GIT_AUTHOR_EMAIL"] = "test@example.com"
        git_env["GIT_COMMITTER_NAME"] = "Test User"
        git_env["GIT_COMMITTER_EMAIL"] = "test@example.com"

        # Parent directory is a Git repo, but active child workspace is not.
        subprocess.run(["git", "init"], cwd=self.allowed_root, env=git_env, check=True, capture_output=True)
        (self.allowed_root / "parent_secret.txt").write_text("parent\n", encoding="utf-8")
        subprocess.run(["git", "add", "parent_secret.txt"], cwd=self.allowed_root, env=git_env, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "parent init"], cwd=self.allowed_root, env=git_env, check=True, capture_output=True)

        self.open_default_workspace()
        with mock.patch.dict(
            os.environ,
            {"GIT_DIR": str(self.allowed_root / ".git"), "GIT_WORK_TREE": str(self.allowed_root)},
        ):
            gs_child = self.call("git_status", {"log_limit": 5})
            self.assertTrue(gs_child["ok"])
            self.assertFalse(gs_child["is_git_repo"])
            self.assertEqual(gs_child["commits"], [])

            ga_child = self.call("git_action", {"action": "stage", "paths": ["x.txt"]})
            self.assertFalse(ga_child["ok"])
            self.assertEqual(ga_child["error"]["code"], "git.not_a_repo")

        # Now initialize a dedicated Git repo inside workspace_dir and test literal bracket pathspecs.
        subprocess.run(["git", "init"], cwd=self.workspace_dir, env=git_env, check=True, capture_output=True)
        (self.workspace_dir / "a.txt").write_text("a_v1\n", encoding="utf-8")
        (self.workspace_dir / "[a].txt").write_text("bracket_v1\n", encoding="utf-8")
        subprocess.run(["git", "add", "--", "a.txt", "[a].txt"], cwd=self.workspace_dir, env=git_env, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=self.workspace_dir, env=git_env, check=True, capture_output=True)

        (self.workspace_dir / "a.txt").write_text("a_v2\n", encoding="utf-8")
        (self.workspace_dir / "[a].txt").write_text("bracket_v2\n", encoding="utf-8")

        # Staging '[a].txt' must NOT match 'a.txt' as a glob.
        st = self.call("git_action", {"action": "stage", "paths": ["[a].txt"]})
        self.assertTrue(st["ok"])
        gs = self.call("git_status", {"log_limit": 5})
        self.assertEqual([x["path"] for x in gs["staged"]], ["[a].txt"])
        self.assertEqual([x["path"] for x in gs["unstaged"]], ["a.txt"])

        # Add a working-tree edit on '[a].txt' so staged and unstaged diffs differ.
        (self.workspace_dir / "[a].txt").write_text("bracket_v3\n", encoding="utf-8")
        diff_staged = self.call("git_action", {"action": "diff_file", "paths": ["[a].txt"], "staged": True})
        diff_work = self.call("git_action", {"action": "diff_file", "paths": ["[a].txt"], "staged": False})
        self.assertTrue(diff_staged["ok"] and diff_work["ok"])
        self.assertIn("bracket_v2", diff_staged["diff"])
        self.assertNotIn("bracket_v3", diff_staged["diff"])
        self.assertIn("bracket_v3", diff_work["diff"])

        # Unstage and discard '[a].txt' without disturbing 'a.txt'.
        self.assertTrue(self.call("git_action", {"action": "unstage", "paths": ["[a].txt"]})["ok"])
        self.assertTrue(self.call("git_action", {"action": "discard_file", "paths": ["[a].txt"]})["ok"])
        self.assertEqual((self.workspace_dir / "[a].txt").read_text(encoding="utf-8"), "bracket_v1\n")
        self.assertEqual((self.workspace_dir / "a.txt").read_text(encoding="utf-8"), "a_v2\n")

    def test_diagnostics_reports_ruff_and_node_timeouts_and_incomplete_failures(self) -> None:
        self.open_default_workspace()
        (self.workspace_dir / "ok.py").write_text("x = 1\n", encoding="utf-8")
        (self.workspace_dir / "ok.js").write_text("export const x = 1;\n", encoding="utf-8")

        # Ruff timeout -> 504 diagnostics.timeout.
        with (
            mock.patch("runner.shutil.which", side_effect=lambda name: "/usr/bin/ruff" if name == "ruff" else None),
            mock.patch(
                "runner._run_subprocess",
                return_value=ide_runner._SubprocessResult(-1, "", "", True, 25000, self.data_dir / "tmp"),
            ),
        ):
            r_to = self.call("diagnostics_check", {"rel_path": "ok.py"})
        self.assertFalse(r_to["ok"])
        self.assertEqual(r_to["error"]["code"], "diagnostics.timeout")
        self.assertEqual(r_to["error"]["status"], 504)

        # Ruff invalid JSON / abnormal exit / truncated stdout -> 502 diagnostics.incomplete.
        for bad_res in (
            ide_runner._SubprocessResult(0, "{bad-json", "", False, 5, self.data_dir / "tmp"),
            ide_runner._SubprocessResult(2, "", "ruff crashed", False, 5, self.data_dir / "tmp"),
            ide_runner._SubprocessResult(0, "[]", "", False, 5, self.data_dir / "tmp", stdout_truncated=True),
        ):
            with (
                mock.patch("runner.shutil.which", side_effect=lambda name: "/usr/bin/ruff" if name == "ruff" else None),
                mock.patch("runner._run_subprocess", return_value=bad_res),
            ):
                r_inc = self.call("diagnostics_check", {"rel_path": "ok.py"})
            self.assertFalse(r_inc["ok"])
            self.assertEqual(r_inc["error"]["code"], "diagnostics.incomplete")
            self.assertEqual(r_inc["error"]["status"], 502)

        # Node timeout -> 504 diagnostics.timeout (never clean ok=True).
        with (
            mock.patch("runner.shutil.which", side_effect=lambda name: "/usr/bin/node" if name == "node" else None),
            mock.patch(
                "runner._run_subprocess",
                return_value=ide_runner._SubprocessResult(-1, "", "", True, 10000, self.data_dir / "tmp"),
            ),
        ):
            n_to = self.call("diagnostics_check", {"rel_path": "ok.js"})
        self.assertFalse(n_to["ok"])
        self.assertEqual(n_to["error"]["code"], "diagnostics.timeout")
        self.assertEqual(n_to["error"]["status"], 504)

    def test_vscode_server_status_verifies_pid_identity(self) -> None:
        mock_dir = self.base / "openvscode_verify"
        mock_dir.mkdir(parents=True)
        pid_file = mock_dir / "server.pid"
        pid_file.write_text(str(os.getpid()), encoding="utf-8")

        # Live PID without installed binary must report installed=False and running=False.
        with mock.patch.dict(os.environ, {"ROCKO_OPENVSCODE_DIR": str(mock_dir)}):
            s_no_bin = self.call("vscode_server_status")
        self.assertTrue(s_no_bin["ok"])
        self.assertFalse(s_no_bin["installed"])
        self.assertFalse(s_no_bin["running"])

        # Installed binary + unrelated live PID (current test process) must report running=False.
        bin_file = mock_dir / "bin" / "openvscode-server"
        bin_file.parent.mkdir(parents=True)
        bin_file.write_text("#!/usr/bin/env python3\nimport time\ntime.sleep(30)\n", encoding="utf-8")
        if os.name == "posix":
            os.chmod(str(bin_file), 0o755)
        with mock.patch.dict(os.environ, {"ROCKO_OPENVSCODE_DIR": str(mock_dir)}):
            s_unrelated = self.call("vscode_server_status")
        self.assertTrue(s_unrelated["ok"])
        self.assertTrue(s_unrelated["installed"])
        self.assertFalse(s_unrelated["running"])

        # Verify argv matcher accepts real server-main.js and rejects inline/external scripts.
        inst_res = mock_dir.resolve()
        bin_res = bin_file.resolve()
        self.assertTrue(
            ide_runner._verify_openvscode_argv(
                ["node", str(inst_res / "out" / "server-main.js"), "--port", "3000"],
                exe_path=None,
                proc_cwd=inst_res,
                install_resolved=inst_res,
                binary_resolved=bin_res,
            )
        )
        self.assertFalse(
            ide_runner._verify_openvscode_argv(
                ["node", "-e", "setInterval(() => {}, 1000)"],
                exe_path=None,
                proc_cwd=inst_res,
                install_resolved=inst_res,
                binary_resolved=bin_res,
            )
        )

        # Launching a process directly executing the installed binary path reports running=True.
        proc = subprocess.Popen(
            [sys.executable, str(bin_file)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            pid_file.write_text(str(proc.pid), encoding="utf-8")
            with mock.patch.dict(os.environ, {"ROCKO_OPENVSCODE_DIR": str(mock_dir)}):
                s_real = self.call("vscode_server_status")
            self.assertTrue(s_real["ok"])
            self.assertTrue(s_real["installed"])
            self.assertTrue(s_real["running"])
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


class TestUiBridgeDeadlinesAndEditorSaves(unittest.TestCase):
    """Offline JavaScript runtime regressions for ui/bridge.js deadlines and ui/app.js editor saves/sync."""

    def _run_js_module(self, source: str) -> subprocess.CompletedProcess[str]:
        cmd = _find_js_test_command()
        if not cmd:
            self.skipTest("Offline JavaScript runtime unavailable in this environment")
        proc = subprocess.run(
            [*cmd, "--input-type=module"],
            input=source,
            text=True,
            capture_output=True,
            timeout=30,
        )
        if proc.returncode != 0:
            self.fail(f"JS runtime test failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        return proc

    def test_bridge_js_deadlines_and_envelope_runtime(self) -> None:
        bridge_path_json = json.dumps(str((UI_DIR / "bridge.js").resolve()))
        js_source = f"""
import assert from 'node:assert/strict';
import {{ pathToFileURL }} from 'node:url';

let now = 1000;
let nextTimerId = 1;
const timers = new Map();
const origDateNow = Date.now;
const origSetTimeout = globalThis.setTimeout;
const origClearTimeout = globalThis.clearTimeout;

Date.now = () => now;
globalThis.setTimeout = (fn, delay = 0) => {{
  const id = nextTimerId++;
  const ms = Number.isFinite(delay) ? Math.max(0, delay) : 0;
  timers.set(id, {{ fn, runAt: now + ms, delay: ms }});
  return id;
}};
globalThis.clearTimeout = (id) => {{
  timers.delete(id);
}};

function advance(ms) {{
  const target = now + ms;
  while (true) {{
    let nextId = null;
    let nextRunAt = Infinity;
    for (const [id, entry] of timers.entries()) {{
      if (entry.runAt <= target && entry.runAt < nextRunAt) {{
        nextRunAt = entry.runAt;
        nextId = id;
      }}
    }}
    if (nextId === null) break;
    const entry = timers.get(nextId);
    timers.delete(nextId);
    now = entry.runAt;
    entry.fn();
  }}
  now = target;
}}

const posted = [];
const listeners = new Map();
const fakeParent = {{
  postMessage(msg) {{
    posted.push(msg);
  }},
}};
globalThis.window = {{
  parent: fakeParent,
  addEventListener(type, fn) {{
    if (!listeners.has(type)) listeners.set(type, new Set());
    listeners.get(type).add(fn);
  }},
  removeEventListener(type, fn) {{
    listeners.get(type)?.delete(fn);
  }},
}};
function sendFromHost(msg) {{
  for (const fn of listeners.get('message') || []) {{
    fn({{ source: fakeParent, data: msg }});
  }}
}}

try {{
  const {{ connect, APP_ID, BRIDGE_PROTOCOL, BRIDGE_VERSION }} = await import(
    pathToFileURL({bridge_path_json}).href
  );

  // 1. Queued request expiring BEFORE host.init rejects and is never posted.
  const client1 = connect(APP_ID);
  const pPreInit = client1.invoke('file_write', {{ rel_path: 'a.py', content: '1' }}, {{ timeoutMs: 100 }});
  advance(100);
  await assert.rejects(pPreInit, (err) => err && err.code === 'bridge.timeout');
  sendFromHost({{
    protocol: BRIDGE_PROTOCOL,
    version: BRIDGE_VERSION,
    type: 'host.init',
    app_id: APP_ID,
    session_nonce: 'n1',
  }});
  assert.equal(posted.filter((m) => m.type === 'app.invoke').length, 0);

  // 2. Queued request behind slow in-flight call expires via timer and is never posted.
  const pSlow = client1.invoke('file_read', {{ rel_path: 'slow.py' }}, {{ timeoutMs: 500, requestId: 'req_slow' }});
  const pExp = client1.invoke('file_write', {{ rel_path: 'exp.py', content: 'x' }}, {{ timeoutMs: 100, requestId: 'req_exp' }});
  const invokes1 = posted.filter((m) => m.type === 'app.invoke');
  assert.equal(invokes1.length, 1);
  assert.equal(invokes1[0].request_id, 'req_slow');
  assert.ok('arguments' in invokes1[0] && !('args' in invokes1[0]));
  assert.equal(invokes1[0].session_nonce, 'n1');

  advance(100);
  await assert.rejects(pExp, (err) => err && err.code === 'bridge.timeout');

  // 3. Synchronously prune expired queued request when clock jumped past deadline before drain.
  const pPrune = client1.invoke('file_write', {{ rel_path: 'prune.py', content: 'y' }}, {{ timeoutMs: 50, requestId: 'req_prune' }});
  const pPruneCheck = assert.rejects(pPrune, (err) => err && err.code === 'bridge.timeout');
  now += 60; // Jump clock without firing queue timer first.
  sendFromHost({{
    protocol: BRIDGE_PROTOCOL,
    version: BRIDGE_VERSION,
    type: 'host.invoke.result',
    app_id: APP_ID,
    session_nonce: 'n1',
    request_id: 'req_slow',
    ok: true,
    result: {{ ok: true }},
  }});
  await pSlow;
  await pPruneCheck;
  assert.equal(posted.filter((m) => m.type === 'app.invoke').length, 1);

  // 4. Queued request sent after waiting gets only remaining deadline time (not full timeoutMs).
  const pFirst = client1.invoke('file_read', {{ rel_path: 'f1.py' }}, {{ timeoutMs: 500, requestId: 'req_f1' }});
  const pSecond = client1.invoke('file_write', {{ rel_path: 'f2.py', content: 'z' }}, {{ timeoutMs: 200, requestId: 'req_f2' }});
  advance(140);
  sendFromHost({{
    protocol: BRIDGE_PROTOCOL,
    version: BRIDGE_VERSION,
    type: 'host.invoke.result',
    app_id: APP_ID,
    session_nonce: 'n1',
    request_id: 'req_f1',
    ok: true,
    result: {{ ok: true }},
  }});
  await pFirst;
  assert.equal(posted.filter((m) => m.request_id === 'req_f2').length, 1);

  let secondSettled = false;
  pSecond.catch(() => {{ secondSettled = true; }});
  advance(59);
  await Promise.resolve();
  assert.equal(secondSettled, false);
  advance(1);
  await assert.rejects(pSecond, (err) => err && err.code === 'bridge.timeout');

  client1.disconnect();
  assert.equal(timers.size, 0);
}} finally {{
  Date.now = origDateNow;
  globalThis.setTimeout = origSetTimeout;
  globalThis.clearTimeout = origClearTimeout;
}}
"""
        self._run_js_module(js_source)

    def test_app_js_editor_saves_polling_workspace_switch_and_staged_git_diff_runtime(self) -> None:
        app_path_json = json.dumps(str((UI_DIR / "app.js").resolve()))
        js_source = f"""
import assert from 'node:assert/strict';
import {{ pathToFileURL }} from 'node:url';

const realSetTimeout = globalThis.setTimeout;
const realClearTimeout = globalThis.clearTimeout;
const trackedTimers = new Set();
globalThis.setTimeout = (fn, ms = 0) => {{
  const id = realSetTimeout(() => {{
    trackedTimers.delete(id);
    fn();
  }}, ms);
  trackedTimers.add(id);
  return id;
}};
globalThis.clearTimeout = (id) => {{
  trackedTimers.delete(id);
  realClearTimeout(id);
}};
globalThis.setInterval = () => 1;
globalThis.clearInterval = () => {{}};

class FakeClassList {{
  constructor(el) {{
    this.el = el;
    this.set = new Set();
  }}
  add(...cls) {{
    for (const c of cls) if (c) this.set.add(c);
  }}
  remove(...cls) {{
    for (const c of cls) this.set.delete(c);
  }}
  toggle(c, force) {{
    if (force === undefined) {{
      if (this.set.has(c)) this.set.delete(c);
      else this.set.add(c);
    }} else if (force) {{
      this.set.add(c);
    }} else {{
      this.set.delete(c);
    }}
  }}
  contains(c) {{
    return this.set.has(c);
  }}
}}

class FakeElement {{
  constructor(tagName = 'div', id = '') {{
    this.tagName = String(tagName).toUpperCase();
    this.id = id;
    this.classList = new FakeClassList(this);
    this.dataset = {{}};
    this.style = {{}};
    this.attributes = new Map();
    this.childNodes = [];
    this.parentNode = null;
    this.listeners = new Map();
    this.textContent = '';
    this.value = '';
    this.checked = false;
    this.disabled = false;
    this.title = '';
    this.placeholder = '';
    this.scrollTop = 0;
    this.scrollLeft = 0;
    this.selectionStart = 0;
    this.selectionEnd = 0;
    this.onclick = null;
  }}
  get className() {{
    return Array.from(this.classList.set).join(' ');
  }}
  set className(val) {{
    this.classList.set = new Set(String(val || '').split(/\\s+/).filter(Boolean));
  }}
  setAttribute(k, v) {{
    const s = String(v);
    this.attributes.set(k, s);
    if (k === 'value') this.value = s;
    if (k === 'title') this.title = s;
    if (k === 'placeholder') this.placeholder = s;
  }}
  getAttribute(k) {{
    return this.attributes.get(k) ?? null;
  }}
  appendChild(node) {{
    if (!node) return node;
    if (node.tagName === '#FRAGMENT') {{
      for (const ch of node.childNodes.splice(0)) this.appendChild(ch);
      return node;
    }}
    node.parentNode = this;
    this.childNodes.push(node);
    return node;
  }}
  replaceChildren(...nodes) {{
    this.childNodes = [];
    for (const n of nodes) this.appendChild(n);
  }}
  remove() {{
    if (!this.parentNode) return;
    const idx = this.parentNode.childNodes.indexOf(this);
    if (idx !== -1) this.parentNode.childNodes.splice(idx, 1);
    this.parentNode = null;
  }}
  addEventListener(type, fn) {{
    if (!this.listeners.has(type)) this.listeners.set(type, new Set());
    this.listeners.get(type).add(fn);
  }}
  removeEventListener(type, fn) {{
    this.listeners.get(type)?.delete(fn);
  }}
  dispatchEvent(evt) {{
    const event = evt || {{ type: '' }};
    if (!event.preventDefault) event.preventDefault = () => {{}};
    if (!event.stopPropagation) event.stopPropagation = () => {{}};
    if (event.type === 'click' && typeof this.onclick === 'function') this.onclick(event);
    for (const fn of this.listeners.get(event.type) || []) fn(event);
  }}
  focus() {{}}
  select() {{}}
  setSelectionRange(a, b) {{
    this.selectionStart = a;
    this.selectionEnd = b;
  }}
}}

const byId = new Map();
function getEl(id) {{
  if (!byId.has(id)) byId.set(id, new FakeElement('div', id));
  return byId.get(id);
}}

function collectText(node) {{
  if (!node) return '';
  if (node.nodeType === 3) return node.textContent || '';
  const parts = [];
  if (node.textContent) parts.push(node.textContent);
  for (const ch of node.childNodes || []) parts.push(collectText(ch));
  return parts.join(' ');
}}

function collectButtons(node, label, out = []) {{
  if (!node) return out;
  if (node.tagName === 'BUTTON' && node.textContent === label) out.push(node);
  for (const ch of node.childNodes || []) collectButtons(ch, label, out);
  return out;
}}

const winListeners = new Map();
const invokes = [];
let heldHandler = null;
let currentState = {{
  workspace: {{ workspace_id: 'ws_a', name: 'WS A', path: '/mnt/e/ws_a', active: true }},
  revision: 1,
  open_tabs: [{{ rel_path: 'notes.py', content_sha256: 'sha1', last_actor: 'agent' }}],
  active_tab: 'notes.py',
  recent_diffs: [],
  files: {{
    'notes.py': {{ content: 'v1\\n', content_sha256: 'sha1', truncated: false, line_count: 1, size_bytes: 3 }},
  }},
  git_status: {{
    ok: true, is_git_repo: true, branch: 'main', ahead: 0, behind: 0,
    staged: [], unstaged: [], untracked: [], commits: [], diff: '',
  }},
}};

function replyToApp(requestId, result) {{
  queueMicrotask(() => {{
    const msg = {{
      protocol: 'rocko-app-bridge',
      version: 1,
      type: 'host.invoke.result',
      app_id: 'rocko-code-ide',
      session_nonce: 'nonce1',
      request_id: requestId,
      ok: true,
      result,
    }};
    for (const fn of winListeners.get('message') || []) {{
      fn({{ source: fakeParent, data: msg }});
    }}
  }});
}}

const fakeParent = {{
  postMessage(msg) {{
    if (msg.type !== 'app.invoke') return;
    invokes.push(msg);
    if (heldHandler && heldHandler(msg)) return;
    const tool = msg.tool;
    const args = msg.arguments || {{}};
    if (tool === 'workspace_list') {{
      replyToApp(msg.request_id, {{
        ok: true,
        workspaces: [currentState.workspace],
        active_workspace: currentState.workspace,
        recent_files: [],
        allowed_roots: ['/mnt/e'],
        revision: currentState.revision,
      }});
    }} else if (tool === 'tree_list') {{
      replyToApp(msg.request_id, {{
        ok: true,
        workspace_path: currentState.workspace.path,
        rel_path: '',
        entries: [],
        total: 0,
        truncated: false,
      }});
    }} else if (tool === 'ide_session_state') {{
      replyToApp(msg.request_id, {{
        ok: true,
        revision: currentState.revision,
        active_workspace: currentState.workspace,
        active_tab: currentState.active_tab,
        open_tabs: currentState.open_tabs,
        cursor: {{ rel_path: currentState.active_tab, line: 1, col: 1 }},
        recent_diffs: currentState.recent_diffs,
        activity: [],
      }});
    }} else if (tool === 'file_read') {{
      const f = currentState.files[args.rel_path] || {{
        content: '', content_sha256: 'sha_empty', truncated: false, line_count: 1, size_bytes: 0,
      }};
      replyToApp(msg.request_id, {{
        ok: true,
        rel_path: args.rel_path,
        language: 'python',
        revision: currentState.revision,
        ...f,
      }});
    }} else if (tool === 'git_status') {{
      replyToApp(msg.request_id, currentState.git_status);
    }} else if (tool === 'git_action') {{
      replyToApp(msg.request_id, {{
        ok: true,
        action: args.action,
        paths: args.paths,
        diff: args.staged ? '--- a/staged\\n+++ b/staged\\n+staged_diff' : '--- a/work\\n+++ b/work\\n+work_diff',
        message: 'ok',
        revision: currentState.revision,
      }});
    }} else if (tool === 'vscode_server_status') {{
      replyToApp(msg.request_id, {{
        ok: true, stage: 'stage_2_optional', installed: false, running: false,
        install_dir: '/mnt/e/ov', binary_path: '', node_available: false, node_version: '',
        extension_registry: 'Open VSX Registry', license: 'MIT', auto_download: false,
        message: 'opt', setup_steps: [], sandbox_note: 'sandbox',
      }});
    }} else {{
      replyToApp(msg.request_id, {{ ok: true }});
    }}
  }},
}};

globalThis.window = {{
  parent: fakeParent,
  addEventListener(type, fn) {{
    if (!winListeners.has(type)) winListeners.set(type, new Set());
    winListeners.get(type).add(fn);
  }},
  removeEventListener(type, fn) {{
    winListeners.get(type)?.delete(fn);
  }},
  dispatchEvent(evt) {{
    for (const fn of winListeners.get(evt.type) || []) fn(evt);
  }},
}};

globalThis.document = {{
  readyState: 'complete',
  hidden: false,
  documentElement: {{ dataset: {{}} }},
  body: {{ dataset: {{}} }},
  addEventListener() {{}},
  getElementById: getEl,
  querySelectorAll: () => [],
  createElement: (tag) => new FakeElement(tag),
  createDocumentFragment: () => new FakeElement('#FRAGMENT'),
  createTextNode: (text) => ({{ nodeType: 3, textContent: String(text) }}),
}};

function sendHostEvent(type, extra = {{}}) {{
  const msg = {{
    protocol: 'rocko-app-bridge',
    version: 1,
    type,
    app_id: 'rocko-code-ide',
    session_nonce: 'nonce1',
    ...extra,
  }};
  for (const fn of winListeners.get('message') || []) {{
    fn({{ source: fakeParent, data: msg }});
  }}
}}

async function settle(turns = 12) {{
  for (let i = 0; i < turns; i += 1) {{
    await new Promise((r) => realSetTimeout(r, 0));
  }}
}}

try {{
  await import(pathToFileURL({app_path_json}).href);
  sendHostEvent('host.init');
  await settle(16);

  const ta = getEl('editor-textarea');
  const btnSave = getEl('btn-save-file');
  const btnOverwrite = getEl('btn-conflict-overwrite');
  const breadcrumbStats = getEl('breadcrumb-stats');
  const breadcrumbSha = getEl('breadcrumb-sha');
  const conflictBanner = getEl('conflict-banner');

  // 1. Delayed save preserves edits typed while file_write is in flight, and live hash avoids false conflict.
  assert.equal(ta.value, 'v1\\n');
  assert.equal(btnSave.disabled, false);

  ta.value = 'v2\\n';
  ta.dispatchEvent({{ type: 'input' }});
  assert.ok(breadcrumbStats.textContent.includes('Modified'));

  let heldWrite = null;
  heldHandler = (msg) => {{
    if (msg.tool === 'file_write') {{
      heldWrite = msg;
      return true;
    }}
    return false;
  }};
  btnSave.dispatchEvent({{ type: 'click' }});
  await settle(6);
  assert.ok(heldWrite, 'Expected file_write request');
  assert.equal(heldWrite.arguments.content, 'v2\\n');
  assert.equal(heldWrite.arguments.expected_sha256, 'sha1');

  // Type newer edit while save is still in flight.
  ta.value = 'v2\\nplus_v3\\n';
  ta.dispatchEvent({{ type: 'input' }});

  // Update backend session state with live hash sha2 plus an older diff entry with sha1.
  currentState.revision = 2;
  currentState.open_tabs = [{{ rel_path: 'notes.py', content_sha256: 'sha2', last_actor: 'human' }}];
  currentState.recent_diffs = [
    {{ id: 1, rel_path: 'notes.py', content_sha256: 'sha1', actor: 'agent', diff: 'old' }},
    {{ id: 2, rel_path: 'notes.py', content_sha256: 'sha2', actor: 'human', diff: 'new' }},
  ];
  heldHandler = null;
  replyToApp(heldWrite.request_id, {{ ok: true, rel_path: 'notes.py', content_sha256: 'sha2' }});
  await settle(16);

  assert.equal(ta.value, 'v2\\nplus_v3\\n');
  assert.ok(breadcrumbStats.textContent.includes('Modified'), 'Newer edits must remain dirty');
  assert.ok(breadcrumbSha.textContent.includes('sha2'));
  assert.equal(conflictBanner.classList.contains('hidden'), true, 'Live hash match must not flag conflict');

  // 2. Truncated preview blocks full-file saves (button disabled + Ctrl+S blocked).
  currentState.workspace = {{ workspace_id: 'ws_trunc', name: 'WS Trunc', path: '/mnt/e/ws_trunc', active: true }};
  currentState.revision = 3;
  currentState.open_tabs = [{{ rel_path: 'big.log', content_sha256: 'sha_big', last_actor: 'agent' }}];
  currentState.active_tab = 'big.log';
  currentState.recent_diffs = [];
  currentState.files = {{
    'big.log': {{ content: 'preview_only', content_sha256: 'sha_big', truncated: true, line_count: 5000, size_bytes: 500000 }},
  }};
  sendHostEvent('host.state.changed');
  await settle(16);

  assert.equal(btnSave.disabled, true);
  assert.equal(btnOverwrite.disabled, true);
  const writesBefore = invokes.filter((m) => m.tool === 'file_write').length;
  window.dispatchEvent({{ type: 'keydown', ctrlKey: true, shiftKey: false, key: 's', preventDefault() {{}} }});
  await settle(8);
  assert.equal(invokes.filter((m) => m.tool === 'file_write').length, writesBefore);

  // 3. Background polling reload rechecks cleanliness and preserves edits typed while file_read is pending.
  currentState.workspace = {{ workspace_id: 'ws_poll', name: 'WS Poll', path: '/mnt/e/ws_poll', active: true }};
  currentState.revision = 4;
  currentState.open_tabs = [{{ rel_path: 'poll.py', content_sha256: 'sha_p1', last_actor: 'agent' }}];
  currentState.active_tab = 'poll.py';
  currentState.files = {{
    'poll.py': {{ content: 'clean_v1\\n', content_sha256: 'sha_p1', truncated: false, line_count: 1, size_bytes: 9 }},
  }};
  sendHostEvent('host.state.changed');
  await settle(16);
  assert.equal(ta.value, 'clean_v1\\n');

  let heldRead = null;
  heldHandler = (msg) => {{
    if (msg.tool === 'file_read' && msg.arguments.rel_path === 'poll.py') {{
      heldRead = msg;
      return true;
    }}
    return false;
  }};
  currentState.revision = 5;
  currentState.open_tabs = [{{ rel_path: 'poll.py', content_sha256: 'sha_p2', last_actor: 'agent' }}];
  sendHostEvent('host.state.changed');
  await settle(8);
  assert.ok(heldRead, 'Expected background file_read');

  // User types while background reload is in flight.
  ta.value = 'typed_during_read\\n';
  ta.dispatchEvent({{ type: 'input' }});

  heldHandler = null;
  replyToApp(heldRead.request_id, {{
    ok: true, rel_path: 'poll.py', content: 'disk_v2\\n', content_sha256: 'sha_p2',
    truncated: false, line_count: 1, size_bytes: 8, language: 'python', revision: 5,
  }});
  await settle(12);
  assert.equal(ta.value, 'typed_during_read\\n', 'Background reload must not clobber dirty edits');
  assert.equal(conflictBanner.classList.contains('hidden'), false, 'Conflict banner must appear');

  // 4. Workspace switch drops old-root tabs and staged Git row sends staged: true.
  currentState.workspace = {{ workspace_id: 'ws_b', name: 'WS B', path: '/mnt/e/ws_b', active: true }};
  currentState.revision = 6;
  currentState.open_tabs = [{{ rel_path: 'b_only.py', content_sha256: 'sha_b1', last_actor: 'agent' }}];
  currentState.active_tab = 'b_only.py';
  currentState.files = {{
    'b_only.py': {{ content: 'b = 1\\n', content_sha256: 'sha_b1', truncated: false, line_count: 1, size_bytes: 6 }},
  }};
  currentState.git_status = {{
    ok: true, is_git_repo: true, branch: 'main', ahead: 0, behind: 0,
    staged: [{{ path: 'both.py', status: 'M' }}],
    unstaged: [{{ path: 'both.py', status: 'M' }}],
    untracked: [], commits: [], diff: '',
  }};
  sendHostEvent('host.state.changed');
  await settle(20);

  const tabsText = collectText(getEl('tabs-strip'));
  assert.ok(tabsText.includes('b_only.py'), `Expected b_only.py in tabs: ${{tabsText}}`);
  assert.ok(!tabsText.includes('poll.py'), `Old root tab leaked into new workspace: ${{tabsText}}`);

  const diffButtons = collectButtons(getEl('git-content'), 'Diff');
  assert.equal(diffButtons.length, 2, 'Expected staged and unstaged Diff buttons');

  diffButtons[0].dispatchEvent({{ type: 'click' }});
  await settle(10);
  const gitActionsAfterStaged = invokes.filter((m) => m.tool === 'git_action');
  assert.equal(gitActionsAfterStaged.length, 1);
  assert.equal(gitActionsAfterStaged[0].arguments.action, 'diff_file');
  assert.equal(gitActionsAfterStaged[0].arguments.staged, true);
  assert.deepEqual(gitActionsAfterStaged[0].arguments.paths, ['both.py']);

  diffButtons[1].dispatchEvent({{ type: 'click' }});
  await settle(10);
  const gitActionsAfterUnstaged = invokes.filter((m) => m.tool === 'git_action');
  assert.equal(gitActionsAfterUnstaged.length, 2);
  assert.notEqual(gitActionsAfterUnstaged[1].arguments.staged, true);
  assert.deepEqual(gitActionsAfterUnstaged[1].arguments.paths, ['both.py']);
}} finally {{
  window.dispatchEvent({{ type: 'beforeunload' }});
  for (const id of trackedTimers) realClearTimeout(id);
  trackedTimers.clear();
}}
"""
        self._run_js_module(js_source)


class TestHostContractAndHardening(unittest.TestCase):
    """Verify live Agent Rocko 3-arg invoke(), 40 KiB budget, read_only mode, and review hardening."""

    def setUp(self) -> None:
        self.base_dir = Path(tempfile.mkdtemp(prefix="rocko_ide_host_"))
        self.data_dir = self.base_dir / "data"
        self.workspace_dir = self.base_dir / "ws"
        self.workspace_dir.mkdir(parents=True, exist_ok=True)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._old_roots = os.environ.get("ROCKO_IDE_ALLOWED_ROOTS")
        os.environ["ROCKO_IDE_ALLOWED_ROOTS"] = str(self.base_dir)

    def tearDown(self) -> None:
        if self._old_roots is None:
            os.environ.pop("ROCKO_IDE_ALLOWED_ROOTS", None)
        else:
            os.environ["ROCKO_IDE_ALLOWED_ROOTS"] = self._old_roots
        shutil.rmtree(self.base_dir, ignore_errors=True)

    def test_three_arg_host_invoke_and_read_only_isolation(self) -> None:
        host_db = self.data_dir / "app.sqlite3"
        ro_ctx = {
            "app_id": "rocko-code-ide",
            "db_path": str(host_db),
            "read_only": True,
            "job_id": "job-ro-1",
        }
        # First read-only call before ide.sqlite3 exists must not create any SQLite files.
        res_ro = ide_main.invoke("workspace_list", {}, ro_ctx)
        self.assertTrue(res_ro["ok"])
        self.assertEqual(res_ro["workspaces"], [])
        self.assertFalse((self.data_dir / "ide.sqlite3").exists())
        self.assertFalse(host_db.exists())

        # Write call rejected under read_only=True.
        denied = ide_main.invoke("workspace_open", {"path": str(self.workspace_dir)}, ro_ctx)
        self.assertFalse(denied["ok"])
        self.assertEqual(denied["error"]["code"], "tool.read_only")

        # Mutable host call creates ide.sqlite3 without touching host app.sqlite3.
        rw_ctx = {
            "app_id": "rocko-code-ide",
            "db_path": str(host_db),
            "read_only": False,
            "job_id": "job-rw-1",
        }
        opened = ide_main.invoke("workspace_open", {"path": str(self.workspace_dir), "name": "HostWS"}, rw_ctx)
        self.assertTrue(opened["ok"])
        self.assertTrue((self.data_dir / "ide.sqlite3").is_file())
        self.assertFalse(host_db.exists())

        # Subsequent read-only call reads ide.sqlite3 cleanly.
        res_ro2 = ide_main.invoke("workspace_list", {}, ro_ctx)
        self.assertTrue(res_ro2["ok"])
        self.assertEqual(len(res_ro2["workspaces"]), 1)
        self.assertEqual(res_ro2["active_workspace"]["name"], "HostWS")

    def test_host_budget_caps_large_file_read_under_40kib(self) -> None:
        host_db = self.data_dir / "app.sqlite3"
        rw_ctx = {"app_id": "rocko-code-ide", "db_path": str(host_db), "read_only": False, "job_id": "job-big"}
        ide_main.invoke("workspace_open", {"path": str(self.workspace_dir)}, rw_ctx)
        big_file = self.workspace_dir / "huge.py"
        big_text = ("x = '0123456789abcdef'\n") * 5000  # ~115 KiB
        big_file.write_text(big_text, encoding="utf-8")

        res = ide_main.invoke("file_read", {"rel_path": "huge.py"}, rw_ctx)
        self.assertTrue(res["ok"])
        self.assertTrue(res["truncated"])
        self.assertEqual(res["content_sha256"], hashlib.sha256(big_text.encode("utf-8")).hexdigest())
        encoded = json.dumps(res, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        self.assertLessEqual(len(encoded), ide_main.MAX_HOST_RESULT_BYTES)

    def test_blank_expected_sha256_rejected_and_pythondontwritebytecode(self) -> None:
        ide_main.invoke("workspace_open", {"path": str(self.workspace_dir)}, data_dir=self.data_dir)
        ide_main.invoke("file_write", {"rel_path": "a.py", "content": "x = 1\n"}, data_dir=self.data_dir)
        bad = ide_main.invoke(
            "file_write",
            {"rel_path": "a.py", "content": "x = 2\n", "expected_sha256": "   "},
            data_dir=self.data_dir,
        )
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["error"]["status"], 400)

        env, _tmp = ide_runner.build_safe_env(self.data_dir)
        self.assertEqual(env.get("PYTHONDONTWRITEBYTECODE"), "1")

    def test_cli_data_dir_not_overridden_by_envelope(self) -> None:
        other_dir = self.base_dir / "other_data"
        other_dir.mkdir(parents=True, exist_ok=True)
        resp = ide_main._handle_envelope(
            {"tool": "workspace_open", "arguments": {"path": str(self.workspace_dir)}, "data_dir": str(other_dir)},
            default_data_dir=str(self.data_dir),
        )
        self.assertTrue(resp["ok"])
        self.assertTrue((self.data_dir / "ide.sqlite3").is_file())
        self.assertFalse((other_dir / "ide.sqlite3").exists())

    def test_v012_security_and_read_only_regressions(self) -> None:
        # IDE-02: is_c_drive_path matches ONLY C: / /mnt/c, never E: or D:.
        self.assertTrue(ide_workspace.is_c_drive_path("C:\\Windows\\Temp"))
        self.assertTrue(ide_workspace.is_c_drive_path("c:/Users/foo"))
        self.assertTrue(ide_workspace.is_c_drive_path("\\\\?\\C:\\data"))
        self.assertTrue(ide_workspace.is_c_drive_path("/mnt/c/Users"))
        self.assertFalse(ide_workspace.is_c_drive_path("E:\\AgentRocko_tmp\\data"))
        self.assertFalse(ide_workspace.is_c_drive_path("D:\\Projects\\app"))
        self.assertFalse(ide_workspace.is_c_drive_path("/mnt/e/workspaces/proj"))

        # IDE-01 / RED-01: Default allowed roots never include /mnt/e or /var/lib/agent-rocko directly,
        # and AgentRocko Core source & /var/lib/agent-rocko/apps are unconditionally rejected.
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ROCKO_IDE_ALLOWED_ROOTS", None)
            default_roots = [str(r).replace("\\", "/") for r in ide_workspace.get_allowed_roots()]
            self.assertNotIn("/mnt/e", default_roots)
            self.assertNotIn("/var/lib/agent-rocko", default_roots)

        for forbidden_path in (
            Path("/var/lib/agent-rocko/apps/rocko-code-ide"),
            Path("/var/lib/agent-rocko/state"),
            Path("/mnt/e/AgentRocko"),
            Path("/mnt/e/AgentRocko/src/agent_rocko/main.py"),
            self.base_dir / "AgentRocko",
        ):
            with self.assertRaises(ide_workspace.IdeError) as ctx:
                ide_workspace._check_sensitive_rocko_path(forbidden_path)
            self.assertEqual(ctx.exception.status, 403)

        # Trying to open an AgentRocko Core source directory under an allowed root is rejected.
        fake_core = self.base_dir / "AgentRocko"
        fake_core.mkdir(parents=True, exist_ok=True)
        res_core = ide_main.invoke(
            "workspace_open",
            {"path": str(fake_core)},
            data_dir=self.data_dir,
        )
        self.assertFalse(res_core["ok"])
        self.assertEqual(res_core["error"]["code"], "path.forbidden")
        self.assertEqual(res_core["error"]["status"], 403)

        # IDE-03: read_only=True must NEVER create data_dir or data_dir/tmp on disk.
        ro_never_exist = self.base_dir / "ro_never_exist"
        ro_ctx = {
            "app_id": "rocko-code-ide",
            "db_path": str(ro_never_exist / "app.sqlite3"),
            "read_only": True,
        }
        r_wl = ide_main.invoke("workspace_list", {}, ro_ctx)
        self.assertTrue(r_wl["ok"])
        self.assertFalse(ro_never_exist.exists(), "workspace_list(read_only=True) created data_dir!")

        r_vs = ide_main.invoke("vscode_server_status", {}, ro_ctx)
        self.assertTrue(r_vs["ok"])
        self.assertFalse(ro_never_exist.exists(), "vscode_server_status(read_only=True) created data_dir!")

        # IDE-04: check_diagnostics enforces MAX_FILE_BYTES cap cleanly instead of OOMing.
        ide_main.invoke("workspace_open", {"path": str(self.workspace_dir)}, data_dir=self.data_dir)
        oversized_py = self.workspace_dir / "huge_diag.py"
        oversized_py.write_text("x = 1\n" * 500, encoding="utf-8")
        with mock.patch.object(ide_runner, "MAX_FILE_BYTES", 64):
            diag_res = ide_main.invoke("diagnostics_check", {"rel_path": "huge_diag.py"}, data_dir=self.data_dir)
        self.assertTrue(diag_res["ok"])
        self.assertEqual(diag_res["diagnostics"][0]["code"], "IO-SIZE")
        self.assertEqual(diag_res["diagnostics"][0]["severity"], "warning")

        # IDE-05: tree_list hides cli-sign-in.json and does not follow directory symlink loops.
        (self.workspace_dir / "cli-sign-in.json").write_text('{"token":"x"}\n', encoding="utf-8")
        (self.workspace_dir / "ok.py").write_text("x = 1\n", encoding="utf-8")
        loop_link = self.workspace_dir / "loop_dir"
        try:
            loop_link.symlink_to(self.workspace_dir, target_is_directory=True)
            has_loop_link = True
        except OSError:
            has_loop_link = False
        tree_res = ide_main.invoke("tree_list", {"depth": 5, "include_hidden": True}, data_dir=self.data_dir)
        self.assertTrue(tree_res["ok"])
        tree_rels = [e["rel_path"] for e in tree_res["entries"]]
        self.assertNotIn("cli-sign-in.json", tree_rels)
        if has_loop_link:
            self.assertFalse(any(p.startswith("loop_dir/loop_dir") for p in tree_rels), tree_rels)

        # IDE-07: git_action(diff_file) succeeds in read_only=True mode without mutating DB or creating tmp/.
        git_env = dict(os.environ)
        git_env["GIT_AUTHOR_NAME"] = "Test"
        git_env["GIT_AUTHOR_EMAIL"] = "t@example.com"
        git_env["GIT_COMMITTER_NAME"] = "Test"
        git_env["GIT_COMMITTER_EMAIL"] = "t@example.com"
        subprocess.run(["git", "init"], cwd=self.workspace_dir, env=git_env, check=True, capture_output=True)
        subprocess.run(["git", "add", "ok.py"], cwd=self.workspace_dir, env=git_env, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=self.workspace_dir, env=git_env, check=True, capture_output=True)
        (self.workspace_dir / "ok.py").write_text("x = 2\n", encoding="utf-8")

        tmp_subdir = self.data_dir / "tmp"
        if tmp_subdir.exists():
            shutil.rmtree(tmp_subdir)
        ro_existing_ctx = {
            "app_id": "rocko-code-ide",
            "db_path": str(self.data_dir / "app.sqlite3"),
            "read_only": True,
        }
        diff_ro = ide_main.invoke(
            "git_action",
            {"action": "diff_file", "paths": ["ok.py"]},
            ro_existing_ctx,
        )
        self.assertTrue(diff_ro["ok"], diff_ro)
        self.assertIn("x = 2", diff_ro["diff"])
        self.assertFalse(tmp_subdir.exists(), "read_only git_action(diff_file) created data_dir/tmp!")

        # Mutating git_action(stage) still rejected under read_only=True.
        stage_ro = ide_main.invoke(
            "git_action",
            {"action": "stage", "paths": ["ok.py"]},
            ro_existing_ctx,
        )
        self.assertFalse(stage_ro["ok"])
        self.assertEqual(stage_ro["error"]["code"], "tool.read_only")


if __name__ == "__main__":
    unittest.main()
