import secrets

import pytest

from meetminutes.db import connect


def test_wrong_key_cannot_open(settings, conn):
    conn.execute("INSERT INTO speakers(id, display_name, created_at) VALUES ('a', '田中', 'now')")
    conn.commit()
    conn.close()
    with pytest.raises(RuntimeError):
        connect(settings.db_path, secrets.token_hex(32))


def test_file_is_encrypted(settings, conn):
    conn.execute("INSERT INTO speakers(id, display_name, created_at) VALUES ('a', 'ひみつの名前', 'now')")
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    raw = settings.db_path.read_bytes()
    assert not raw.startswith(b"SQLite format 3")
    assert "ひみつの名前".encode() not in raw


def test_fts_follows_chunks_and_cascade(conn):
    conn.execute("INSERT INTO meetings(id, started_at, status, created_at) VALUES ('m', 't', 'done', 't')")
    conn.execute("INSERT INTO chunks(meeting_id, start_sec, end_sec, text) VALUES ('m', 0, 1, '予算について話した')")
    conn.commit()
    assert conn.execute("SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH '予算に'").fetchone()[0] == 1
    conn.execute("DELETE FROM meetings WHERE id = 'm'")
    conn.commit()
    assert conn.execute("SELECT count(*) FROM chunks").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH '予算に'").fetchone()[0] == 0


def test_rejects_malformed_key(settings):
    with pytest.raises(ValueError):
        connect(settings.db_path, "not-a-key")
