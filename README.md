<div align="center">
  <a href="https://agentrocko.com/">
    <img src="docs/assets/hero.png" alt="Rocko Code IDE — Official Agent Rocko App" width="100%" />
  </a>

  <h1>Rocko Code IDE</h1>

  <p><strong>VS Code-inspired co-driven codebase workbench for humans and Agent Rocko orchestrators, sub-orchestrators, workers, and reviewers — with live diffing, optimistic SHA-256 locking, local Git, diagnostics, allow-listed test running, and optional Stage 2 MIT OpenVSCode Server status.</strong></p>

  <p>
    <a href="https://github.com/aivrar/rocko-code-ide/releases/latest"><img src="https://img.shields.io/github/v/release/aivrar/rocko-code-ide?style=flat-square&color=3159ff" alt="Latest Release" /></a>
    <a href="https://github.com/aivrar/AgentRocko"><img src="https://img.shields.io/badge/Agent%20Rocko-App%20v1.5-3159ff?style=flat-square" alt="Agent Rocko App" /></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-22c55e?style=flat-square" alt="MIT License" /></a>
    <a href="https://github.com/aivrar/rocko-code-ide/wiki"><img src="https://img.shields.io/badge/docs-Wiki-0ea5e9?style=flat-square" alt="App Wiki" /></a>
  </p>

  <p>
    <a href="https://github.com/aivrar/AgentRocko"><strong>Agent Rocko Hub</strong></a> ·
    <a href="https://agentrocko.com/"><strong>Website</strong></a> ·
    <a href="https://agentrocko.com/manual/"><strong>User Manual</strong></a> ·
    <a href="https://github.com/aivrar/rocko-code-ide/wiki"><strong>App Wiki</strong></a> ·
    <a href="https://github.com/aivrar/rocko-code-ide/releases"><strong>Releases (<code>v0.1.6</code>)</strong></a> ·
    <a href="https://agentrocko.com/projects/#rocko-apps"><strong>All 22 Rocko Apps</strong></a>
  </p>
</div>

---

## What It Does

