"""話者分離（pyannote.audio、ローカル実行）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

import numpy as np

from .config import Settings


@dataclass
class Turn:
    start: float
    end: float
    label: str


@dataclass
class DiarizationResult:
    turns: list[Turn]
    # 話者ラベル → 声の埋め込み（短すぎて計算できなかった話者は含まない）
    embeddings: dict[str, np.ndarray] = field(default_factory=dict)


class Diarizer(Protocol):
    def diarize(
        self,
        audio: np.ndarray,
        sample_rate: int,
        num_speakers: int | None = None,
        min_speakers: int | None = None,
        max_speakers: int | None = None,
    ) -> DiarizationResult: ...


class PyannoteDiarizer:
    def __init__(self, settings: Settings, hf_token: str | None):
        self.settings = settings
        self.hf_token = hf_token
        self._pipeline = None

    def _load(self):
        if self._pipeline is None:
            import torch
            from pyannote.audio import Pipeline

            if self.settings.cpu_threads:
                torch.set_num_threads(self.settings.cpu_threads)
            pipeline = Pipeline.from_pretrained(self.settings.diarization_model, token=self.hf_token)
            if pipeline is None:
                raise RuntimeError(
                    "話者分離モデルを読み込めませんでした。Hugging Faceでモデルの利用条件に同意し、"
                    "`meetminutes secrets set hf-token` でトークンを登録してください（README参照）"
                )
            self._pipeline = pipeline
        return self._pipeline

    def diarize(
        self,
        audio: np.ndarray,
        sample_rate: int,
        num_speakers: int | None = None,
        min_speakers: int | None = None,
        max_speakers: int | None = None,
    ) -> DiarizationResult:
        import torch

        pipeline = self._load()
        kwargs = {
            k: v
            for k, v in {
                "num_speakers": num_speakers,
                "min_speakers": min_speakers,
                "max_speakers": max_speakers,
            }.items()
            if v is not None
        }
        # メモリ上の波形を渡す（ファイルのデコードを pyannote 側にさせない）
        waveform = torch.from_numpy(np.ascontiguousarray(audio, dtype=np.float32)).unsqueeze(0)
        output = pipeline({"waveform": waveform, "sample_rate": sample_rate}, **kwargs)

        full = getattr(output, "speaker_diarization", None)
        if full is None:  # 旧API（Annotation が直接返る）
            full = output
        # 発言が重ならない版のほうが文字起こしとの対応付けに向いている
        exclusive = getattr(output, "exclusive_speaker_diarization", None)
        if exclusive is None:
            exclusive = full

        turns = [
            Turn(float(seg.start), float(seg.end), str(label))
            for seg, _, label in exclusive.itertracks(yield_label=True)
        ]
        turns.sort(key=lambda t: t.start)

        embeddings: dict[str, np.ndarray] = {}
        vectors = getattr(output, "speaker_embeddings", None)
        if vectors is not None:
            for label, vec in zip(full.labels(), vectors):
                vec = np.asarray(vec, dtype=np.float32)
                if np.all(np.isfinite(vec)) and np.linalg.norm(vec) > 0:
                    embeddings[str(label)] = vec
        return DiarizationResult(turns, embeddings)
