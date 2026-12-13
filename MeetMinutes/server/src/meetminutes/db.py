"""SQLCipher（暗号化SQLite）のDB。"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

import numpy as np
import sqlcipher3

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE meetings (
    id           TEXT PRIMARY KEY,
    started_at   TEXT NOT NULL,
    ended_at     TEXT,
    duration_sec REAL,
    title        TEXT,
    memo         TEXT,
    status       TEXT NOT NULL,   -- processing / needs_review / done / error
    created_at   TEXT NOT NULL
);
CREATE INDEX meetings_started_at ON meetings(started_at);

CREATE TABLE speakers (
    id           TEXT PRIMARY KEY,
    display_name TEXT NOT NULL UNIQUE,
    is_me        INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL
);

CREATE TABLE voiceprints (
    id                TEXT PRIMARY KEY,
    speaker_id        TEXT NOT NULL REFERENCES speakers(id) ON DELETE CASCADE,
    embedding         BLOB NOT NULL,
    source_meeting_id TEXT REFERENCES meetings(id) ON DELETE SET NULL,
    created_at        TEXT NOT NULL
);

CREATE TABLE meeting_speakers (
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    label      TEXT NOT NULL,               -- SPEAKER_00 など
    speaker_id TEXT REFERENCES speakers(id) ON DELETE SET NULL,
    confidence REAL,                        -- 自動照合のスコア（手動で付けたらNULL）
    hint_name  TEXT,                        -- Claudeが文脈から推測した名前
    hint_reason TEXT,
    embedding  BLOB,
    PRIMARY KEY (meeting_id, label)
);

CREATE TABLE segments (
    id         INTEGER PRIMARY KEY,
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    start_sec  REAL NOT NULL,
    end_sec    REAL NOT NULL,
    label      TEXT,
    text       TEXT NOT NULL
);
CREATE INDEX segments_meeting ON segments(meeting_id, start_sec);

CREATE TABLE summaries (
    meeting_id     TEXT PRIMARY KEY REFERENCES meetings(id) ON DELETE CASCADE,
    summary_short  TEXT,
    summary_detail TEXT,
    raw_json       TEXT,
    model          TEXT,
    created_at     TEXT NOT NULL
);

CREATE TABLE decisions (
    id         INTEGER PRIMARY KEY,
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    text       TEXT NOT NULL
);

CREATE TABLE action_items (
    id         INTEGER PRIMARY KEY,
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    task       TEXT NOT NULL,
    owner_text TEXT,
    due_date   TEXT,
    done       INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE open_questions (
    id         INTEGER PRIMARY KEY,
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    text       TEXT NOT NULL
);

CREATE TABLE topics (
    id         INTEGER PRIMARY KEY,
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    title      TEXT NOT NULL,
    start_sec  REAL,
    end_sec    REAL
);

CREATE TABLE tags (
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    tag        TEXT NOT NULL,
    PRIMARY KEY (meeting_id, tag)
);

CREATE TABLE chunks (
    id         INTEGER PRIMARY KEY,
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    start_sec  REAL NOT NULL,
    end_sec    REAL NOT NULL,
    text       TEXT NOT NULL,
    embedding  BLOB
);
CREATE INDEX chunks_meeting ON chunks(meeting_id);

-- trigram: 日本語でも単語の切り方を気にせず部分一致で探せる（3文字以上の語）
CREATE VIRTUAL TABLE chunks_fts USING fts5(
    text, content='chunks', content_rowid='id', tokenize='trigram'
);
CREATE TRIGGER chunks_ai AFTER INSERT ON chunks BEGIN
    INSERT INTO chunks_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER chunks_ad AFTER DELETE ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;
CREATE TRIGGER chunks_au AFTER UPDATE OF text ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.id, old.text);
    INSERT INTO chunks_fts(rowid, text) VALUES (new.id, new.text);
END;

CREATE TABLE jobs (
    meeting_id TEXT PRIMARY KEY REFERENCES meetings(id) ON DELETE CASCADE,
    stage      TEXT,
    status     TEXT NOT NULL,   -- running / failed / done
    error      TEXT,
    timings    TEXT,            -- 段階ごとの処理秒数（JSON）
    updated_at TEXT NOT NULL
);
"""

_HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def connect(path: Path | str, key_hex: str) -> sqlcipher3.Connection:
    """暗号化DBを開き、必要ならスキーマを作る。鍵が違えば例外になる。"""
    if not _HEX64.match(key_hex):
        raise ValueError("DBの鍵は16進数64文字である必要があります")
    conn = sqlcipher3.connect(str(path))
    conn.row_factory = sqlcipher3.Row
    # 鍵の指定は最初に行う必要がある。x'..' 形式は鍵導出を省いた生の256bit鍵
    conn.execute(f"PRAGMA key = \"x'{key_hex}'\"")
    try:
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
    except sqlcipher3.DatabaseError as e:
        conn.close()
        raise RuntimeError("DBを開けません（鍵が違うか、ファイルが壊れています）") from e
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA secure_delete = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    _migrate(conn)
    return conn


def _migrate(conn: sqlcipher3.Connection) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version == SCHEMA_VERSION:
        return
    if version == 0:
        with conn:
            conn.executescript(SCHEMA)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        return
    raise RuntimeError(f"未対応のDBバージョンです: {version}")


def to_blob(vec: np.ndarray) -> bytes:
    return np.asarray(vec, dtype=np.float32).tobytes()


def from_blob(blob: bytes) -> np.ndarray:
    return np.frombuffer(blob, dtype=np.float32)
