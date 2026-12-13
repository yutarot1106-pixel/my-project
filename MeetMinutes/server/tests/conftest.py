from __future__ import annotations

import secrets
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from meetminutes.config import Settings
from meetminutes.db import connect
from meetminutes.diarize import DiarizationResult, Turn
from meetminutes.summarize import MeetingSummary
from meetminutes.transcribe import AsrSegment, Word


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(home=tmp_path / "home")


@pytest.fixture
def key() -> str:
    return secrets.token_hex(32)


@pytest.fixture
def conn(settings: Settings, key: str):
    settings.home.mkdir(parents=True)
    c = connect(settings.db_path, key)
    yield c
    c.close()


def write_tone(path: Path, seconds: float, sr: int = 16000) -> Path:
    t = np.arange(int(seconds * sr)) / sr
    data = (0.2 * np.sin(2 * np.pi * 440 * t) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(data.tobytes())
    return path


class FakeTranscriber:
    def __init__(self, segments: list[AsrSegment]):
        self.segments = segments

    def transcribe(self, wav_path, on_progress=None):
        assert Path(wav_path).exists()
        if on_progress:
            on_progress(1.0)
        return self.segments


class FakeDiarizer:
    def __init__(self, result: DiarizationResult):
        self.result = result

    def diarize(self, audio, sample_rate, num_speakers=None, min_speakers=None, max_speakers=None):
        assert sample_rate == 16000 and len(audio) > 0
        return self.result


class FakeSummarizer:
    def __init__(self, summary: MeetingSummary):
        self.summary = summary
        self.transcripts: list[str] = []

    def summarize(self, transcript, meeting_info):
        self.transcripts.append(transcript)
        return self.summary, "claude-opus-5-5"

    def answer(self, question, context):
        return f"answer:{question}"


class FakeEmbedder:
    """文字の出現で作る簡易ベクトル（テスト用）。"""

    vocab = "予算採用会議来週資料田中佐藤"

    def _vec(self, text: str) -> np.ndarray:
        v = np.array([text.count(ch) for ch in self.vocab], dtype=np.float32) + 0.01
        return v / np.linalg.norm(v)

    def embed_documents(self, texts):
        return np.stack([self._vec(t) for t in texts])

    def embed_query(self, text):
        return self._vec(text)


def words(start: float, text: str, step: float = 0.5) -> list[Word]:
    return [Word(start + i * step, start + (i + 1) * step, ch) for i, ch in enumerate(text)]


def sample_asr() -> list[AsrSegment]:
    a = words(0.0, "来週の予算会議の資料を")
    b = words(6.0, "田中さんお願いします")
    c = words(12.0, "わかりました佐藤です")
    return [
        AsrSegment(0.0, a[-1].end, "来週の予算会議の資料を", a),
        AsrSegment(6.0, b[-1].end, "田中さんお願いします", b),
        AsrSegment(12.0, c[-1].end, "わかりました佐藤です", c),
    ]


def sample_diarization(emb_a=None, emb_b=None) -> DiarizationResult:
    rng = np.random.default_rng(0)
    emb_a = emb_a if emb_a is not None else rng.normal(size=16).astype(np.float32)
    emb_b = emb_b if emb_b is not None else rng.normal(size=16).astype(np.float32)
    return DiarizationResult(
        turns=[Turn(0.0, 11.5, "SPEAKER_00"), Turn(11.8, 20.0, "SPEAKER_01")],
        embeddings={"SPEAKER_00": emb_a, "SPEAKER_01": emb_b},
    )


def sample_summary(**overrides) -> MeetingSummary:
    data = dict(
        title="予算会議の準備",
        summary_short="来週の予算会議の資料作成を佐藤さんが担当する。",
        summary_detail="## 予算会議\n- 資料を準備する",
        decisions=["資料は佐藤さんが作る"],
        action_items=[{"task": "予算会議の資料作成", "owner": "佐藤", "due": "2026-12-20"}],
        open_questions=[],
        topics=[{"title": "予算会議の資料", "start_sec": 0, "end_sec": 20}],
        tags=["予算", "会議"],
        speaker_hints=[{"label": "SPEAKER_01", "guessed_name": "佐藤", "reason": "自己紹介"}],
        transcript_fixes=[{"original": "わかりました", "corrected": "分かりました"}],
    )
    data.update(overrides)
    return MeetingSummary.model_validate(data)


@pytest.fixture
def tone(tmp_path: Path) -> Path:
    return write_tone(tmp_path / "rec.wav", 20.0)


def fake_stream_client(text: str, stop_reason: str = "end_turn", model: str = "claude-opus-5-5"):
    calls: list[dict] = []

    class _Stream:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get_final_message(self):
            return SimpleNamespace(
                stop_reason=stop_reason,
                model=model,
                content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=text)],
            )

    def stream(**kwargs):
        calls.append(kwargs)
        return _Stream()

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=stream)))
    return client, calls
