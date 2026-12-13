"""文字起こし（faster-whisper、ローカル実行）。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from .config import Settings


@dataclass
class Word:
    start: float
    end: float
    text: str


@dataclass
class AsrSegment:
    start: float
    end: float
    text: str
    words: list[Word] = field(default_factory=list)


class Transcriber(Protocol):
    def transcribe(
        self, wav_path: Path, on_progress: Callable[[float], None] | None = None
    ) -> list[AsrSegment]: ...


class WhisperTranscriber:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._model = None

    def _load(self):
        if self._model is None:
            from faster_whisper import WhisperModel

            s = self.settings
            self._model = WhisperModel(
                s.whisper_model,
                device=s.whisper_device,
                compute_type=s.whisper_compute_type,
                cpu_threads=s.cpu_threads,
            )
        return self._model

    def transcribe(
        self, wav_path: Path, on_progress: Callable[[float], None] | None = None
    ) -> list[AsrSegment]:
        s = self.settings
        segments, info = self._load().transcribe(
            str(wav_path),
            language="ja",
            beam_size=s.whisper_beam_size,
            vad_filter=True,
            word_timestamps=True,
            # 長い音声で同じ文が繰り返される誤認識を防ぐ
            condition_on_previous_text=False,
            hotwords=s.hotwords or None,
        )
        out: list[AsrSegment] = []
        # segments は逐次処理されるジェネレータ（ここで実際に計算が走る）
        for seg in segments:
            text = seg.text.strip()
            if not text:
                continue
            words = [Word(w.start, w.end, w.word) for w in (seg.words or [])]
            out.append(AsrSegment(seg.start, seg.end, text, words))
            if on_progress and info.duration:
                on_progress(min(1.0, seg.end / info.duration))
        return out
