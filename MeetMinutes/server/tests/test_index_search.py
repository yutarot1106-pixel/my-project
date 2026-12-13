from meetminutes.index import Line, build_chunks
from meetminutes.search import keyword_search, rrf


def test_chunks_respect_size_and_overlap():
    lines = [Line(i, i + 1, "A", "あ" * 100) for i in range(5)]
    chunks = build_chunks(lines, target_chars=250, overlap_lines=1)
    assert len(chunks) == 4
    assert chunks[0].start == 0 and chunks[0].end == 2
    assert chunks[1].start == 1  # 1行重ねる
    assert chunks[-1].end == 5


def test_chunks_single_and_empty():
    assert build_chunks([]) == []
    one = build_chunks([Line(0, 1, "A", "はい")])
    assert len(one) == 1 and one[0].text == "A: はい"


def test_rrf_prefers_items_ranked_high_in_both():
    fused = rrf([[1, 2, 3], [3, 1, 4]])
    assert fused[0][0] == 1
    assert {i for i, _ in fused} == {1, 2, 3, 4}


def test_keyword_search_short_and_long_terms(conn):
    conn.execute("INSERT INTO meetings(id, started_at, status, created_at) VALUES ('m', '2026-12-01', 'done', 't')")
    conn.execute("INSERT INTO chunks(meeting_id, start_sec, end_sec, text) VALUES ('m', 0, 1, '田中: 予算の件です')")
    conn.execute("INSERT INTO chunks(meeting_id, start_sec, end_sec, text) VALUES ('m', 1, 2, '佐藤: 採用の件です')")
    conn.commit()
    assert len(keyword_search(conn, "予算")) == 1          # 2文字 → LIKE
    assert len(keyword_search(conn, "採用の件")) == 1      # 3文字以上 → FTS
    assert len(keyword_search(conn, "の件です")) == 2
    assert keyword_search(conn, "100%") == []
    assert keyword_search(conn, '"') == []
