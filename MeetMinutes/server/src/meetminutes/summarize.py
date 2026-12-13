"""Claude APIによる要約・抽出（構造化出力）と、RAGの回答作成。

Claude に送るのはテキストだけ。音声や声の埋め込みは送らない。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, Protocol

from pydantic import BaseModel

from .config import Settings

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class ActionItem(BaseModel):
    task: str
    owner: str
    due: str


class Topic(BaseModel):
    title: str
    start_sec: float
    end_sec: float


class SpeakerHint(BaseModel):
    label: str
    guessed_name: str
    reason: str


class TranscriptFix(BaseModel):
    original: str
    corrected: str


class MeetingSummary(BaseModel):
    title: str
    summary_short: str
    summary_detail: str
    decisions: list[str]
    action_items: list[ActionItem]
    open_questions: list[str]
    topics: list[Topic]
    tags: list[str]
    speaker_hints: list[SpeakerHint]
    transcript_fixes: list[TranscriptFix]


def _obj(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


_STR = {"type": "string"}
_NUM = {"type": "number"}


def _arr(items: dict[str, Any]) -> dict[str, Any]:
    return {"type": "array", "items": items}


SUMMARY_SCHEMA = _obj(
    {
        "title": _STR,
        "summary_short": _STR,
        "summary_detail": _STR,
        "decisions": _arr(_STR),
        "action_items": _arr(_obj({"task": _STR, "owner": _STR, "due": _STR})),
        "open_questions": _arr(_STR),
        "topics": _arr(_obj({"title": _STR, "start_sec": _NUM, "end_sec": _NUM})),
        "tags": _arr(_STR),
        "speaker_hints": _arr(_obj({"label": _STR, "guessed_name": _STR, "reason": _STR})),
        "transcript_fixes": _arr(_obj({"original": _STR, "corrected": _STR})),
    }
)

SUMMARY_SYSTEM = """\
あなたは会議や会話の記録係です。自動文字起こしされた日本語の会話から、後で読み返して役立つ記録を作ります。

入力の各行は「[経過時間] 話者名 (話者ラベル): 発言」です。文字起こしには誤変換が含まれます。

出力の各項目の書き方:
- title: 内容がひと目で分かる短いタイトル（30字以内）。
- summary_short: 3行以内の要約。
- summary_detail: 話題ごとに見出しを付けた詳しい要約（Markdown）。誰が何を言ったかが重要な箇所は話者名を書く。
- decisions: 会話の中で決まったこと。決まっていないことは入れない。
- action_items: 誰かがやると言ったこと、頼まれたこと。owner は話者名（分からなければ空文字）。due は期限が言及されていれば会議の日付を基準に YYYY-MM-DD で、無ければ空文字。
- open_questions: 結論が出ずに持ち越された論点。
- topics: 話題の区切り。start_sec と end_sec は経過時間の秒数。
- tags: 検索に役立つキーワード（5個程度）。
- speaker_hints: 名前が「話者1」のように未確定の話者について、会話の中に名前を示す強い手がかり（呼びかけ、自己紹介など）がある場合だけ挙げる。label は話者ラベル（SPEAKER_00 など）。
- transcript_fixes: 明らかな誤変換だけ、原文に現れるとおりの文字列と修正後を挙げる（最大30件）。自信が無いものは入れない。

会話に無いことは書かないこと。該当する内容が無い項目は空の配列にすること。"""

ASK_SYSTEM = """\
あなたは、ユーザー本人の過去の会議・会話の記録を検索して質問に答えるアシスタントです。
与えられた抜粋だけを根拠に、日本語で簡潔に答えてください。
根拠にした抜粋は、文末に [1] のように番号で示してください。
抜粋から答えが分からない場合は、推測せずに「記録からは分かりませんでした」と答えてください。"""


class SummaryError(RuntimeError):
    pass


class Summarizer(Protocol):
    def summarize(self, transcript: str, meeting_info: str) -> tuple[MeetingSummary, str]: ...
    def answer(self, question: str, context: str) -> str: ...


def _default_client():
    import anthropic

    from .keystore import ANTHROPIC_API_KEY, get_secret

    key = get_secret(ANTHROPIC_API_KEY)
    # キーが無ければ SDK が `ant auth login` のプロファイルなどを探す
    return anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()


class ClaudeSummarizer:
    def __init__(self, settings: Settings, client_factory: Callable[[], Any] = _default_client):
        self.settings = settings
        self._client_factory = client_factory
        self._client = None

    @property
    def client(self):
        if self._client is None:
            self._client = self._client_factory()
        return self._client

    def _run(self, system: str, user: str, output_format: dict[str, Any] | None):
        output_config: dict[str, Any] = {"effort": self.settings.claude_effort}
        if output_format is not None:
            output_config["format"] = output_format
        with self.client.beta.messages.stream(
            model=self.settings.claude_model,
            max_tokens=32000,
            betas=[FALLBACK_BETA],
            # 安全分類器に断られた場合、推奨モデルでサーバー側が自動で再実行する
            fallbacks="default",
            thinking={"type": "adaptive"},
            output_config=output_config,
            system=system,
            messages=[{"role": "user", "content": user}],
        ) as stream:
            message = stream.get_final_message()
        if message.stop_reason == "refusal":
            raise SummaryError("Claude が処理を断りました（refusal）")
        if message.stop_reason == "max_tokens":
            raise SummaryError("出力が上限に達して途中で切れました")
        text = "".join(b.text for b in message.content if b.type == "text")
        return text, message.model

    def summarize(self, transcript: str, meeting_info: str) -> tuple[MeetingSummary, str]:
        user = f"{meeting_info}\n\n<transcript>\n{transcript}\n</transcript>"
        text, model = self._run(
            SUMMARY_SYSTEM, user, {"type": "json_schema", "schema": SUMMARY_SCHEMA}
        )
        try:
            return MeetingSummary.model_validate(json.loads(text)), model
        except (json.JSONDecodeError, ValueError) as e:
            raise SummaryError(f"要約の結果を読み取れませんでした: {e}") from e

    def answer(self, question: str, context: str) -> str:
        user = f"<excerpts>\n{context}\n</excerpts>\n\n質問: {question}"
        text, _ = self._run(ASK_SYSTEM, user, None)
        return text.strip()
