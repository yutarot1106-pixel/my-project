import json

import pytest

from meetminutes.summarize import FALLBACK_BETA, ClaudeSummarizer, SummaryError

from conftest import fake_stream_client, sample_summary


def test_summarize_request_shape_and_parse(settings):
    client, calls = fake_stream_client(sample_summary().model_dump_json())
    summary, model = ClaudeSummarizer(settings, lambda: client).summarize("[00:00:00] 話者1: こんにちは", "日時")
    assert summary.title == "予算会議の準備" and model == "claude-opus-5-5"
    req = calls[0]
    assert req["model"] == "claude-opus-5-5"
    assert req["fallbacks"] == "default" and FALLBACK_BETA in req["betas"]
    assert req["thinking"] == {"type": "adaptive"}
    assert req["output_config"]["format"]["type"] == "json_schema"
    assert "temperature" not in req
    assert "こんにちは" in req["messages"][0]["content"]


def test_refusal_raises(settings):
    client, _ = fake_stream_client("", stop_reason="refusal")
    with pytest.raises(SummaryError):
        ClaudeSummarizer(settings, lambda: client).summarize("x", "y")


def test_invalid_json_raises(settings):
    client, _ = fake_stream_client(json.dumps({"title": "x"}))
    with pytest.raises(SummaryError):
        ClaudeSummarizer(settings, lambda: client).summarize("x", "y")


def test_answer_has_no_output_format(settings):
    client, calls = fake_stream_client("答えです [1]")
    assert ClaudeSummarizer(settings, lambda: client).answer("q", "ctx") == "答えです [1]"
    assert "format" not in calls[0]["output_config"]
