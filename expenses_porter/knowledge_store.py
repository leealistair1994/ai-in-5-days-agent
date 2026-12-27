"""Persistent knowledge store backed by SQLite FTS5.

Holds two kinds of data:

* ``policy_sections``: the expense policy, chunked by section and indexed for
  full-text retrieval (a lightweight local stand-in for Vertex AI Search).
* ``long_term_memory``: redacted summaries of past claims per user, written
  asynchronously after each turn so it never blocks the conversation.
"""

from __future__ import annotations

import asyncio
import re
import sqlite3
import time
from pathlib import Path

from .config import DATA_DIR, settings
from .schemas import PolicySearchHit

_SECTION_RE = re.compile(r"^## (POL-\d+) (.+)$", re.M)


class KnowledgeStore:
    """Small SQLite-backed store for policy retrieval and long-term memory."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self._db_path = str(db_path or settings.knowledge_db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._lock = asyncio.Lock()
        self._init_schema()
        self._load_policy_if_empty()

    def _init_schema(self) -> None:
        cur = self._conn.cursor()
        cur.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS policy_sections USING fts5(section_id UNINDEXED, title, text)"
        )
        cur.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS long_term_memory "
            "USING fts5(user_id UNINDEXED, created_at UNINDEXED, summary)"
        )
        self._conn.commit()

    def _load_policy_if_empty(self) -> None:
        (count,) = self._conn.execute("SELECT count(*) FROM policy_sections").fetchone()
        if count:
            return
        policy = (DATA_DIR / "expense_policy.md").read_text(encoding="utf-8")
        matches = list(_SECTION_RE.finditer(policy))
        rows = []
        for i, m in enumerate(matches):
            end = matches[i + 1].start() if i + 1 < len(matches) else len(policy)
            body = policy[m.end() : end].strip()
            rows.append((m.group(1), m.group(2).strip(), body))
        self._conn.executemany("INSERT INTO policy_sections VALUES (?, ?, ?)", rows)
        self._conn.commit()

    @staticmethod
    def _fts_query(text: str) -> str:
        terms = re.findall(r"[A-Za-z0-9]{3,}", text.lower())
        return " OR ".join(f'"{t}"' for t in terms) or '""'

    def search_policy(self, query: str, top_k: int = 3) -> list[PolicySearchHit]:
        """Returns the ``top_k`` policy sections most relevant to ``query``."""
        rows = self._conn.execute(
            "SELECT section_id, title, text, bm25(policy_sections) AS score "
            "FROM policy_sections WHERE policy_sections MATCH ? "
            "ORDER BY score LIMIT ?",
            (self._fts_query(query), top_k),
        ).fetchall()
        return [PolicySearchHit(section_id=r[0], title=r[1], text=r[2], score=round(-r[3], 4)) for r in rows]

    def get_section(self, section_id: str) -> PolicySearchHit | None:
        """Returns a policy section by its ID (e.g. ``POL-3``)."""
        row = self._conn.execute(
            "SELECT section_id, title, text FROM policy_sections WHERE section_id = ?",
            (section_id,),
        ).fetchone()
        return PolicySearchHit(section_id=row[0], title=row[1], text=row[2], score=1.0) if row else None

    async def add_memory(self, user_id: str, summary: str) -> None:
        """Persists an (already redacted) memory summary for ``user_id``."""
        async with self._lock:
            await asyncio.to_thread(
                self._conn.execute,
                "INSERT INTO long_term_memory VALUES (?, ?, ?)",
                (user_id, str(int(time.time())), summary),
            )
            await asyncio.to_thread(self._conn.commit)

    def search_memory(self, user_id: str, query: str, top_k: int = 5) -> list[str]:
        """Returns past memory summaries for ``user_id`` relevant to ``query``."""
        rows = self._conn.execute(
            "SELECT summary FROM long_term_memory "
            "WHERE long_term_memory MATCH ? AND user_id = ? "
            "ORDER BY bm25(long_term_memory) LIMIT ?",
            (self._fts_query(query), user_id, top_k),
        ).fetchall()
        return [r[0] for r in rows]


_store: KnowledgeStore | None = None


def get_store() -> KnowledgeStore:
    """Returns the process-wide knowledge store (created lazily)."""
    global _store
    if _store is None:
        _store = KnowledgeStore()
    return _store
