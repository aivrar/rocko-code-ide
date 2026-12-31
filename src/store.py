"""Isolated SQLite session and co-drive state store for Rocko Code IDE.

Every sqlite3.Connection is explicitly closed in a try/finally block so that
zero ResourceWarnings are emitted under strict unittest / pytest warning checks.
"""

from __future__ import annotations

import hashlib
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

try:
    from .workspace import IdeError
except ImportError:
    from workspace import IdeError

MAX_ACTIVITY_ROWS = 200
MAX_DIFF_ROWS = 100
MAX_RECENT_FILES = 30
MAX_STORED_DIFF_CHARS = 32768

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workspaces (
    workspace_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    path TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL,
    last_opened_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS open_tabs (
    workspace_id TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    content_sha256 TEXT NOT NULL DEFAULT '',
    cursor_line INTEGER NOT NULL DEFAULT 1,
    cursor_col INTEGER NOT NULL DEFAULT 1,
    last_actor TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL,
    PRIMARY KEY (workspace_id, rel_path)
);

CREATE TABLE IF NOT EXISTS recent_files (
    workspace_id TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    last_opened_at REAL NOT NULL,
    PRIMARY KEY (workspace_id, rel_path)
);

CREATE TABLE IF NOT EXISTS recent_diffs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    diff TEXT NOT NULL,
    ts REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS activity (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    rel_path TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL,
    diff TEXT NOT NULL DEFAULT '',
    ts REAL NOT NULL
);
"""


def _workspace_id_for(path: str) -> str:
    return "ws_" + hashlib.sha256(path.encode("utf-8")).hexdigest()[:12]


def _remap_rel_path(path: str, old_prefix: str, new_prefix: str) -> str | None:
    """Remap an exact path or literal descendant path from old_prefix to new_prefix."""
    if not path:
        return None
    if path == old_prefix:
        return new_prefix
    prefix_slash = f"{old_prefix}/"
    if path.startswith(prefix_slash):
        return f"{new_prefix}/{path[len(prefix_slash):]}"
    return None


class IdeStore:
    """Persistent SQLite store for workspaces, open tabs, diffs, and co-drive activity."""

    def __init__(self, data_dir: Path, *, read_only: bool = False) -> None:
        self.data_dir = Path(data_dir)
        self.read_only = bool(read_only)
        self.db_path = self.data_dir / "ide.sqlite3"
        if not self.read_only:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            self._init_db()

    @contextmanager
    def _connect(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        if write and self.read_only:
            raise IdeError("store.read_only", "IDE state store is read-only for this call.", status=403)
        database = str(self.db_path)
        if self.read_only:
            database = self.db_path.absolute().as_uri() + "?mode=ro"
            # Avoid creating WAL/SHM files on a checkpointed database. With an
            # active writer SQLite must consult its WAL for the latest state.
            if not self.db_path.with_name(self.db_path.name + "-wal").exists():
                database += "&immutable=1"
        conn = sqlite3.connect(database, uri=self.read_only, timeout=15.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            if self.read_only:
                conn.execute("PRAGMA query_only=ON")
            else:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("PRAGMA foreign_keys=ON")
            if write:
                conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                if write:
                    conn.execute("COMMIT")
            except BaseException:
                if write and conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect(write=True) as conn:
            for stmt in SCHEMA_SQL.strip().split(";"):
                sql = stmt.strip()
                if sql:
                    conn.execute(sql)
            conn.execute(
                "INSERT OR IGNORE INTO meta (key, value) VALUES ('revision', '0')"
            )
            conn.execute(
                "INSERT OR IGNORE INTO meta (key, value) VALUES ('active_workspace_id', '')"
            )
            conn.execute(
                "INSERT OR IGNORE INTO meta (key, value) VALUES ('active_tab', '')"
            )
            active_id = self._get_meta(conn, "active_workspace_id", "")
            if active_id:
                scoped_key = self._active_tab_key(active_id)
                existing = conn.execute(
                    "SELECT 1 FROM meta WHERE key = ?", (scoped_key,)
                ).fetchone()
                if existing is None:
                    self._set_meta(conn, scoped_key, self._get_meta(conn, "active_tab", ""))

    @staticmethod
    def _active_tab_key(workspace_id: str) -> str:
        return f"active_tab:{workspace_id}"

    @classmethod
    def _get_active_tab(cls, conn: sqlite3.Connection, workspace_id: str) -> str:
        if not workspace_id:
            return ""
        return cls._get_meta(conn, cls._active_tab_key(workspace_id), "")

    @classmethod
    def _set_active_tab(
        cls, conn: sqlite3.Connection, workspace_id: str, rel_path: str
    ) -> None:
        if not workspace_id:
            return
        cls._set_meta(conn, cls._active_tab_key(workspace_id), rel_path)
        if cls._get_meta(conn, "active_workspace_id", "") == workspace_id:
            cls._set_meta(conn, "active_tab", rel_path)

    @staticmethod
    def _get_meta(conn: sqlite3.Connection, key: str, default: str = "") -> str:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row is not None else default

    @staticmethod
    def _set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    @classmethod
    def _get_revision(cls, conn: sqlite3.Connection) -> int:
        return int(cls._get_meta(conn, "revision", "0"))

    @classmethod
    def _bump_revision(cls, conn: sqlite3.Connection) -> int:
        next_rev = cls._get_revision(conn) + 1
        cls._set_meta(conn, "revision", str(next_rev))
        return next_rev

    @staticmethod
    def _check_expected_revision(
        conn: sqlite3.Connection, expected_revision: int | None
    ) -> int:
        current = IdeStore._get_revision(conn)
        if expected_revision is not None and expected_revision != current:
            raise IdeError(
                "revision.conflict",
                f"Session revision conflict: expected {expected_revision}, current is {current}.",
                status=409,
                current_revision=current,
            )
        return current

    @staticmethod
    def _format_workspace(row: sqlite3.Row, active_id: str) -> dict:
        return {
            "workspace_id": str(row["workspace_id"]),
            "name": str(row["name"]),
            "path": str(row["path"]),
            "active": str(row["workspace_id"]) == active_id,
            "last_opened_at": float(row["last_opened_at"]),
        }

    def list_workspaces(self) -> tuple[list[dict], dict | None, list[str], int]:
        if self.read_only and not self.db_path.is_file():
            return [], None, [], 0
        with self._connect(write=False) as conn:
            active_id = self._get_meta(conn, "active_workspace_id", "")
            revision = self._get_revision(conn)
            rows = conn.execute(
                "SELECT workspace_id, name, path, last_opened_at "
                "FROM workspaces ORDER BY last_opened_at DESC"
            ).fetchall()
            workspaces = [self._format_workspace(r, active_id) for r in rows]
            active_ws = next((w for w in workspaces if w["active"]), None)

            recent_files: list[str] = []
            if active_id:
                rf_rows = conn.execute(
                    "SELECT rel_path FROM recent_files "
                    "WHERE workspace_id = ? ORDER BY last_opened_at DESC LIMIT ?",
                    (active_id, MAX_RECENT_FILES),
                ).fetchall()
                recent_files = [str(r["rel_path"]) for r in rf_rows]
            return workspaces, active_ws, recent_files, revision

    def get_active_workspace(self) -> dict | None:
        if self.read_only and not self.db_path.is_file():
            return None
        with self._connect(write=False) as conn:
            active_id = self._get_meta(conn, "active_workspace_id", "")
            if not active_id:
                return None
            row = conn.execute(
                "SELECT workspace_id, name, path, last_opened_at "
                "FROM workspaces WHERE workspace_id = ?",
                (active_id,),
            ).fetchone()
            if row is None:
                return None
            return self._format_workspace(row, active_id)

    def open_workspace(
        self, resolved_path: Path, name: str | None = None, actor: str = "agent"
    ) -> tuple[dict, int]:
        path_str = str(resolved_path)
        ws_id = _workspace_id_for(path_str)
        display_name = (name or "").strip() or resolved_path.name or path_str
        now = time.time()

        with self._connect(write=True) as conn:
            existing = conn.execute(
                "SELECT workspace_id, name FROM workspaces WHERE workspace_id = ?",
                (ws_id,),
            ).fetchone()
            if existing is None:
                conn.execute(
                    "INSERT INTO workspaces (workspace_id, name, path, created_at, last_opened_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (ws_id, display_name, path_str, now, now),
                )
            else:
                final_name = (name or "").strip() or str(existing["name"])
                conn.execute(
                    "UPDATE workspaces SET name = ?, last_opened_at = ? WHERE workspace_id = ?",
                    (final_name, now, ws_id),
                )
                display_name = final_name

            self._set_meta(conn, "active_workspace_id", ws_id)
            self._set_meta(conn, "active_tab", self._get_active_tab(conn, ws_id))

            self._insert_activity(
                conn,
                workspace_id=ws_id,
                actor=actor,
                action="workspace_open",
                rel_path="",
                summary=f"Opened workspace {display_name}",
                diff="",
                ts=now,
            )
            revision = self._bump_revision(conn)

            ws = {
                "workspace_id": ws_id,
                "name": display_name,
                "path": path_str,
                "active": True,
                "last_opened_at": now,
            }
            return ws, revision

    @staticmethod
    def _insert_activity(
        conn: sqlite3.Connection,
        *,
        workspace_id: str,
        actor: str,
        action: str,
        rel_path: str,
        summary: str,
        diff: str,
        ts: float,
    ) -> None:
        trimmed_diff = diff[:MAX_STORED_DIFF_CHARS] if diff else ""
        conn.execute(
            "INSERT INTO activity (workspace_id, actor, action, rel_path, summary, diff, ts) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (workspace_id, actor, action, rel_path, summary[:400], trimmed_diff, ts),
        )
        conn.execute(
            "DELETE FROM activity WHERE workspace_id = ? AND id NOT IN ("
            "  SELECT id FROM activity WHERE workspace_id = ? ORDER BY id DESC LIMIT ?"
            ")",
            (workspace_id, workspace_id, MAX_ACTIVITY_ROWS),
        )

    @staticmethod
    def _upsert_tab_and_recent(
        conn: sqlite3.Connection,
        *,
        workspace_id: str,
        rel_path: str,
        content_sha256: str,
        actor: str,
        ts: float,
        set_active: bool = True,
    ) -> None:
        conn.execute(
            "INSERT INTO open_tabs (workspace_id, rel_path, content_sha256, cursor_line, cursor_col, last_actor, updated_at) "
            "VALUES (?, ?, ?, 1, 1, ?, ?) "
            "ON CONFLICT(workspace_id, rel_path) DO UPDATE SET "
            "  content_sha256 = CASE WHEN excluded.content_sha256 != '' THEN excluded.content_sha256 ELSE open_tabs.content_sha256 END, "
            "  last_actor = excluded.last_actor, "
            "  updated_at = excluded.updated_at",
            (workspace_id, rel_path, content_sha256, actor, ts),
        )
        conn.execute(
            "INSERT INTO recent_files (workspace_id, rel_path, last_opened_at) "
            "VALUES (?, ?, ?) "
            "ON CONFLICT(workspace_id, rel_path) DO UPDATE SET last_opened_at = excluded.last_opened_at",
            (workspace_id, rel_path, ts),
        )
        conn.execute(
            "DELETE FROM recent_files WHERE workspace_id = ? AND rel_path NOT IN ("
            "  SELECT rel_path FROM recent_files WHERE workspace_id = ? ORDER BY last_opened_at DESC LIMIT ?"
            ")",
            (workspace_id, workspace_id, MAX_RECENT_FILES),
        )
        if set_active:
            IdeStore._set_active_tab(conn, workspace_id, rel_path)

    def record_file_read(
        self,
        *,
        workspace_id: str,
        rel_path: str,
        content_sha256: str,
        actor: str,
    ) -> int:
        now = time.time()
        with self._connect(write=True) as conn:
            self._upsert_tab_and_recent(
                conn,
                workspace_id=workspace_id,
                rel_path=rel_path,
                content_sha256=content_sha256,
                actor=actor,
                ts=now,
                set_active=True,
            )
            self._insert_activity(
                conn,
                workspace_id=workspace_id,
                actor=actor,
                action="file_read",
                rel_path=rel_path,
                summary=f"Read {rel_path}",
                diff="",
                ts=now,
            )
            return self._bump_revision(conn)

    def record_file_mutation(
        self,
        *,
        workspace_id: str,
        rel_path: str,
        content_sha256: str,
        actor: str,
        action: str,
        summary: str,
        diff: str,
    ) -> int:
        now = time.time()
        trimmed_diff = diff[:MAX_STORED_DIFF_CHARS] if diff else ""
        with self._connect(write=True) as conn:
            self._upsert_tab_and_recent(
                conn,
                workspace_id=workspace_id,
                rel_path=rel_path,
                content_sha256=content_sha256,
                actor=actor,
                ts=now,
                set_active=True,
            )
            if trimmed_diff:
                conn.execute(
                    "INSERT INTO recent_diffs (workspace_id, rel_path, actor, action, content_sha256, diff, ts) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (workspace_id, rel_path, actor, action, content_sha256, trimmed_diff, now),
                )
                conn.execute(
                    "DELETE FROM recent_diffs WHERE workspace_id = ? AND id NOT IN ("
                    "  SELECT id FROM recent_diffs WHERE workspace_id = ? ORDER BY id DESC LIMIT ?"
                    ")",
                    (workspace_id, workspace_id, MAX_DIFF_ROWS),
                )
            self._insert_activity(
                conn,
                workspace_id=workspace_id,
                actor=actor,
                action=action,
                rel_path=rel_path,
                summary=summary,
                diff=trimmed_diff,
                ts=now,
            )
            return self._bump_revision(conn)

    def record_file_manage(
        self,
        *,
        workspace_id: str,
        action: str,
        rel_path: str,
        new_path: str | None,
        actor: str,
    ) -> int:
        now = time.time()
        norm_rel = rel_path.rstrip("/")
        norm_new = new_path.rstrip("/") if new_path else None
        prefix = f"{norm_rel}/"
        prefix_len = len(prefix)

        with self._connect(write=True) as conn:
            active_tab = self._get_active_tab(conn, workspace_id)
            if action == "rename" and norm_new:
                tab_rows = conn.execute(
                    "SELECT rel_path, content_sha256, cursor_line, cursor_col "
                    "FROM open_tabs "
                    "WHERE workspace_id = ? AND (rel_path = ? OR substr(rel_path, 1, ?) = ?) "
                    "ORDER BY updated_at ASC",
                    (workspace_id, norm_rel, prefix_len, prefix),
                ).fetchall()
                if tab_rows:
                    remapped_tabs = []
                    for row in tab_rows:
                        remapped = _remap_rel_path(str(row["rel_path"]), norm_rel, norm_new)
                        if remapped is not None:
                            remapped_tabs.append(
                                (
                                    workspace_id,
                                    remapped,
                                    str(row["content_sha256"]),
                                    int(row["cursor_line"]),
                                    int(row["cursor_col"]),
                                    actor,
                                    now,
                                )
                            )
                    conn.execute(
                        "DELETE FROM open_tabs "
                        "WHERE workspace_id = ? AND (rel_path = ? OR substr(rel_path, 1, ?) = ?)",
                        (workspace_id, norm_rel, prefix_len, prefix),
                    )
                    conn.executemany(
                        "INSERT INTO open_tabs "
                        "(workspace_id, rel_path, content_sha256, cursor_line, cursor_col, last_actor, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?) "
                        "ON CONFLICT(workspace_id, rel_path) DO UPDATE SET "
                        "  content_sha256 = excluded.content_sha256, "
                        "  cursor_line = excluded.cursor_line, "
                        "  cursor_col = excluded.cursor_col, "
                        "  last_actor = excluded.last_actor, "
                        "  updated_at = excluded.updated_at",
                        remapped_tabs,
                    )

                recent_rows = conn.execute(
                    "SELECT rel_path, last_opened_at "
                    "FROM recent_files "
                    "WHERE workspace_id = ? AND (rel_path = ? OR substr(rel_path, 1, ?) = ?)",
                    (workspace_id, norm_rel, prefix_len, prefix),
                ).fetchall()
                if recent_rows:
                    remapped_recent = []
                    for row in recent_rows:
                        remapped = _remap_rel_path(str(row["rel_path"]), norm_rel, norm_new)
                        if remapped is not None:
                            remapped_recent.append(
                                (workspace_id, remapped, float(row["last_opened_at"]))
                            )
                    conn.execute(
                        "DELETE FROM recent_files "
                        "WHERE workspace_id = ? AND (rel_path = ? OR substr(rel_path, 1, ?) = ?)",
                        (workspace_id, norm_rel, prefix_len, prefix),
                    )
                    conn.executemany(
                        "INSERT INTO recent_files (workspace_id, rel_path, last_opened_at) "
                        "VALUES (?, ?, ?) "
                        "ON CONFLICT(workspace_id, rel_path) DO UPDATE SET "
                        "  last_opened_at = MAX(recent_files.last_opened_at, excluded.last_opened_at)",
                        remapped_recent,
                    )

                remapped_active = _remap_rel_path(active_tab, norm_rel, norm_new)
                if remapped_active is not None:
                    self._set_active_tab(conn, workspace_id, remapped_active)
                summary = f"Renamed {norm_rel} -> {norm_new}"
            elif action == "delete":
                conn.execute(
                    "DELETE FROM open_tabs "
                    "WHERE workspace_id = ? AND (rel_path = ? OR substr(rel_path, 1, ?) = ?)",
                    (workspace_id, norm_rel, prefix_len, prefix),
                )
                conn.execute(
                    "DELETE FROM recent_files "
                    "WHERE workspace_id = ? AND (rel_path = ? OR substr(rel_path, 1, ?) = ?)",
                    (workspace_id, norm_rel, prefix_len, prefix),
                )
                if active_tab == norm_rel or active_tab.startswith(prefix):
                    self._set_active_tab(conn, workspace_id, "")
                summary = f"Deleted {norm_rel}"
            else:
                summary = f"{action} {norm_rel}"

            self._insert_activity(
                conn,
                workspace_id=workspace_id,
                actor=actor,
                action=f"file_{action}",
                rel_path=norm_new or norm_rel,
                summary=summary,
                diff="",
                ts=now,
            )
            return self._bump_revision(conn)

    def record_activity(
        self,
        *,
        workspace_id: str,
        actor: str,
        action: str,
        rel_path: str = "",
        summary: str = "",
        diff: str = "",
        bump_revision: bool = True,
    ) -> int:
        now = time.time()
        with self._connect(write=True) as conn:
            self._insert_activity(
                conn,
                workspace_id=workspace_id,
                actor=actor,
                action=action,
                rel_path=rel_path,
                summary=summary or action,
                diff=diff,
                ts=now,
            )
            if bump_revision:
                return self._bump_revision(conn)
            return self._get_revision(conn)

    def _build_session_payload(self, conn: sqlite3.Connection) -> dict:
        revision = self._get_revision(conn)
        active_id = self._get_meta(conn, "active_workspace_id", "")
        active_tab = self._get_active_tab(conn, active_id) if active_id else ""

        active_ws = None
        if active_id:
            ws_row = conn.execute(
                "SELECT workspace_id, name, path, last_opened_at "
                "FROM workspaces WHERE workspace_id = ?",
                (active_id,),
            ).fetchone()
            if ws_row is not None:
                active_ws = self._format_workspace(ws_row, active_id)

        open_tabs: list[dict] = []
        recent_diffs: list[dict] = []
        activity: list[dict] = []
        cursor = {"rel_path": active_tab, "line": 1, "col": 1}

        if active_id:
            tab_rows = conn.execute(
                "SELECT rel_path, content_sha256, cursor_line, cursor_col, last_actor, updated_at "
                "FROM open_tabs WHERE workspace_id = ? ORDER BY updated_at ASC",
                (active_id,),
            ).fetchall()
            for r in tab_rows:
                tab_dict = {
                    "rel_path": str(r["rel_path"]),
                    "content_sha256": str(r["content_sha256"]),
                    "cursor_line": int(r["cursor_line"]),
                    "cursor_col": int(r["cursor_col"]),
                    "last_actor": str(r["last_actor"]),
                    "updated_at": float(r["updated_at"]),
                }
                open_tabs.append(tab_dict)
                if tab_dict["rel_path"] == active_tab:
                    cursor = {
                        "rel_path": active_tab,
                        "line": tab_dict["cursor_line"],
                        "col": tab_dict["cursor_col"],
                    }

            diff_rows = conn.execute(
                "SELECT id, rel_path, actor, action, content_sha256, diff, ts "
                "FROM recent_diffs WHERE workspace_id = ? ORDER BY id DESC LIMIT 25",
                (active_id,),
            ).fetchall()
            recent_diffs = [
                {
                    "id": int(r["id"]),
                    "rel_path": str(r["rel_path"]),
                    "actor": str(r["actor"]),
                    "action": str(r["action"]),
                    "content_sha256": str(r["content_sha256"]),
                    "diff": str(r["diff"]),
                    "ts": float(r["ts"]),
                }
                for r in diff_rows
            ]

            act_rows = conn.execute(
                "SELECT id, actor, action, rel_path, summary, diff, ts "
                "FROM activity WHERE workspace_id = ? ORDER BY id DESC LIMIT 60",
                (active_id,),
            ).fetchall()
            activity = [
                {
                    "id": int(r["id"]),
                    "actor": str(r["actor"]),
                    "action": str(r["action"]),
                    "rel_path": str(r["rel_path"]),
                    "summary": str(r["summary"]),
                    "diff": str(r["diff"]),
                    "ts": float(r["ts"]),
                }
                for r in act_rows
            ]

        payload: dict = {
            "ok": True,
            "revision": revision,
            "active_tab": active_tab,
            "open_tabs": open_tabs,
            "cursor": cursor,
            "recent_diffs": recent_diffs,
            "activity": activity,
        }
        if active_ws is not None:
            payload["active_workspace"] = active_ws
        return payload

    def get_session_state(self) -> dict:
        if self.read_only and not self.db_path.is_file():
            return {
                "ok": True,
                "revision": 0,
                "active_tab": "",
                "open_tabs": [],
                "cursor": {"rel_path": "", "line": 1, "col": 1},
                "recent_diffs": [],
                "activity": [],
            }
        with self._connect(write=False) as conn:
            return self._build_session_payload(conn)

    def mutate_session_state(
        self,
        *,
        action: str,
        rel_path: str | None = None,
        line: int | None = None,
        col: int | None = None,
        expected_revision: int | None = None,
        actor: str = "human",
    ) -> dict:
        now = time.time()
        with self._connect(write=True) as conn:
            self._check_expected_revision(conn, expected_revision)
            active_id = self._get_meta(conn, "active_workspace_id", "")

            if action == "focus_tab":
                if not rel_path:
                    raise IdeError("session.invalid", "focus_tab requires rel_path.", status=400)
                if active_id:
                    self._upsert_tab_and_recent(
                        conn,
                        workspace_id=active_id,
                        rel_path=rel_path,
                        content_sha256="",
                        actor=actor,
                        ts=now,
                        set_active=True,
                    )
            elif action == "close_tab":
                if not rel_path:
                    raise IdeError("session.invalid", "close_tab requires rel_path.", status=400)
                if active_id:
                    conn.execute(
                        "DELETE FROM open_tabs WHERE workspace_id = ? AND rel_path = ?",
                        (active_id, rel_path),
                    )
                    if self._get_active_tab(conn, active_id) == rel_path:
                        fallback = conn.execute(
                            "SELECT rel_path FROM open_tabs WHERE workspace_id = ? "
                            "ORDER BY updated_at DESC LIMIT 1",
                            (active_id,),
                        ).fetchone()
                        self._set_active_tab(
                            conn, active_id, str(fallback["rel_path"]) if fallback else ""
                        )
            elif action == "set_cursor":
                if not rel_path:
                    raise IdeError("session.invalid", "set_cursor requires rel_path.", status=400)
                cursor_line = max(1, int(line or 1))
                cursor_col = max(1, int(col or 1))
                if active_id:
                    conn.execute(
                        "INSERT INTO open_tabs (workspace_id, rel_path, content_sha256, cursor_line, cursor_col, last_actor, updated_at) "
                        "VALUES (?, ?, '', ?, ?, ?, ?) "
                        "ON CONFLICT(workspace_id, rel_path) DO UPDATE SET "
                        "  cursor_line = excluded.cursor_line, "
                        "  cursor_col = excluded.cursor_col, "
                        "  updated_at = excluded.updated_at",
                        (active_id, rel_path, cursor_line, cursor_col, actor, now),
                    )
                    self._set_active_tab(conn, active_id, rel_path)
            elif action == "clear_activity":
                if active_id:
                    conn.execute("DELETE FROM activity WHERE workspace_id = ?", (active_id,))
                    conn.execute("DELETE FROM recent_diffs WHERE workspace_id = ?", (active_id,))
            else:
                raise IdeError("session.invalid_action", f"Unsupported session action: {action}", status=400)

            self._bump_revision(conn)
            return self._build_session_payload(conn)
