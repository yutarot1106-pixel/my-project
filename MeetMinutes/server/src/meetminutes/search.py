"""検索（キーワード＋意味検索のハイブリッド）とRAG。"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import sqlcipher3

from .db import from_blob
from .index import Embedder


@dataclass
class Hit:
    chunk_id: int
    meeting_id: str
    started_at: str
    title: str | None
    start_sec: float
    end_sec: float
    text: str
    score: float


def keyword_search(conn: sqlcipher3.Connection, query: str, limit: int = 30) -> list[int]:
    terms = [t for t in query.split() if t]
    if not terms:
        return []
    if all(len(t) >= 3 for t in terms):
        # FTS5 trigram は3文字以上の語で索引が効く
        match = " ".join('"' + t.replace('"', '""') + '"' for t in terms)
        rows = conn.execute(
            "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY rank LIMIT ?",
            (match, limit),
        ).fetchall()
    else:
        # 2文字以下の語（「予算」など）は部分一致で探す
        where = " AND ".join("c.text LIKE ? ESCAPE '\\'" for _ in terms)
        params = ["%" + t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%" for t in terms]
        rows = conn.execute(
            f"""SELECT c.id FROM chunks c JOIN meetings m ON m.id = c.meeting_id
                WHERE {where} ORDER BY m.started_at DESC LIMIT ?""",
            (*params, limit),
        ).fetchall()
    return [r[0] for r in rows]


def vector_search(
    conn: sqlcipher3.Connection, embedder: Embedder, query: str, limit: int = 30
) -> list[int]:
    rows = conn.execute("SELECT id, embedding FROM chunks WHERE embedding IS NOT NULL").fetchall()
    if not rows:
        return []
    ids = np.array([r["id"] for r in rows])
    matrix = np.stack([from_blob(r["embedding"]) for r in rows])
    q = embedder.embed_query(query)
    if matrix.shape[1] != q.shape[0]:
        raise RuntimeError("埋め込みの次元が一致しません。`meetminutes reindex --all` を実行してください")
    scores = matrix @ q  # どちらも正規化済み → コサイン類似度
    order = np.argsort(-scores)[:limit]
    return [int(ids[i]) for i in order]


def rrf(rankings: list[list[int]], k: int = 60) -> list[tuple[int, float]]:
    """Reciprocal Rank Fusion: 複数の順位付けを、順位の逆数の和で統合する。"""
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank + 1)
    return sorted(scores.items(), key=lambda kv: kv[1], reverse=True)


def hybrid_search(
    conn: sqlcipher3.Connection, query: str, embedder: Embedder | None, limit: int = 10
) -> list[Hit]:
    rankings = [keyword_search(conn, query)]
    if embedder is not None:
        rankings.append(vector_search(conn, embedder, query))
    fused = rrf(rankings)[:limit]
    if not fused:
        return []
    placeholders = ",".join("?" * len(fused))
    rows = {
        r["id"]: r
        for r in conn.execute(
            f"""SELECT c.id, c.meeting_id, c.start_sec, c.end_sec, c.text, m.started_at, m.title
                FROM chunks c JOIN meetings m ON m.id = c.meeting_id WHERE c.id IN ({placeholders})""",
            [cid for cid, _ in fused],
        )
    }
    return [
        Hit(
            chunk_id=cid,
            meeting_id=rows[cid]["meeting_id"],
            started_at=rows[cid]["started_at"],
            title=rows[cid]["title"],
            start_sec=rows[cid]["start_sec"],
            end_sec=rows[cid]["end_sec"],
            text=rows[cid]["text"],
            score=score,
        )
        for cid, score in fused
        if cid in rows
    ]


def format_time(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def build_context(hits: list[Hit]) -> str:
    parts = []
    for i, h in enumerate(hits, 1):
        parts.append(
            f"[{i}] {h.started_at[:16].replace('T', ' ')}「{h.title or '無題'}」"
            f" {format_time(h.start_sec)}〜\n{h.text}"
        )
    return "\n\n".join(parts)
