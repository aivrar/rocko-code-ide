# Rocko Code IDE — Agent Co-Drive Skill (`rocko-code-ide`)

This operational skill teaches any Agent Rocko role (Master Rocko, sub-orchestrators, workers, and reviewers) how to co-drive **`rocko-code-ide`** cleanly alongside a human developer in the Canvas UI.

## Core Rule: Drive via Typed Tools, Never UI Clicks

Both the human's Canvas UI and every agent role operate on the same disk workspace and shared SQLite session store (`data/ide.sqlite3`). Different tools have different side effects on disk and shared session state (open tabs, recent files, recent diffs, activity log, and session `revision`); choose tools according to the effect matrix below rather than assuming every call mutates or avoids mutating shared state.

Always pass an informative `actor` string (for example `"master-rocko"`, `"backend-worker"`, `"reviewer"`) so the human sees who performed each logged operation.

## Actual Tool Side Effects (Disk vs. Shared Session)

| Tool | Disk / Git Effect | Tabs & Recent Files | Recent Diffs | Activity Log | Bumps `revision` |
| --- | --- | --- | --- | --- | --- |
| `workspace_list` | None | None | None | None | No |
| `tree_list` | None | None | None | None | No |
| `git_status` | None | None | None | None | No |
| `ide_session_state` (`action: "get"`) | None | None | None | None | No |
| `vscode_server_status` | None | None | None | None | No |
| `symbol_outline` | None | None | None | None | No |
| `refactor_preview` | None | None | None | None | No |
| `code_search` | None | None | None | Appends entry | No |
| `diagnostics_check` | None | None | None | Appends entry | No |
| `git_action` (`action: "diff_file"`) | None | None | None | Appends entry (with diff) | No |
| `file_read` | None | Opens/focuses tab & updates recent files | None | Appends entry | **Yes** |
| `workspace_open` | None | Activates workspace (restores workspace-scoped `active_tab`) | None | Appends entry | **Yes** |
| `file_write` | Writes/creates file | Opens/focuses tab & updates recent files | Appends diff | Appends entry | **Yes** |
| `file_patch` | Patches file | Opens/focuses tab & updates recent files | Appends diff | Appends entry | **Yes** |
| `file_manage` | Creates/renames/deletes | Remaps on `rename`, removes on `delete` | None | Appends entry | **Yes** |
| `git_action` (`stage`/`unstage`/`discard_file`) | Mutates local Git state | None | None | Appends entry | **Yes** |
| `command_run` | Runs allow-listed command | None | None | Appends entry | **Yes** |
| `ide_session_state` (`focus_tab`/`close_tab`/`set_cursor`/`clear_activity`) | None | Updates tabs/cursor (`clear_activity` clears activity & diffs) | Cleared on `clear_activity` | Cleared on `clear_activity` | **Yes** |

## Recommended Co-Drive Workflow

1. **Discover or Activate a Workspace**
   - Call `workspace_list` to inspect `active_workspace`, saved workspaces, and `allowed_roots`.
   - Call `workspace_open` with `{"path": "<absolute_path>", "name": "<optional_label>", "actor": "<role>"}` when switching projects.
   - Only roots under `/var/lib/agent-rocko` (excluding protected secret/auth internals) or `/mnt/e/` are permitted. Never target `C:` or `/mnt/c`.

2. **Map the Codebase & Locate Targets**
   - Call `tree_list` (`rel_path`, `depth`, `limit`, `include_hidden`) to survey directories without descending into `.git`, `node_modules`, `.venv`, `__pycache__`, or `.pytest_cache`.
   - Call `code_search` (`query`, `regex`, `case_sensitive`, `glob`, `rel_path`, `max_results`) to jump straight to definitions, call sites, or error strings.
   - Call `symbol_outline` (`rel_path`, optional `kinds`, `max_symbols`) to inspect classes, functions, async functions, methods, interfaces, exports, CSS rules, and JSON keys with exact `line`/`end_line` ranges without opening tabs or bumping `revision`.
   - Call `refactor_preview` (`query`, `replacement`, optional `regex`, `case_sensitive`, `whole_word`, `glob`, `rel_path`, `max_files`, `max_diff_chars`) to safely plan multi-file search-and-replace edits with bounded unified diff previews and per-file `content_sha256` before calling `file_patch`. It **never** writes to disk or mutates session state.

3. **Read Before Editing (Capture `content_sha256`)**
   - Call `file_read` (`rel_path`, optional `start_line` / `end_line`, `actor`).
   - Record the returned `content_sha256` (always hashed over the full file on disk).
   - Note that `file_read` does not change files on disk, **but it does mutate shared session state**: it opens/focuses the file's tab in the workspace, updates `recent_files`, logs a `file_read` activity entry, and increments `revision`.

