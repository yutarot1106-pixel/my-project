"""検索用の索引: 発言をチャンクに分け、ローカルの埋め込みモデルでベクトル化する。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import numpy as np

from .config import Settings


@dataclass
class Line:
    start: float
    end: float
    speaker: str
    text: str


@dataclass
class Chunk:
    start: float
    end: float
    text: str


def build_chunks(lines: list[Line], target_chars: int = 400, overlap_lines: int = 1) -> list[Chunk]:
    """「話者: 発言」の行を target_chars 前後にまとめる。前のチャンクの末尾を少し重ねる。"""
    chunks: list[Chunk] = []
    current: list[Line] = []
    new_lines = 0  # 重ねた行を除いた、まだどのチャンクにも入っていない行の数
    for line in lines:
        size = sum(_line_len(l) for l in current)
        if new_lines and size + _line_len(line) > target_chars:
            chunks.append(_make_chunk(current))
            current = current[-overlap_lines:] if overlap_lines else []
            new_lines = 0
        current.append(line)
        new_lines += 1
    if new_lines:
        chunks.append(_make_chunk(current))
    return chunks


def _line_len(line: Line) -> int:
    return len(line.speaker) + 2 + len(line.text)


def _make_chunk(lines: list[Line]) -> Chunk:
    return Chunk(
        start=lines[0].start,
        end=lines[-1].end,
        text="\n".join(f"{l.speaker}: {l.text}" for l in lines),
    )


class Embedder(Protocol):
    def embed_documents(self, texts: list[str]) -> np.ndarray: ...
    def embed_query(self, text: str) -> np.ndarray: ...


class SentenceTransformerEmbedder:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._model = None

    def _load(self):
        if self._model is None:
            from sentence_transformers import SentenceTransformer

            self._model = SentenceTransformer(self.settings.embedding_model, device="cpu")
        return self._model

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, 0), dtype=np.float32)
        prefix = self.settings.embedding_document_prefix
        return np.asarray(
            self._load().encode([prefix + t for t in texts], normalize_embeddings=True, batch_size=16),
            dtype=np.float32,
        )

    def embed_query(self, text: str) -> np.ndarray:
        vec = self._load().encode(
            [self.settings.embedding_query_prefix + text], normalize_embeddings=True
        )[0]
        return np.asarray(vec, dtype=np.float32)
