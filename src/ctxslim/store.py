"""Local SQLite FTS5 store for indexing full outputs and serving BM25 slices."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

_SAFE_TOKEN_RE = re.compile(r"[0-9A-Za-z_\u4e00-\u9fff]+")


def default_db_path() -> Path:
    env = os.environ.get("CTXSLIM_DB")
    if env:
        return Path(env)
    return Path.home() / ".ctxslim" / "context.db"


def _build_fts_query(raw_query: str) -> str:
    """Convert arbitrary user search text into a safe FTS5 MATCH expression."""
    tokens = _SAFE_TOKEN_RE.findall(raw_query)
    if not tokens:
        return ""
    # Quote each token so hyphens/operators never cause FTS5 syntax errors.
    return " OR ".join(f'"{t}"' for t in tokens[:12])


@dataclass
class SearchHit:
    entry_id: str
    source: str
    start_line: int
    end_line: int
    rank: float
    snippet: str

    def to_dict(self) -> dict:
        return {
            "entry_id": self.entry_id,
            "source": self.source,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "rank": round(self.rank, 4),
            "snippet": self.snippet,
        }


class ContextStore:
    """Zero-dependency SQLite FTS5 knowledge & tool-output index."""

    def __init__(self, db_path: Optional[Path] = None, chunk_lines: int = 40) -> None:
        self.db_path = Path(db_path) if db_path is not None else default_db_path()
        self.chunk_lines = max(5, int(chunk_lines))
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.executescript(
                """
                PRAGMA journal_mode = WAL;
                CREATE TABLE IF NOT EXISTS entries (
                    id TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    raw_bytes INTEGER NOT NULL,
                    slim_bytes INTEGER NOT NULL DEFAULT 0,
                    est_tokens_raw INTEGER NOT NULL DEFAULT 0,
                    est_tokens_slim INTEGER NOT NULL DEFAULT 0,
                    line_count INTEGER NOT NULL,
                    meta_json TEXT NOT NULL DEFAULT '{}',
                    content TEXT NOT NULL
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                    entry_id UNINDEXED,
                    source UNINDEXED,
                    start_line UNINDEXED,
                    end_line UNINDEXED,
                    body,
                    tokenize = 'unicode61'
                );
                """
            )

    def close(self) -> None:
        self._conn.close()

    def ingest(
        self,
        source: str,
        content: str,
        slim_bytes: int = 0,
        est_tokens_raw: int = 0,
        est_tokens_slim: int = 0,
        meta: Optional[Dict[str, object]] = None,
    ) -> str:
        entry_id = uuid.uuid4().hex[:10]
        lines = content.splitlines()
        raw_bytes = len(content.encode("utf-8", "replace"))
        now = time.time()

        chunk_rows = []
        if not lines:
            chunk_rows.append((entry_id, source, 1, 1, ""))
        else:
            step = self.chunk_lines
            for start in range(0, len(lines), step):
                part = lines[start : start + step]
                chunk_rows.append((entry_id, source, start + 1, start + len(part), "\n".join(part)))

        with self._conn:
            self._conn.execute(
                """
                INSERT INTO entries
                  (id, source, created_at, raw_bytes, slim_bytes, est_tokens_raw, est_tokens_slim, line_count, meta_json, content)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry_id,
                    source,
                    now,
                    raw_bytes,
                    slim_bytes,
                    est_tokens_raw,
                    est_tokens_slim,
                    len(lines),
                    json.dumps(meta or {}, ensure_ascii=False),
                    content,
                ),
            )
            self._conn.executemany(
                "INSERT INTO chunks_fts (entry_id, source, start_line, end_line, body) VALUES (?, ?, ?, ?, ?)",
                chunk_rows,
            )
        return entry_id

    def update_compression_stats(self, entry_id: str, slim_bytes: int, est_tokens_raw: int, est_tokens_slim: int) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE entries SET slim_bytes=?, est_tokens_raw=?, est_tokens_slim=? WHERE id=?",
                (slim_bytes, est_tokens_raw, est_tokens_slim, entry_id),
            )

    def search(self, query: str, entry_id: Optional[str] = None, limit: int = 5) -> List[SearchHit]:
        fts_q = _build_fts_query(query)
        if not fts_q:
            return []
        limit = max(1, min(50, int(limit)))
        if entry_id:
            sql = """
                SELECT entry_id, source, start_line, end_line, bm25(chunks_fts) AS rank,
                       snippet(chunks_fts, 4, '[', ']', ' ... ', 28) AS snip
                FROM chunks_fts
                WHERE chunks_fts MATCH ? AND entry_id = ?
                ORDER BY rank
                LIMIT ?
            """
            rows = self._conn.execute(sql, (fts_q, entry_id, limit)).fetchall()
        else:
            sql = """
                SELECT entry_id, source, start_line, end_line, bm25(chunks_fts) AS rank,
                       snippet(chunks_fts, 4, '[', ']', ' ... ', 28) AS snip
                FROM chunks_fts
                WHERE chunks_fts MATCH ?
                ORDER BY rank
                LIMIT ?
            """
            rows = self._conn.execute(sql, (fts_q, limit)).fetchall()

        return [
            SearchHit(
                entry_id=r["entry_id"],
                source=r["source"],
                start_line=int(r["start_line"]),
                end_line=int(r["end_line"]),
                rank=float(r["rank"]),
                snippet=str(r["snip"]),
            )
            for r in rows
        ]

    def read_slice(self, entry_id: str, start_line: int = 1, end_line: int = 80) -> Optional[str]:
        row = self._conn.execute("SELECT content FROM entries WHERE id = ?", (entry_id,)).fetchone()
        if not row:
            return None
        lines = str(row["content"]).splitlines()
        s = max(1, int(start_line))
        e = min(len(lines), max(s, int(end_line)))
        numbered = [f"{i}: {lines[i - 1]}" for i in range(s, e + 1)]
        return "\n".join(numbered)

    def list_entries(self, limit: int = 20) -> List[dict]:
        rows = self._conn.execute(
            """
            SELECT id, source, created_at, raw_bytes, slim_bytes, est_tokens_raw, est_tokens_slim, line_count
            FROM entries
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (max(1, min(100, int(limit))),),
        ).fetchall()
        return [dict(r) for r in rows]

    def prune(
        self,
        keep_latest: Optional[int] = 200,
        max_age_days: Optional[float] = None,
        vacuum: bool = False,
    ) -> int:
        """Delete entries exceeding ``keep_latest`` or older than ``max_age_days``."""
        to_delete: set[str] = set()
        if keep_latest is not None:
            keep_n = max(0, int(keep_latest))
            rows = self._conn.execute(
                "SELECT id FROM entries ORDER BY created_at DESC LIMIT -1 OFFSET ?", (keep_n,)
            ).fetchall()
            to_delete.update(r["id"] for r in rows)
        if max_age_days is not None:
            cutoff = time.time() - max(0.0, float(max_age_days)) * 86400.0
            rows = self._conn.execute(
                "SELECT id FROM entries WHERE created_at < ?", (cutoff,)
            ).fetchall()
            to_delete.update(r["id"] for r in rows)
        if not to_delete:
            if vacuum:
                self._conn.execute("VACUUM")
            return 0
        with self._conn:
            for eid in to_delete:
                self._conn.execute("DELETE FROM chunks_fts WHERE entry_id = ?", (eid,))
                self._conn.execute("DELETE FROM entries WHERE id = ?", (eid,))
        if vacuum:
            self._conn.execute("VACUUM")
        return len(to_delete)

    def stats(self) -> dict:
        row = self._conn.execute(
            """
            SELECT COUNT(*) AS entries,
                   COALESCE(SUM(raw_bytes), 0) AS raw_bytes,
                   COALESCE(SUM(slim_bytes), 0) AS slim_bytes,
                   COALESCE(SUM(est_tokens_raw), 0) AS est_tokens_raw,
                   COALESCE(SUM(est_tokens_slim), 0) AS est_tokens_slim
            FROM entries
            """
        ).fetchone()
        raw_b = int(row["raw_bytes"])
        slim_b = int(row["slim_bytes"])
        tok_raw = int(row["est_tokens_raw"])
        tok_slim = int(row["est_tokens_slim"])
        pct = round((1.0 - slim_b / raw_b) * 100.0, 1) if raw_b > 0 else 0.0
        return {
            "entries": int(row["entries"]),
            "raw_bytes": raw_b,
            "slim_bytes": slim_b,
            "saved_bytes": max(0, raw_b - slim_b),
            "saved_pct": max(0.0, pct),
            "est_tokens_raw": tok_raw,
            "est_tokens_slim": tok_slim,
            "est_tokens_saved": max(0, tok_raw - tok_slim),
        }