4. **Edit Surgically with Optimistic Concurrency**
   - **Preferred for existing files:** Call `file_patch` with `expected_sha256`:
     - Exact-target mode: `{"rel_path": "...", "expected_sha256": "...", "target": "...", "replacement": "...", "actor": "..."}` (use `occurrence` or `replace_all: true` if multiple matches exist).
     - Line-range mode: `{"rel_path": "...", "expected_sha256": "...", "start_line": 10, "end_line": 14, "replacement": "...", "actor": "..."}`.
   - **For new files or deliberate full rewrites:** Call `file_write` (`rel_path`, `content`, `expected_sha256`, `create_parents`, `actor`).
   - **For structural file operations:** Call `file_manage` with `action` in `["create_file", "create_dir", "rename", "delete"]` (using `new_path` for `rename`). Direct writes to `.git/` are always refused.
   - **Handling `409 file.conflict`:** Never blindly overwrite. Re-read the file with `file_read`, inspect the returned `current_sha256` and `diff_preview` (the human or another worker may have edited it), merge your change, and re-apply `file_patch` with the fresh hash.

5. **Verify Before Handing Back**
   - Call `diagnostics_check` (single `rel_path` or omitted for changed/workspace files) to verify zero Python AST, JSON, Ruff, or Node syntax errors.
   - Call `command_run` with a bounded preset (`"unittest"`, `"pytest"`, `"ruff"`, `"python_check"`, `"node_test"`, `"git_log"`, or `"custom_safe"` with an allow-listed executable). Never attempt shell metacharacters or unapproved binaries; `TMPDIR`/`TEMP`/`TMP` are pinned off `C:` automatically.
   - Call `git_status` (with optional `rel_path` and `staged`) to inspect branch state, diffs, and recent commits.
   - Use `git_action` (`"stage"`, `"unstage"`, `"diff_file"`, `"discard_file"`) only for bounded local operations; `rocko-code-ide` never pushes or mutates remotes.

6. **Sync Shared IDE Session State**
   - Call `ide_session_state` with `{"action": "get"}` to inspect `revision`, `open_tabs`, `active_tab`, `cursor`, `recent_diffs`, and `activity`.
   - For mutations (`focus_tab`, `close_tab`, `set_cursor`, `clear_activity`), supply `expected_revision`. On `409 revision.conflict`, refresh with `action: "get"` using the returned `current_revision` and retry once.

7. **Stage 2 Power Pack Awareness**
   - Call `vscode_server_status` to check whether optional MIT `openvscode-server` + Open VSX is installed on portable storage (`E:`). It is read-only and never auto-downloads.

## Role-Specific Guidance

- **Orchestrators:** Open the target workspace (`workspace_open`), inspect `git_status` and `tree_list` without touching tabs or `revision`, delegate scoped file groups to workers, and monitor progress through `ide_session_state` (`action: "get"` for `recent_diffs` and `activity`).
- **Workers:** Scope reads and patches strictly to assigned files, always pass `expected_sha256` on `file_patch`, remember that `file_read`/`file_write`/`file_patch`/`file_manage` bump `revision` (so refresh via `ide_session_state` `action: "get"` before any `expected_revision`-guarded session mutation), and finish with `diagnostics_check` + `command_run`.
- **Reviewers:**
  - **Strictly read-only (no disk or session mutations):** `workspace_list`, `tree_list`, `git_status` (including `rel_path` / `staged` diffs), `ide_session_state` (`action: "get"`), `vscode_server_status`, `symbol_outline`, and `refactor_preview`.
  - **Disk read-only, appends to `activity` only (no tab, diff, or `revision` change):** `code_search`, `diagnostics_check`, and `git_action` (`action: "diff_file"`).
  - **Disk read-only, mutates shared session (`open_tabs`, `active_tab`, `recent_files`, `activity`, `revision`):** `file_read`. Prefer `git_status` / `ide_session_state` (`action: "get"`) when you only need diffs or session state; call `file_read` (with `actor: "reviewer"`) when you need full file contents, keeping in mind it focuses that tab and increments `revision`.

## Recording Distilled Engineering Lessons

After resolving a non-trivial bug, schema mismatch, concurrency edge case, or environment setup inside `rocko-code-ide`, record one concise, reusable lesson in your agent memory / shared engineering notes:
- **Context:** Which app, tool, or contract rule triggered the issue.
- **Root Cause:** The concrete technical cause observed in tests or receipts.
- **Preventive Rule:** The exact check or invariant to apply on future builds (for example: verify `app.invoke` sends `"arguments"`, close SQLite handles in `try/finally`, enforce `additionalProperties: false` on all tool schemas, and test with stdlib `unittest`).
