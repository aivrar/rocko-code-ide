# Rocko Code IDE (`rocko-code-ide`) — Design Brief (v0.1.0)

## Mission
Build **`rocko-code-ide`** ("Rocko Code IDE"), an official MIT-licensed Tier 2 **Agent Rocko App** giving both human developers and **any Agent Rocko orchestrator or worker role of any level** (Master Rocko, sub-orchestrators, sub-sub-orchestrators, workers, reviewers) a live, co-driven codebase IDE inside Agent Rocko's Canvas — plus a clean, optional Stage 2 manager for launching full MIT `microsoft/vscode` (`openvscode-server` + Open VSX) stored strictly on `E:`.

## Core Principles & Constraints
1. **Strict Canvas Sandbox & CSP Compliance:**
   - Agent Rocko serves `/apps/rocko-code-ide/*` inside an opaque-origin iframe (`sandbox="allow-scripts allow-forms allow-downloads"`, `connect-src 'none'`, no `'unsafe-eval'`, no `blob:` web workers, no external CDNs, no `innerHTML`).
   - Therefore, Stage 1 Canvas UI MUST be 100% self-contained static HTML/CSS/ES modules (`ui/index.html`, `ui/styles.css`, `ui/bridge.js`, `ui/highlighter.js`, `ui/app.js`) with **zero `innerHTML`**, **zero `eval`/`new Function`**, **zero external URLs**, **zero `fetch` calls** — communicating exclusively via `rocko-app-bridge` v1 `postMessage` (`app.invoke` sending `"arguments"`, NEVER `"args"`!).
   - Never pass raw `null` to `replaceChildren(...)` — always `.filter(Boolean)`.
2. **VS Code Dark+ Ergonomics + Live Agent Co-Driving:**
   - Clean, responsive VS Code-inspired workbench layout:
     - **Activity Bar** (Explorer, Search, Source Control / Git, Problems / Diagnostics, Terminal / Runner, Agent Co-Drive Feed, OpenVSCode Power Pack).
     - **Collapsible Sidebar** (Project root picker, tree explorer with file/folder icons & quick create/delete, ripgrep workspace search with click-to-jump, Git status/stage/diff view, Problems list).
     - **Multi-Tab Code Editor** with line numbers, VS Code Dark+ syntax highlighting (`highlighter.js` for Python, JS/TS, Rust, JSON, HTML, CSS, Markdown, Bash, YAML, SQL, Go), `Ctrl+S` save, `Ctrl+P` quick file open, `Ctrl+Shift+F` search, Tab/Shift+Tab indent, live cursor position, dirty indicator, optimistic `content_sha256` conflict detection, and **Side-by-Side / Unified Diff toggle**!
     - **Bottom Drawer** (Problems / Diagnostics + Bounded Test/Command Runner output + Live Agent Co-Drive Activity timeline showing every edit, patch, search, or check performed by Rocko/orchestrators/workers with actor badges!).
3. **Structured Co-Driving for Orchestrators & Workers of Every Level:**
   - Agents NEVER drive the IDE via brittle clicks — they call the exact same typed tools backed by the project folder on disk and shared SQLite session state (`data/app.sqlite3`), so every agent read, patch, diagnostic check, or test run updates open tabs, live diffs, and the co-drive timeline for the human in real time.
   - Concurrent edits are protected by SHA-256 optimistic concurrency (`expected_sha256` → `409 file.conflict` with current hash & diff preview) and session `expected_revision` (`409 revision.conflict`).
4. **Strict Portable Storage & Path Containment (Zero `C:` Writes):**
   - Only allow workspace roots under `/var/lib/agent-rocko` (excluding sensitive secret/auth internals like `secrets/`, `credentials/`, `cli-sign-in.json`) OR `/mnt/e/` (or `ROCKO_IDE_ALLOWED_ROOTS` in tests).
   - Refuse `C:`, `/mnt/c`, `..` traversal, NUL/control characters, symlink escapes outside the workspace root, and writes into `.git/`.
   - Subprocesses (`command_run`) MUST inject `TMPDIR`, `TEMP`, `TMP` strictly inside the app's `data/tmp` (or `/var/tmp`) — never `C:`.
5. **Runtime Manifest (`rocko-app.json`):**
   - `"schema_version": 1`, `"app_id": "rocko-code-ide"`, `"name": "Rocko Code IDE"`, `"version": "0.1.0"`, `"tier": 2`, `"uses_rocko_components": []`, `"isolate_from_shared": false`, `"python": {"version": "3.14.7", "entrypoint": "src/main.py", "requirements": [], "allow_source_builds": false}`, `"permissions": ["data.read", "data.write", "workspace.read", "workspace.write"]`, `"resources": {"gpu": false, "min_vram_mb": 0, "max_timeout_seconds": 600}`.
   - Zero extra third-party pip dependencies required for Stage 1 (pure Python 3.14 stdlib + OS `git` / `rg` / `ruff` / `python` / `node` detected dynamically!).
   - Closed schemas (`"additionalProperties": false`) on ALL 14 tools, respecting `rocko_apps_contracts.py` schema bounds (shallow, bounded lengths/items).
