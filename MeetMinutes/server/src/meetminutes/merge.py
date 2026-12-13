"""文字起こしの結果と話者分離の結果を突き合わせ、「誰が・いつ・何を言ったか」を作る。"""

from __future__ import annotations

import bisect
from dataclasses import dataclass

from .diarize import Turn
from .transcribe import AsrSegment, Word


@dataclass
class Utterance:
    start: float
    end: float
    label: str | None
    text: str


class _TurnIndex:
    """時刻から話者区間を引くための索引（区間は開始時刻順・重なりなしを想定）。"""

    def __init__(self, turns: list[Turn], nearest_within: float = 1.0):
        self.turns = sorted(turns, key=lambda t: t.start)
        self.starts = [t.start for t in self.turns]
        self.nearest_within = nearest_within

    def label_for(self, start: float, end: float) -> str | None:
        if not self.turns:
            return None
        idx = bisect.bisect_left(self.starts, end)
        best_label, best_overlap = None, 0.0
        j = idx - 1
        while j >= 0:
            t = self.turns[j]
            if t.end <= start:
                break
            overlap = min(end, t.end) - max(start, t.start)
            if overlap > best_overlap:
                best_label, best_overlap = t.label, overlap
            j -= 1
        if best_label is not None:
            return best_label
        # 重なる区間が無い（話者分離が拾わなかった短い発声など）→ 近い区間の話者
        mid = (start + end) / 2
        best_dist = self.nearest_within
        for k in (idx - 1, idx):
            if 0 <= k < len(self.turns):
                t = self.turns[k]
                dist = max(t.start - mid, mid - t.end, 0.0)
                if dist <= best_dist:
                    best_label, best_dist = t.label, dist
        return best_label


def _join(a: str, b: str) -> str:
    """日本語はそのまま連結し、英数字どうしが接する場合だけ空白を入れる。"""
    if not a:
        return b
    if not b:
        return a
    if a[-1].isascii() and a[-1].isalnum() and b[0].isascii() and b[0].isalnum():
        return a + " " + b
    return a + b


def merge_transcript(
    segments: list[AsrSegment],
    turns: list[Turn],
    max_gap: float = 1.0,
    max_len: float = 60.0,
) -> list[Utterance]:
    """単語ごとに話者を割り当て、同じ話者の連続した発言をまとめる。

    max_gap: 同じ話者の発言をつなげる最大の間（秒）
    max_len: 1つの発言のまとまりの最大長（秒）
    """
    index = _TurnIndex(turns)
    out: list[Utterance] = []

    for seg in segments:
        units = seg.words or [Word(seg.start, seg.end, seg.text)]
        labels = [index.label_for(w.start, w.end) for w in units]
        # 話者が決まらなかった単語は、同じ区間内の前後の話者で埋める
        known = [lab for lab in labels if lab is not None]
        fill = known[0] if known else None
        for i, lab in enumerate(labels):
            if lab is None:
                labels[i] = fill
            else:
                fill = lab

        run_words: list[Word] = []
        run_label: str | None = None
        runs: list[tuple[str | None, list[Word]]] = []
        for w, lab in zip(units, labels):
            if run_words and lab != run_label:
                runs.append((run_label, run_words))
                run_words = []
            run_label = lab
            run_words.append(w)
        if run_words:
            runs.append((run_label, run_words))

        for label, words in runs:
            text = "".join(w.text for w in words).strip()
            if not text:
                continue
            start, end = words[0].start, words[-1].end
            prev = out[-1] if out else None
            if (
                prev is not None
                and prev.label == label
                and start - prev.end <= max_gap
                and end - prev.start <= max_len
            ):
                prev.text = _join(prev.text, text)
                prev.end = max(prev.end, end)
            else:
                out.append(Utterance(start, end, label, text))
    return out