**Rocko Code IDE** (`v0.1.6`) is an MIT-licensed Tier 2 [**Agent Rocko**](https://github.com/aivrar/AgentRocko) app providing a VS Code Dark+-inspired, co-driven codebase workspace inside Agent Rocko's sandboxed Canvas — backed by pure Python 3.14 stdlib tools (`requirements: []`), isolated SQLite co-drive state (`data/ide.sqlite3`), strict portable-storage containment, and an optional Stage 2 status probe for MIT `openvscode-server` + Open VSX on portable storage (`E:`).

- **Strict Canvas Sandbox & CSP Compliance (Stage 1):** Self-contained static HTML/CSS/ES modules (`ui/`) with zero `innerHTML`, zero `eval`/`new Function`, zero external URLs, and zero `fetch` calls — communicating solely via `rocko-app-bridge` v1 `postMessage`.
- **Live Human + Agent Co-Driving:** Humans and agents of every level (Master Rocko, sub-orchestrators, workers, reviewers) drive the exact same 14 typed tools, disk workspace, and SQLite session store (`data/ide.sqlite3`), syncing open tabs, live unified/split diffs, cursor positions, and actor-badged timelines.
- **Optimistic Concurrency Everywhere:** `file_write` (optional `expected_sha256`), `file_patch` (required `expected_sha256`), and `ide_session_state` (`expected_revision`) fail closed with HTTP-style `409` conflict errors returning `current_sha256` / `current_revision` and diff previews — never clobbering unsaved human or agent edits.
- **Strict Portable Storage & Containment:** Permits workspaces only under explicitly authorized project roots (`/var/lib/agent-rocko/workspaces` by default, or `ROCKO_IDE_ALLOWED_ROOTS`), unconditionally blocking Agent Rocko Core source (`AgentRocko`), `/var/lib/agent-rocko/apps`, secrets/credentials/state directories, `C:`, `/mnt/c`, `..` traversal, control characters, symlink escapes, and `.git/` writes. Pins `TMPDIR`/`TEMP`/`TMP` strictly off `C:` and sets `PYTHONDONTWRITEBYTECODE=1`.
- **Zero Extra Python Dependencies:** Pure Python 3.14 stdlib backend (`requirements: []`, `isolate_from_shared: true`) that automatically detects installed OS tools (`git`, `rg`, `ruff`, `node`).

## Install in Agent Rocko

1. Download or launch [**Agent Rocko**](https://github.com/aivrar/AgentRocko/releases/latest) ([agentrocko.com](https://agentrocko.com/)).
2. Open **Apps → Discover**, search `rocko-code-ide` (or `topic:agent-rocko-app`), and click **Install**.
3. Click **Open in Canvas** to open a workspace, edit files, inspect live diffs, run bounded tests, and co-drive codebases alongside Master Rocko or any worker role.

## 14 Typed Agent & UI Tools

| Tool | Purpose |
| --- | --- |
| `workspace_list` | List saved workspaces, active workspace, recent files, and allowed roots |
| `workspace_open` | Validate and activate a workspace directory inside allowed roots |
| `tree_list` | Bounded tree listing skipping `.git`, `node_modules`, `.venv`, `__pycache__`, `.pytest_cache` |
| `file_read` | Read UTF-8 text file with full-file `content_sha256`, optional line slicing; updates shared tabs, activity, and revision |
| `file_write` | Atomic UTF-8 create/overwrite with optional `expected_sha256` (`409` on conflict) |
| `file_patch` | Surgical exact-target or 1-indexed line-range patch requiring `expected_sha256` |
| `file_manage` | Scoped `create_file`, `create_dir`, `rename` (`new_path`), and `delete` |
| `code_search` | Bounded literal/regex search using `rg` if installed or fast Python fallback |
| `git_status` | Branch, ahead/behind, staged/unstaged/untracked lists, recent commits, and optional diff |
| `git_action` | Bounded local-only Git ops (`stage`, `unstage`, `diff_file`, `discard_file`) |
| `diagnostics_check` | Python AST, JSON, optional Ruff, and optional Node syntax diagnostics |
| `command_run` | Allow-listed, `shell=False` command runner (`unittest`, `pytest`, `ruff`, `node_test`, `git_log`, `python_check`, `custom_safe`) with timeout <= 120s and pinned `TMPDIR` |
| `ide_session_state` | Read or mutate (`focus_tab`, `close_tab`, `set_cursor`, `clear_activity`) shared session state |
| `vscode_server_status` | Read-only Stage 2 MIT OpenVSCode Server + Open VSX status probe (zero auto-download) |

See [`docs/SKILL.md`](docs/SKILL.md) for the complete operational playbook used by Master Rocko, sub-orchestrators, workers, and reviewers.

## Project Structure

```text
rocko-code-ide/
├── rocko-app.json            # Tier 2 manifest & closed JSON schemas for all 14 tools
├── LICENSE                   # MIT License
├── README.md                 # Project overview & reference
├── DESIGN_BRIEF.md           # Specification & architecture brief
├── docs/
│   ├── SKILL.md              # Operational skill for orchestrators, workers & reviewers
│   └── assets/hero.png       # 1280×640 cohesive hero banner
├── src/
│   ├── main.py               # Entrypoint (3-arg host invoke + stdio/CLI dispatcher + 40 KiB budget)
│   ├── tools.py              # 14 typed tool handlers & input validation
│   ├── workspace.py          # Path containment, atomic writes, SHA-256 & diff utilities
│   ├── store.py              # Isolated SQLite co-drive store (data/ide.sqlite3, read-only safe)
│   └── runner.py             # Safe allow-listed runner, search, Git bridge, diagnostics, Stage 2 probe
├── ui/
│   ├── index.html            # VS Code Dark+ workbench markup
│   ├── styles.css            # Dark+ workbench styling
│   ├── bridge.js             # rocko-app-bridge v1 postMessage client
│   ├── highlighter.js        # Syntax highlighter & unified/split diff utilities
│   └── app.js                # Workbench controller & co-drive sync loop
└── tests/
    └── test_rocko_code_ide.py # Pure stdlib unittest suite (also pytest-compatible)
```

## Offline Tests

Run the pure-stdlib test suite (zero third-party test runner required):

```bash
python -m unittest discover -s tests -v
```

The suite is also compatible with `pytest`:

```bash
pytest tests/test_rocko_code_ide.py -v
```

## Stage 2 Optional Power Pack

Stage 1 delivers a complete, zero-bloat Canvas IDE. If you optionally want full MIT `microsoft/vscode` (`openvscode-server`) with Open VSX extensions, install it manually under `data/openvscode/` on portable storage (`E:`). Use `vscode_server_status` to check detection and setup guidance; `rocko-code-ide` never auto-downloads binaries or writes to `C:`.

---

## Part of the Agent Rocko Ecosystem

This app is built for [**Agent Rocko**](https://github.com/aivrar/AgentRocko) — an open-source, MIT-licensed local-first multi-agent AI desktop workspace for Windows and Linux. Browse all 22 official apps in [**Rocko App Manager**](https://github.com/aivrar/rocko-app-manager) or install directly from **Apps → Discover** (`topic:agent-rocko-app`) and **Work → Role Packs** (`topic:agent-rocko-skill`).

> **Explore more:** [agentrocko.com](https://agentrocko.com/) · [User Manual](https://agentrocko.com/manual/) · [All Projects](https://agentrocko.com/projects/) · [Rocko Apps Guide](https://github.com/aivrar/AgentRocko/wiki/Rocko-Apps) · [Role & Skill Packs Guide](https://github.com/aivrar/AgentRocko/wiki/Role-and-Skill-Packs)

## License

MIT — see [LICENSE](LICENSE).