6. **14 Typed Tools:**
   1. `workspace_list` — list saved workspaces, active workspace, recent files, and allowed roots.
   2. `workspace_open` — register/validate and activate a workspace directory (with optional `name`, rejects unsafe paths/symlinks).
   3. `tree_list` — bounded directory listing (`rel_path`, `depth`, `limit`, `include_hidden`) skipping `.git`, `node_modules`, `.venv`, `__pycache__`, `.pytest_cache`.
   4. `file_read` — read UTF-8 text file (`rel_path`, optional `start_line`, `end_line`), returning `content`, `content_sha256`, `line_count`, `size_bytes`, `language`, `truncated`; also updates open tabs & co-drive log.
   5. `file_write` — atomic create/overwrite UTF-8 file (`rel_path`, `content`, optional `expected_sha256`, `create_parents`), recording unified diff & actor in SQLite co-drive log.
   6. `file_patch` — surgical exact-target (`target` + `replacement`, `occurrence` / `replace_all`) OR 1-indexed line-range (`start_line`, `end_line`, `replacement`) patch requiring `expected_sha256` (fail-closed `409` on mismatch!), atomic write + unified diff recorded in SQLite.
   7. `file_manage` — `action` in `["create_file", "create_dir", "rename", "delete"]` safely scoped inside workspace root (refuses `.git` and root deletion).
   8. `code_search` — bounded literal or regex search (`query`, `regex`, `case_sensitive`, `glob`, `max_results`, `rel_path`) using `rg` if installed or fast pure-Python fallback, returning `file`, `line`, `col`, `preview`.
   9. `git_status` — branch name, ahead/behind, staged/unstaged/untracked files, recent commits (`log_limit`), and optional file diff (`rel_path`, `staged`).
   10. `git_action` — bounded local-only Git operations (`action` in `["stage", "unstage", "diff_file", "discard_file"]`, `paths`) — NEVER pushes, force-resets, or mutates remotes.
   11. `diagnostics_check` — syntax & lint checker for `rel_path` or changed Python/JSON/JS files (`ast.parse`, `json.loads`, optional `ruff check --output-format json`, `node --check`), returning structured `[{file, line, col, severity, code, message}]`.
   12. `command_run` — bounded command runner inside the active workspace (`preset` in `["pytest", "unittest", "ruff", "node_test", "git_log", "python_check", "custom_safe"]`, optional `args` array — NEVER `shell=True`!, strict allow-listed executables `python`, `python3`, `pytest`, `ruff`, `node`, `npm`, `git`, `cargo`, `go`, `rustc`, bounded `timeout_seconds` ≤ 120, bounded stdout/stderr capture).
   13. `ide_session_state` — get or update live shared IDE state (`action` in `["get", "focus_tab", "close_tab", "set_cursor", "clear_activity"]`, `expected_revision` guarded) returning active workspace, open tabs, cursor, recent diffs, and co-drive timeline.
   14. `vscode_server_status` — Stage 2 optional Power Pack status for MIT `microsoft/vscode` (`openvscode-server` + Open VSX Registry) under `data/openvscode/` on `E:` (detects installed binary/Node.js, explains zero-bloat opt-in setup & why Canvas iframe stays sandboxed, NEVER auto-downloads silently).
7. **Agent Skill Package (`docs/SKILL.md`):**
   - Clear, concise operational skill teaching any orchestrator/worker role how to use `rocko-code-ide` effectively (`workspace_open` → `tree_list`/`code_search` → `file_read` → `file_patch` with `expected_sha256` → `diagnostics_check` → `command_run` → `git_status`) and how to record distilled lessons.
8. **Offline Test Suite & Quality Gates:**
   - Pure stdlib `unittest.TestCase` in `tests/test_rocko_code_ide.py` (ZERO `pytest` import, runs via BOTH `python -m unittest discover -s rocko-code-ide/tests -v` AND `pytest`).
   - Must test: manifest contract & schema bounds, path containment (rejects `C:`, `..`, symlink escapes, `.git` writes), `file_read` / `file_write` / `file_patch` + `expected_sha256` 409 conflicts, `file_manage`, `code_search`, `git_status` + `git_action` in a temp git repo, `diagnostics_check` (valid & broken Python/JSON), `command_run` (allow-list enforcement, rejects disallowed commands / shell injection, pins `TMPDIR`), `ide_session_state` revision conflicts, `vscode_server_status`, and UI static contract (bridge sends `arguments`, no `innerHTML`, no `eval`, no external URLs, all UI tool invocations exist in `rocko-app.json`, `replaceChildren` filters nulls).
   - Clean MIT `LICENSE`, polished `README.md`, zero AI `Co-Authored-By:` trailers anywhere.
