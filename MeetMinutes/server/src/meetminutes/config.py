"""設定。既定値の上に、データフォルダ内の config.toml の値を上書きする。"""

from __future__ import annotations

import os
import sys
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path


def default_home() -> Path:
    """データフォルダ。環境変数 MEETMINUTES_HOME で変更できる。"""
    env = os.environ.get("MEETMINUTES_HOME")
    if env:
        return Path(env)
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "MeetMinutes"
    return Path.home() / ".meetminutes"


@dataclass
class Settings:
    home: Path

    # 文字起こし（faster-whisper）
    whisper_model: str = "kotoba-tech/kotoba-whisper-v2.0-faster"
    whisper_device: str = "cpu"
    whisper_compute_type: str = "int8"
    whisper_beam_size: int = 5
    # 専門用語・人名などをスペース区切りで（認識しやすくなる）
    hotwords: str = ""
    # 0 = 自動
    cpu_threads: int = 0

    # 話者分離（pyannote.audio）
    diarization_model: str = "pyannote/speaker-diarization-community-1"
    # 登録済みの声とのコサイン類似度がこれ以上なら同一人物とみなす（要調整）
    speaker_match_threshold: float = 0.55

    # 検索用の埋め込み（ローカル）
    embedding_model: str = "cl-nagoya/ruri-v3-310m"
    embedding_query_prefix: str = "検索クエリ: "
    embedding_document_prefix: str = "検索文書: "
    chunk_chars: int = 400

    # Claude
    claude_model: str = "claude-opus-5-5"
    claude_effort: str = "high"

    @property
    def db_path(self) -> Path:
        return self.home / "meetminutes.db"

    @property
    def tmp_dir(self) -> Path:
        return self.home / "tmp"

    @property
    def config_path(self) -> Path:
        return self.home / "config.toml"


def load_settings(home: Path | str | None = None) -> Settings:
    settings = Settings(home=Path(home) if home else default_home())
    if settings.config_path.exists():
        data = tomllib.loads(settings.config_path.read_text(encoding="utf-8"))
        allowed = {f.name for f in fields(Settings)} - {"home"}
        for key, value in data.items():
            if key not in allowed:
                raise ValueError(f"{settings.config_path}: 不明な設定項目です: {key}")
            setattr(settings, key, value)
    return settings
