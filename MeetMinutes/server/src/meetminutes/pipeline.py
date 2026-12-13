"""処理パイプライン: 音声 → 文字起こし → 話者分離 → 話者の特定 → 要約 → 索引 → DB。"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

import sqlcipher3

from . import audio
from .config import Settings
from .db import from_blob, now_iso, to_blob
from .diarize import Diarizer
from .index import Embedder, Line, build_chunks
from .merge import merge_transcript
from .search import format_time
from .speakers import load_voiceprints, match_speakers, refresh_status, speaker_names
from .summarize import MeetingSummary, Summarizer
from .transcribe import Transcriber

Log = Callable[[str], None]


class Pipeline:
    def __init__(
        self,
        conn: sqlcipher3.Connection,
        settings: Settings,
        transcriber: Transcriber | None = None,
        diarizer: Diarizer | None = None,
        summarizer: Summarizer | None = None,
        embedder: Embedder | None = None,
        log: Log = print,
    ):
        self.conn = conn
        self.settings = settings
        self.transcriber = transcriber
        self.diarizer = diarizer
        self.summarizer = summarizer
        self.embedder = embedder
        self.log = log

    # ------------------------------------------------------------------ 全体
    def process(
        self,
        audio_paths: list[Path],
        started_at: datetime | None = None,
        memo: str = "",
        num_speakers: int | None = None,
        delete_audio: bool = False,
        summarize: bool = True,
    ) -> str:
        """音声を処理して会議として保存し、会議IDを返す。

        delete_audio=True なら、処理がすべて成功した後に元の音声ファイルを削除する。
        失敗した場合は再処理できるよう音声を残す。
        """
        if self.transcriber is None or self.diarizer is None:
            raise RuntimeError("文字起こしと話者分離のモデルが設定されていません")
        audio_paths = [Path(p) for p in audio_paths]
        meeting_id = str(uuid.uuid4())
        with self.conn:
            self.conn.execute(
                "INSERT INTO meetings(id, started_at, memo, status, created_at) VALUES (?, ?, ?, 'processing', ?)",
                (meeting_id, (started_at or datetime.now().astimezone()).isoformat(timespec="seconds"),
                 memo, now_iso()),
            )
            self._job(meeting_id, "convert", "running")

        self.settings.tmp_dir.mkdir(parents=True, exist_ok=True)
        wav = self.settings.tmp_dir / f"{meeting_id}.wav"
        timings: dict[str, float] = {}
        stage = "convert"
        try:
            t0 = time.perf_counter()
            audio.to_wav(audio_paths, wav)
            samples, sr = audio.load_wav(wav)
            duration = len(samples) / sr
            timings["convert"] = time.perf_counter() - t0
            if started_at is None:
                # 開始時刻が分からなければ、ファイルの更新時刻を終了時刻とみなす
                ended = datetime.fromtimestamp(max(p.stat().st_mtime for p in audio_paths)).astimezone()
                started_at = ended - timedelta(seconds=duration)
            ended_at = started_at + timedelta(seconds=duration)
            with self.conn:
                self.conn.execute(
                    "UPDATE meetings SET started_at = ?, ended_at = ?, duration_sec = ? WHERE id = ?",
                    (started_at.isoformat(timespec="seconds"), ended_at.isoformat(timespec="seconds"),
                     duration, meeting_id),
                )
            self.log(f"音声の長さ: {format_time(duration)}")

            stage = "transcribe"
            self._job(meeting_id, stage, "running", timings)
            self.log("文字起こし中…")
            t0 = time.perf_counter()
            last = [-1]

            def progress(frac: float) -> None:
                pct = int(frac * 100) // 10 * 10
                if pct > last[0]:
                    last[0] = pct
                    self.log(f"  文字起こし {pct}%")

            asr = self.transcriber.transcribe(wav, on_progress=progress)
            timings["transcribe"] = time.perf_counter() - t0
            self.log(f"  {len(asr)}区間 / {timings['transcribe']:.0f}秒")

            stage = "diarize"
            self._job(meeting_id, stage, "running", timings)
            self.log("話者分離中…")
            t0 = time.perf_counter()
            diar = self.diarizer.diarize(samples, sr, num_speakers=num_speakers)
            timings["diarize"] = time.perf_counter() - t0
            labels = sorted({t.label for t in diar.turns})
            self.log(f"  話者{len(labels)}人 / {timings['diarize']:.0f}秒")
            del samples

            stage = "merge"
            utterances = merge_transcript(asr, diar.turns)
            with self.conn:
                for label in labels:
                    emb = diar.embeddings.get(label)
                    self.conn.execute(
                        "INSERT INTO meeting_speakers(meeting_id, label, embedding) VALUES (?, ?, ?)",
                        (meeting_id, label, to_blob(emb) if emb is not None else None),
                    )
                self.conn.executemany(
                    "INSERT INTO segments(meeting_id, start_sec, end_sec, label, text) VALUES (?, ?, ?, ?, ?)",
                    [(meeting_id, u.start, u.end, u.label, u.text) for u in utterances],
                )

            stage = "identify"
            self._job(meeting_id, stage, "running", timings)
            self.identify(meeting_id)

            if summarize:
                stage = "summarize"
                self._job(meeting_id, stage, "running", timings)
                t0 = time.perf_counter()
                self.summarize(meeting_id)
                timings["summarize"] = time.perf_counter() - t0

            stage = "index"
            self._job(meeting_id, stage, "running", timings)
            t0 = time.perf_counter()
            self.reindex(meeting_id)
            timings["index"] = time.perf_counter() - t0

            with self.conn:
                self.conn.execute("UPDATE meetings SET status = 'needs_review' WHERE id = ?", (meeting_id,))
                refresh_status(self.conn, meeting_id)
                self._job(meeting_id, "done", "done", timings)
        except BaseException as e:
            with self.conn:
                self.conn.execute("UPDATE meetings SET status = 'error' WHERE id = ?", (meeting_id,))
                self._job(meeting_id, stage, "failed", timings, error=f"{type(e).__name__}: {e}")
            raise
        finally:
            wav.unlink(missing_ok=True)

        if delete_audio:
            for p in audio_paths:
                p.unlink(missing_ok=True)
            self.log("元の音声ファイルを削除しました")
        return meeting_id

    # ------------------------------------------------------------------ 各段階
    def identify(self, meeting_id: str) -> None:
        """名前が未確定の話者を、登録済みの声と照合して自動で割り当てる。"""
        rows = self.conn.execute(
            "SELECT label, embedding FROM meeting_speakers WHERE meeting_id = ? AND speaker_id IS NULL AND embedding IS NOT NULL",
            (meeting_id,),
        ).fetchall()
        embeddings = {r["label"]: from_blob(r["embedding"]) for r in rows}
        matches = match_speakers(embeddings, load_voiceprints(self.conn), self.settings.speaker_match_threshold)
        with self.conn:
            for label, m in matches.items():
                self.conn.execute(
                    "UPDATE meeting_speakers SET speaker_id = ?, confidence = ? WHERE meeting_id = ? AND label = ?",
                    (m.speaker_id, m.score, meeting_id, label),
                )
        names = speaker_names(self.conn, meeting_id)
        for label, m in matches.items():
            self.log(f"  {label} → {names[label]}（類似度 {m.score:.2f}）")

    def transcript_text(self, meeting_id: str) -> str:
        names = speaker_names(self.conn, meeting_id)
        rows = self.conn.execute(
            "SELECT start_sec, label, text FROM segments WHERE meeting_id = ? ORDER BY start_sec", (meeting_id,)
        ).fetchall()
        return "\n".join(
            f"[{format_time(r['start_sec'])}] {names.get(r['label'], '不明')} ({r['label'] or '-'}): {r['text']}"
            for r in rows
        )

    def summarize(self, meeting_id: str) -> MeetingSummary:
        if self.summarizer is None:
            raise RuntimeError("要約の設定がありません")
        meeting = self.conn.execute("SELECT * FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
        info = f"会議の日時: {meeting['started_at']}（長さ {format_time(meeting['duration_sec'] or 0)}）"
        if meeting["memo"]:
            info += f"\nメモ: {meeting['memo']}"
        self.log("Claude で要約中…")
        summary, model = self.summarizer.summarize(self.transcript_text(meeting_id), info)

        with self.conn:
            for table in ("decisions", "action_items", "open_questions", "topics", "tags"):
                self.conn.execute(f"DELETE FROM {table} WHERE meeting_id = ?", (meeting_id,))
            self.conn.execute(
                """INSERT OR REPLACE INTO summaries(meeting_id, summary_short, summary_detail, raw_json, model, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (meeting_id, summary.summary_short, summary.summary_detail,
                 summary.model_dump_json(), model, now_iso()),
            )
            self.conn.execute("UPDATE meetings SET title = ? WHERE id = ?", (summary.title, meeting_id))
            self.conn.executemany("INSERT INTO decisions(meeting_id, text) VALUES (?, ?)",
                                  [(meeting_id, d) for d in summary.decisions])
            self.conn.executemany(
                "INSERT INTO action_items(meeting_id, task, owner_text, due_date) VALUES (?, ?, ?, ?)",
                [(meeting_id, a.task, a.owner or None, a.due or None) for a in summary.action_items],
            )
            self.conn.executemany("INSERT INTO open_questions(meeting_id, text) VALUES (?, ?)",
                                  [(meeting_id, q) for q in summary.open_questions])
            self.conn.executemany(
                "INSERT INTO topics(meeting_id, title, start_sec, end_sec) VALUES (?, ?, ?, ?)",
                [(meeting_id, t.title, t.start_sec, t.end_sec) for t in summary.topics],
            )
            self.conn.executemany("INSERT OR IGNORE INTO tags(meeting_id, tag) VALUES (?, ?)",
                                  [(meeting_id, t) for t in summary.tags])
            for hint in summary.speaker_hints:
                self.conn.execute(
                    "UPDATE meeting_speakers SET hint_name = ?, hint_reason = ? WHERE meeting_id = ? AND label = ? AND speaker_id IS NULL",
                    (hint.guessed_name, hint.reason, meeting_id, hint.label),
                )
            # 明らかな誤変換を発言の本文に反映する（検索でヒットしやすくする）
            for fix in summary.transcript_fixes:
                if fix.original and fix.original != fix.corrected:
                    self.conn.execute(
                        "UPDATE segments SET text = replace(text, ?, ?) WHERE meeting_id = ?",
                        (fix.original, fix.corrected, meeting_id),
                    )
        self.log(f"  タイトル: {summary.title}")
        return summary

    def reindex(self, meeting_id: str) -> int:
        """検索用のチャンクを作り直す（話者名を変えたときにも呼ぶ）。"""
        names = speaker_names(self.conn, meeting_id)
        rows = self.conn.execute(
            "SELECT start_sec, end_sec, label, text FROM segments WHERE meeting_id = ? ORDER BY start_sec",
            (meeting_id,),
        ).fetchall()
        lines = [Line(r["start_sec"], r["end_sec"], names.get(r["label"], "不明"), r["text"]) for r in rows]
        chunks = build_chunks(lines, self.settings.chunk_chars)
        vectors = None
        if self.embedder is not None and chunks:
            title = self.conn.execute("SELECT title FROM meetings WHERE id = ?", (meeting_id,)).fetchone()[0]
            header = f"{title}\n" if title else ""
            vectors = self.embedder.embed_documents([header + c.text for c in chunks])
        with self.conn:
            self.conn.execute("DELETE FROM chunks WHERE meeting_id = ?", (meeting_id,))
            self.conn.executemany(
                "INSERT INTO chunks(meeting_id, start_sec, end_sec, text, embedding) VALUES (?, ?, ?, ?, ?)",
                [
                    (meeting_id, c.start, c.end, c.text, to_blob(vectors[i]) if vectors is not None else None)
                    for i, c in enumerate(chunks)
                ],
            )
        return len(chunks)

    # ------------------------------------------------------------------ 補助
    def _job(
        self,
        meeting_id: str,
        stage: str,
        status: str,
        timings: dict[str, float] | None = None,
        error: str | None = None,
    ) -> None:
        self.conn.execute(
            """INSERT INTO jobs(meeting_id, stage, status, error, timings, updated_at) VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(meeting_id) DO UPDATE SET stage = excluded.stage, status = excluded.status,
               error = excluded.error, timings = excluded.timings, updated_at = excluded.updated_at""",
            (meeting_id, stage, status, error,
             json.dumps({k: round(v, 1) for k, v in (timings or {}).items()}), now_iso()),
        )
        self.conn.commit()


def enroll_voice(
    conn: sqlcipher3.Connection,
    settings: Settings,
    diarizer: Diarizer,
    name: str,
    audio_paths: list[Path],
    is_me: bool = False,
) -> str:
    """1人だけが話している音声から声を登録する。"""
    from .speakers import add_voiceprint, get_or_create_speaker

    settings.tmp_dir.mkdir(parents=True, exist_ok=True)
    wav = settings.tmp_dir / f"enroll-{uuid.uuid4()}.wav"
    try:
        audio.to_wav([Path(p) for p in audio_paths], wav)
        samples, sr = audio.load_wav(wav)
    finally:
        wav.unlink(missing_ok=True)
    result = diarizer.diarize(samples, sr, num_speakers=1)
    if not result.embeddings:
        raise RuntimeError("声の特徴を取り出せませんでした。もう少し長く（30秒以上）話した音声を使ってください")
    embedding = next(iter(result.embeddings.values()))
    with conn:
        speaker_id = get_or_create_speaker(conn, name, is_me=is_me)
        add_voiceprint(conn, speaker_id, embedding, None)
    return speaker_id
