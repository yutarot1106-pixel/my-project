"""話者の特定（声の埋め込みの照合）と、話者の表示名。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

import numpy as np
import sqlcipher3

from .db import from_blob, now_iso, to_blob


@dataclass
class Match:
    speaker_id: str
    score: float


def _unit(v: np.ndarray) -> np.ndarray:
    v = np.asarray(v, dtype=np.float32)
    n = float(np.linalg.norm(v))
    return v / n if n > 0 else v


def match_speakers(
    meeting_embeddings: dict[str, np.ndarray],
    voiceprints: list[tuple[str, np.ndarray]],
    threshold: float,
) -> dict[str, Match]:
    """会議の各話者ラベルを登録済みの人物に対応付ける。

    人物ごとのスコアは、その人の登録済みの声のうち最も似ているものとの類似度。
    1つの会議の中で同じ人物を2つのラベルに割り当てないよう、スコアの高い順に決める。
    """
    if not meeting_embeddings or not voiceprints:
        return {}
    best: dict[tuple[str, str], float] = {}
    for label, emb in meeting_embeddings.items():
        e = _unit(emb)
        for speaker_id, vp in voiceprints:
            score = float(np.dot(e, _unit(vp)))
            key = (label, speaker_id)
            if score > best.get(key, -1.0):
                best[key] = score

    result: dict[str, Match] = {}
    used_speakers: set[str] = set()
    for (label, speaker_id), score in sorted(best.items(), key=lambda kv: kv[1], reverse=True):
        if score < threshold:
            break
        if label in result or speaker_id in used_speakers:
            continue
        result[label] = Match(speaker_id, score)
        used_speakers.add(speaker_id)
    return result


def default_name(label: str | None, labels_in_order: list[str]) -> str:
    if label is None:
        return "不明"
    try:
        return f"話者{labels_in_order.index(label) + 1}"
    except ValueError:
        return label


def speaker_names(conn: sqlcipher3.Connection, meeting_id: str) -> dict[str, str]:
    """話者ラベル → 表示名（名前が未確定なら「話者1」など）。"""
    rows = conn.execute(
        """SELECT ms.label, s.display_name FROM meeting_speakers ms
           LEFT JOIN speakers s ON s.id = ms.speaker_id
           WHERE ms.meeting_id = ? ORDER BY ms.label""",
        (meeting_id,),
    ).fetchall()
    labels = [r["label"] for r in rows]
    return {r["label"]: r["display_name"] or default_name(r["label"], labels) for r in rows}


def load_voiceprints(conn: sqlcipher3.Connection) -> list[tuple[str, np.ndarray]]:
    return [(r["speaker_id"], from_blob(r["embedding"])) for r in conn.execute(
        "SELECT speaker_id, embedding FROM voiceprints"
    )]


def get_or_create_speaker(conn: sqlcipher3.Connection, name: str, is_me: bool = False) -> str:
    name = name.strip()
    if not name:
        raise ValueError("名前が空です")
    row = conn.execute("SELECT id FROM speakers WHERE display_name = ?", (name,)).fetchone()
    if row:
        if is_me:
            conn.execute("UPDATE speakers SET is_me = 1 WHERE id = ?", (row["id"],))
        return row["id"]
    speaker_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO speakers(id, display_name, is_me, created_at) VALUES (?, ?, ?, ?)",
        (speaker_id, name, int(is_me), now_iso()),
    )
    return speaker_id


def add_voiceprint(
    conn: sqlcipher3.Connection, speaker_id: str, embedding: np.ndarray, source_meeting_id: str | None
) -> None:
    conn.execute(
        "INSERT INTO voiceprints(id, speaker_id, embedding, source_meeting_id, created_at) VALUES (?, ?, ?, ?, ?)",
        (str(uuid.uuid4()), speaker_id, to_blob(embedding), source_meeting_id, now_iso()),
    )


def assign_speaker(conn: sqlcipher3.Connection, meeting_id: str, label: str, name: str) -> str:
    """会議の話者ラベルに人物を割り当て、その会議の声を登録データに加える。"""
    row = conn.execute(
        "SELECT embedding FROM meeting_speakers WHERE meeting_id = ? AND label = ?",
        (meeting_id, label),
    ).fetchone()
    if row is None:
        raise KeyError(f"この会議に話者ラベル {label} はありません")
    with conn:
        speaker_id = get_or_create_speaker(conn, name)
        conn.execute(
            "UPDATE meeting_speakers SET speaker_id = ?, confidence = NULL WHERE meeting_id = ? AND label = ?",
            (speaker_id, meeting_id, label),
        )
        if row["embedding"] is not None:
            add_voiceprint(conn, speaker_id, from_blob(row["embedding"]), meeting_id)
        refresh_status(conn, meeting_id)
    return speaker_id


def refresh_status(conn: sqlcipher3.Connection, meeting_id: str) -> None:
    """全員の名前が確定していれば done、未確定がいれば needs_review にする。"""
    status = conn.execute("SELECT status FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
    if status is None or status["status"] not in ("needs_review", "done"):
        return
    unknown = conn.execute(
        "SELECT count(*) FROM meeting_speakers WHERE meeting_id = ? AND speaker_id IS NULL",
        (meeting_id,),
    ).fetchone()[0]
    conn.execute(
        "UPDATE meetings SET status = ? WHERE id = ?",
        ("needs_review" if unknown else "done", meeting_id),
    )
