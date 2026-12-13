import numpy as np

from meetminutes.speakers import match_speakers


def test_matches_best_and_respects_threshold():
    a = np.array([1.0, 0.0, 0.0])
    b = np.array([0.0, 1.0, 0.0])
    meeting = {"S0": np.array([0.9, 0.1, 0.0]), "S1": np.array([0.0, 0.0, 1.0])}
    result = match_speakers(meeting, [("tanaka", a), ("sato", b)], threshold=0.6)
    assert set(result) == {"S0"}
    assert result["S0"].speaker_id == "tanaka"


def test_one_person_is_not_assigned_twice():
    a = np.array([1.0, 0.0])
    meeting = {"S0": np.array([1.0, 0.05]), "S1": np.array([1.0, 0.2])}
    result = match_speakers(meeting, [("tanaka", a)], threshold=0.5)
    assert list(result) == ["S0"]


def test_uses_best_of_multiple_voiceprints():
    meeting = {"S0": np.array([0.0, 1.0])}
    prints = [("tanaka", np.array([1.0, 0.0])), ("tanaka", np.array([0.1, 1.0]))]
    assert match_speakers(meeting, prints, threshold=0.9)["S0"].speaker_id == "tanaka"
