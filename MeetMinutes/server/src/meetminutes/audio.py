"""音声の変換（ffmpeg）と読み込み。"""

from __future__ import annotations

import shutil
import subprocess
import wave
from pathlib import Path

import numpy as np

SAMPLE_RATE = 16000


def _ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        raise RuntimeError("ffmpeg が見つかりません。インストールしてPATHを通してください（README参照）")
    return exe


def to_wav(inputs: list[Path], out: Path) -> None:
    """1つ以上の音声ファイルを順に結合し、16kHz・モノラル・16bitのwavにする。"""
    if not inputs:
        raise ValueError("音声ファイルが指定されていません")
    for p in inputs:
        if not Path(p).is_file():
            raise FileNotFoundError(p)
    cmd = [_ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
    for p in inputs:
        cmd += ["-i", str(p)]
    n = len(inputs)
    if n > 1:
        streams = "".join(f"[{i}:a]" for i in range(n))
        cmd += ["-filter_complex", f"{streams}concat=n={n}:v=0:a=1[a]", "-map", "[a]"]
    cmd += ["-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le", str(out)]
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg の変換に失敗しました: {result.stderr.strip()[:2000]}")


def load_wav(path: Path) -> tuple[np.ndarray, int]:
    """16bit PCMのwavを float32（-1〜1）のモノラル配列として読む。"""
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError("16bit PCMのwavのみ対応しています")
        sr = w.getframerate()
        channels = w.getnchannels()
        frames = w.readframes(w.getnframes())
    data = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return data, sr
