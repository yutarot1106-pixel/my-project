from meetminutes.diarize import Turn
from meetminutes.merge import merge_transcript
from meetminutes.transcribe import AsrSegment, Word

from conftest import words


def test_splits_segment_when_speaker_changes_mid_segment():
    ws = words(0.0, "はいそうです")  # 0〜3秒
    seg = AsrSegment(0.0, 3.0, "はいそうです", ws)
    turns = [Turn(0.0, 1.0, "A"), Turn(1.0, 3.0, "B")]
    out = merge_transcript([seg], turns)
    assert [(u.label, u.text) for u in out] == [("A", "はい"), ("B", "そうです")]


def test_merges_consecutive_same_speaker_segments():
    s1 = AsrSegment(0.0, 1.0, "あ", [Word(0.0, 1.0, "あ")])
    s2 = AsrSegment(1.5, 2.5, "い", [Word(1.5, 2.5, "い")])
    s3 = AsrSegment(10.0, 11.0, "う", [Word(10.0, 11.0, "う")])
    out = merge_transcript([s1, s2, s3], [Turn(0.0, 20.0, "A")])
    assert [(u.text, u.start, u.end) for u in out] == [("あい", 0.0, 2.5), ("う", 10.0, 11.0)]


def test_word_outside_turns_uses_nearby_speaker():
    seg = AsrSegment(5.2, 5.6, "ええ", [Word(5.2, 5.6, "ええ")])
    out = merge_transcript([seg], [Turn(0.0, 5.0, "A"), Turn(8.0, 9.0, "B")])
    assert out[0].label == "A"


def test_no_turns_gives_unknown_label():
    seg = AsrSegment(0.0, 1.0, "テスト", [])
    out = merge_transcript([seg], [])
    assert out[0].label is None and out[0].text == "テスト"


def test_ascii_words_get_space_when_merged():
    s1 = AsrSegment(0.0, 1.0, "OK", [Word(0.0, 1.0, "OK")])
    s2 = AsrSegment(1.2, 2.0, "Google", [Word(1.2, 2.0, "Google")])
    out = merge_transcript([s1, s2], [Turn(0.0, 3.0, "A")])
    assert out[0].text == "OK Google"
