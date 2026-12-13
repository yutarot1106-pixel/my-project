from datetime import datetime

import numpy as np
import pytest

from meetminutes.pipeline import Pipeline
from meetminutes.search import hybrid_search
from meetminutes.speakers import assign_speaker, speaker_names

from conftest import (FakeDiarizer, FakeEmbedder, FakeSummarizer, FakeTranscriber, sample_asr,
                      sample_diarization, sample_summary)


def make(conn, settings, diar=None, summary=None):
    summarizer = FakeSummarizer(summary or sample_summary())
    p = Pipeline(conn, settings, FakeTranscriber(sample_asr()), FakeDiarizer(diar or sample_diarization()),
                 summarizer, FakeEmbedder(), log=lambda _: None)
    return p, summarizer


def test_full_process_saves_everything(conn, settings, tone):
    p, summarizer = make(conn, settings)
    started = datetime.fromisoformat("2026-12-13T14:00:00+09:00")
    mid = p.process([tone], started_at=started, memo="テスト")

    m = conn.execute("SELECT * FROM meetings WHERE id = ?", (mid,)).fetchone()
    assert m["title"] == "予算会議の準備"
    assert m["started_at"] == "2026-12-13T14:00:00+09:00"
    assert m["ended_at"] == "2026-12-13T14:00:20+09:00"
    assert abs(m["duration_sec"] - 20.0) < 0.1
    assert m["status"] == "needs_review"  # 名前がまだ付いていない

    segs = conn.execute("SELECT label, text FROM segments WHERE meeting_id = ? ORDER BY start_sec", (mid,)).fetchall()
    assert [s["label"] for s in segs] == ["SPEAKER_00", "SPEAKER_01"]
    assert segs[0]["text"] == "来週の予算会議の資料を田中さんお願いします"
    assert segs[1]["text"] == "分かりました佐藤です"  # 誤変換の修正が反映される
    assert "話者1 (SPEAKER_00): 来週の予算会議の資料を" in summarizer.transcripts[0]

    assert conn.execute("SELECT count(*) FROM action_items WHERE meeting_id = ?", (mid,)).fetchone()[0] == 1
    hint = conn.execute("SELECT hint_name FROM meeting_speakers WHERE label = 'SPEAKER_01'").fetchone()[0]
    assert hint == "佐藤"
    assert conn.execute("SELECT count(*) FROM chunks WHERE embedding IS NOT NULL").fetchone()[0] >= 1
    job = conn.execute("SELECT status, timings FROM jobs WHERE meeting_id = ?", (mid,)).fetchone()
    assert job["status"] == "done" and "transcribe" in job["timings"]
    assert tone.exists()  # 既定では元の音声を消さない
    assert not list(settings.tmp_dir.glob("*.wav"))  # 一時ファイルは消える


def test_delete_audio_after_success(conn, settings, tone):
    p, _ = make(conn, settings)
    p.process([tone], delete_audio=True)
    assert not tone.exists()


def test_failure_keeps_audio_and_marks_error(conn, settings, tone):
    p, _ = make(conn, settings)

    class Boom:
        def summarize(self, *a):
            raise RuntimeError("api down")

    p.summarizer = Boom()
    with pytest.raises(RuntimeError):
        p.process([tone], delete_audio=True)
    assert tone.exists()
    m = conn.execute("SELECT id, status FROM meetings").fetchone()
    assert m["status"] == "error"
    job = conn.execute("SELECT stage, status, error FROM jobs").fetchone()
    assert (job["stage"], job["status"]) == ("summarize", "failed") and "api down" in job["error"]
    # 文字起こしの結果は残っているので、要約だけやり直せる
    p.summarizer = FakeSummarizer(sample_summary())
    p.summarize(m["id"])


def test_naming_speakers_then_auto_identify_next_time(conn, settings, tone, tmp_path):
    rng = np.random.default_rng(1)
    voice_tanaka = rng.normal(size=16).astype(np.float32)
    voice_sato = rng.normal(size=16).astype(np.float32)
    p, _ = make(conn, settings, diar=sample_diarization(voice_tanaka, voice_sato))
    first = p.process([tone])
    assign_speaker(conn, first, "SPEAKER_00", "田中")
    assign_speaker(conn, first, "SPEAKER_01", "佐藤")
    p.reindex(first)
    assert conn.execute("SELECT status FROM meetings WHERE id = ?", (first,)).fetchone()[0] == "done"
    assert conn.execute("SELECT count(*) FROM voiceprints").fetchone()[0] == 2
    assert "田中: 来週の予算会議" in conn.execute("SELECT text FROM chunks WHERE meeting_id = ?", (first,)).fetchone()[0]

    # 次の会議: 同じ声（少しノイズあり）、ラベルは逆順で出てくる
    noisy = lambda v: v + rng.normal(scale=0.05, size=16).astype(np.float32)
    p.diarizer = FakeDiarizer(sample_diarization(noisy(voice_sato), noisy(voice_tanaka)))
    second = p.process([tone])
    names = speaker_names(conn, second)
    assert names == {"SPEAKER_00": "佐藤", "SPEAKER_01": "田中"}
    assert conn.execute("SELECT status FROM meetings WHERE id = ?", (second,)).fetchone()[0] == "done"


def test_hybrid_search_finds_meeting(conn, settings, tone):
    p, _ = make(conn, settings)
    mid = p.process([tone])
    hits = hybrid_search(conn, "予算", FakeEmbedder())
    assert hits and hits[0].meeting_id == mid and hits[0].title == "予算会議の準備"


def test_multiple_files_are_concatenated(conn, settings, tmp_path):
    from conftest import write_tone

    a = write_tone(tmp_path / "a.wav", 8.0)
    b = write_tone(tmp_path / "b.wav", 12.0)
    p, _ = make(conn, settings)
    mid = p.process([a, b])
    duration = conn.execute("SELECT duration_sec FROM meetings WHERE id = ?", (mid,)).fetchone()[0]
    assert abs(duration - 20.0) < 0.1
