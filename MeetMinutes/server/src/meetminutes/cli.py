"""コマンドラインツール `meetminutes`。"""

from __future__ import annotations

import argparse
import getpass
import sys
from datetime import datetime
from pathlib import Path

from . import keystore
from .config import Settings, load_settings
from .db import connect
from .search import build_context, format_time, hybrid_search


def _open_db(settings: Settings, create: bool = False):
    if not settings.db_path.exists() and not create:
        raise SystemExit("DBがまだありません。先に `meetminutes init` を実行してください")
    key = keystore.get_db_key(create=create and not settings.db_path.exists())
    return connect(settings.db_path, key)


def _embedder(settings: Settings, required: bool):
    try:
        import sentence_transformers  # noqa: F401
    except ImportError:
        if required:
            raise
        print("（検索用の埋め込みモデルが未インストールのため、キーワード検索のみで行います）", file=sys.stderr)
        return None
    from .index import SentenceTransformerEmbedder

    return SentenceTransformerEmbedder(settings)


def _pipeline(settings: Settings, conn, ml: bool):
    from .pipeline import Pipeline
    from .summarize import ClaudeSummarizer

    transcriber = diarizer = None
    if ml:
        from .diarize import PyannoteDiarizer
        from .transcribe import WhisperTranscriber

        transcriber = WhisperTranscriber(settings)
        diarizer = PyannoteDiarizer(settings, keystore.get_secret(keystore.HF_TOKEN))
    return Pipeline(
        conn,
        settings,
        transcriber=transcriber,
        diarizer=diarizer,
        summarizer=ClaudeSummarizer(settings),
        embedder=_embedder(settings, required=False),
    )


def _resolve_meeting(conn, prefix: str) -> str:
    rows = conn.execute("SELECT id FROM meetings WHERE id LIKE ?", (prefix + "%",)).fetchall()
    if not rows:
        raise SystemExit(f"会議が見つかりません: {prefix}")
    if len(rows) > 1:
        raise SystemExit(f"IDが複数の会議に当てはまります。もう少し長く指定してください: {prefix}")
    return rows[0]["id"]


# ---------------------------------------------------------------------- commands
def cmd_init(args, settings: Settings) -> None:
    settings.home.mkdir(parents=True, exist_ok=True)
    existed = settings.db_path.exists()
    conn = _open_db(settings, create=True)
    conn.close()
    print(f"データフォルダ: {settings.home}")
    print("既存のDBを確認しました" if existed else "暗号化DBを作成しました（鍵は資格情報マネージャーに保存）")
    if not existed:
        print("重要: 鍵を失うとDBは読めません。`meetminutes secrets show db-key` で表示し、パスワード管理ツールなどに控えてください")


def cmd_secrets(args, settings: Settings) -> None:
    names = {"anthropic": keystore.ANTHROPIC_API_KEY, "hf-token": keystore.HF_TOKEN, "db-key": keystore.DB_KEY}
    name = names[args.name]
    if args.action == "set":
        current = keystore.get_secret(name)
        hint = "（登録済み。変えない場合は空のまま Enter）" if current else ""
        value = getpass.getpass(f"{args.name} を入力{hint}: ").strip()
        if not value:
            print("変更しませんでした" if current else "空のため登録しませんでした")
            return
        if name == keystore.DB_KEY and settings.db_path.exists():
            connect(settings.db_path, value).close()  # 鍵が正しいか確認
        keystore.set_secret(name, value)
        print("登録しました")
    else:
        value = keystore.get_secret(name)
        print(value if value else "（未登録）")


def cmd_process(args, settings: Settings) -> None:
    conn = _open_db(settings)
    pipeline = _pipeline(settings, conn, ml=True)
    started_at = datetime.fromisoformat(args.started_at).astimezone() if args.started_at else None
    meeting_id = pipeline.process(
        [Path(p) for p in args.files],
        started_at=started_at,
        memo=args.memo or "",
        num_speakers=args.num_speakers,
        delete_audio=args.delete_audio,
        summarize=not args.no_summary,
    )
    timings = conn.execute("SELECT timings FROM jobs WHERE meeting_id = ?", (meeting_id,)).fetchone()[0]
    print(f"\n完了: {meeting_id}")
    print(f"処理時間（秒）: {timings}")
    _show(conn, meeting_id, transcript=False)


def cmd_list(args, settings: Settings) -> None:
    conn = _open_db(settings)
    rows = conn.execute(
        "SELECT id, started_at, duration_sec, title, status FROM meetings ORDER BY started_at DESC LIMIT ?",
        (args.limit,),
    ).fetchall()
    for r in rows:
        print(f"{r['id'][:8]}  {r['started_at'][:16].replace('T', ' ')}  {format_time(r['duration_sec'] or 0)}"
              f"  [{r['status']}]  {r['title'] or '（無題）'}")


def _show(conn, meeting_id: str, transcript: bool) -> None:
    from .speakers import speaker_names

    m = conn.execute("SELECT * FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
    s = conn.execute("SELECT * FROM summaries WHERE meeting_id = ?", (meeting_id,)).fetchone()
    print(f"\n# {m['title'] or '（無題）'}")
    print(f"{m['started_at']}  長さ {format_time(m['duration_sec'] or 0)}  状態 {m['status']}  ID {m['id']}")
    if m["memo"]:
        print(f"メモ: {m['memo']}")

    names = speaker_names(conn, meeting_id)
    print("\n## 話者")
    for r in conn.execute("SELECT * FROM meeting_speakers WHERE meeting_id = ? ORDER BY label", (meeting_id,)):
        line = f"- {r['label']}: {names[r['label']]}"
        if r["speaker_id"] is None:
            line += "（未確定）"
            if r["hint_name"]:
                line += f"  候補: {r['hint_name']}（{r['hint_reason']}）"
        elif r["confidence"] is not None:
            line += f"（自動・類似度 {r['confidence']:.2f}）"
        print(line)

    if s:
        print(f"\n## 要約\n{s['summary_short']}\n\n{s['summary_detail']}")
    sections = [
        ("決定事項", "SELECT text FROM decisions WHERE meeting_id = ?", lambda r: r["text"]),
        ("ToDo", "SELECT * FROM action_items WHERE meeting_id = ?",
         lambda r: f"{'[x]' if r['done'] else '[ ]'} {r['task']}"
                   f"{'（' + r['owner_text'] + '）' if r['owner_text'] else ''}"
                   f"{' 期限 ' + r['due_date'] if r['due_date'] else ''}"),
        ("持ち越しの論点", "SELECT text FROM open_questions WHERE meeting_id = ?", lambda r: r["text"]),
        ("話題", "SELECT * FROM topics WHERE meeting_id = ? ORDER BY start_sec",
         lambda r: f"{format_time(r['start_sec'] or 0)} {r['title']}"),
    ]
    for heading, sql, fmt in sections:
        rows = conn.execute(sql, (meeting_id,)).fetchall()
        if rows:
            print(f"\n## {heading}")
            for r in rows:
                print(f"- {fmt(r)}")

    if transcript:
        print("\n## 全文")
        for r in conn.execute(
            "SELECT start_sec, label, text FROM segments WHERE meeting_id = ? ORDER BY start_sec", (meeting_id,)
        ):
            print(f"[{format_time(r['start_sec'])}] {names.get(r['label'], '不明')}: {r['text']}")


def cmd_show(args, settings: Settings) -> None:
    conn = _open_db(settings)
    _show(conn, _resolve_meeting(conn, args.meeting), transcript=args.transcript)


def cmd_speakers(args, settings: Settings) -> None:
    conn = _open_db(settings)
    for r in conn.execute(
        """SELECT s.display_name, s.is_me, count(v.id) AS n FROM speakers s
           LEFT JOIN voiceprints v ON v.speaker_id = s.id GROUP BY s.id ORDER BY s.display_name"""
    ):
        print(f"- {r['display_name']}{'（自分）' if r['is_me'] else ''}  声の登録 {r['n']}件")


def cmd_name(args, settings: Settings) -> None:
    from .speakers import assign_speaker

    conn = _open_db(settings)
    meeting_id = _resolve_meeting(conn, args.meeting)
    label = args.label.upper()
    if not label.startswith("SPEAKER_"):
        # 「話者1」→ SPEAKER_00 のように、番号でも指定できる
        labels = [r[0] for r in conn.execute(
            "SELECT label FROM meeting_speakers WHERE meeting_id = ? ORDER BY label", (meeting_id,))]
        try:
            label = labels[int(args.label.removeprefix("話者")) - 1]
        except (ValueError, IndexError):
            raise SystemExit(f"話者の指定が不正です: {args.label}（例: SPEAKER_00 または 1）") from None
    assign_speaker(conn, meeting_id, label, args.name)
    _pipeline(settings, conn, ml=False).reindex(meeting_id)
    print(f"{label} を「{args.name}」にしました（声を登録データに追加し、検索の索引を更新しました）")


def cmd_enroll(args, settings: Settings) -> None:
    from .diarize import PyannoteDiarizer
    from .pipeline import enroll_voice

    conn = _open_db(settings)
    diarizer = PyannoteDiarizer(settings, keystore.get_secret(keystore.HF_TOKEN))
    enroll_voice(conn, settings, diarizer, args.name, [Path(p) for p in args.files], is_me=args.me)
    print(f"「{args.name}」の声を登録しました")


def cmd_summarize(args, settings: Settings) -> None:
    conn = _open_db(settings)
    meeting_id = _resolve_meeting(conn, args.meeting)
    pipeline = _pipeline(settings, conn, ml=False)
    pipeline.summarize(meeting_id)
    pipeline.reindex(meeting_id)
    with conn:
        conn.execute("UPDATE meetings SET status = 'needs_review' WHERE id = ? AND status = 'error'", (meeting_id,))
        from .speakers import refresh_status

        refresh_status(conn, meeting_id)
    _show(conn, meeting_id, transcript=False)


def cmd_reindex(args, settings: Settings) -> None:
    conn = _open_db(settings)
    pipeline = _pipeline(settings, conn, ml=False)
    ids = ([r[0] for r in conn.execute("SELECT id FROM meetings")] if args.all
           else [_resolve_meeting(conn, args.meeting)])
    for meeting_id in ids:
        n = pipeline.reindex(meeting_id)
        print(f"{meeting_id[:8]}: {n}チャンク")


def cmd_search(args, settings: Settings) -> None:
    conn = _open_db(settings)
    hits = hybrid_search(conn, args.query, _embedder(settings, required=False), limit=args.limit)
    if not hits:
        print("見つかりませんでした")
    for h in hits:
        print(f"\n■ {h.started_at[:16].replace('T', ' ')}「{h.title or '無題'}」 {format_time(h.start_sec)}〜"
              f"  ({h.meeting_id[:8]})")
        print(h.text)


def cmd_ask(args, settings: Settings) -> None:
    from .summarize import ClaudeSummarizer

    conn = _open_db(settings)
    hits = hybrid_search(conn, args.question, _embedder(settings, required=False), limit=args.limit)
    if not hits:
        print("関連する記録が見つかりませんでした")
        return
    answer = ClaudeSummarizer(settings).answer(args.question, build_context(hits))
    print(answer)
    print("\n--- 出典 ---")
    for i, h in enumerate(hits, 1):
        print(f"[{i}] {h.started_at[:16].replace('T', ' ')}「{h.title or '無題'}」 {format_time(h.start_sec)}〜"
              f" ({h.meeting_id[:8]})")


def cmd_delete(args, settings: Settings) -> None:
    conn = _open_db(settings)
    meeting_id = _resolve_meeting(conn, args.meeting)
    title = conn.execute("SELECT title FROM meetings WHERE id = ?", (meeting_id,)).fetchone()[0]
    if not args.yes and input(f"「{title or '無題'}」({meeting_id[:8]}) を削除しますか？ [y/N] ").lower() != "y":
        print("中止しました")
        return
    with conn:
        conn.execute("DELETE FROM meetings WHERE id = ?", (meeting_id,))
    print("削除しました")


def cmd_delete_speaker(args, settings: Settings) -> None:
    conn = _open_db(settings)
    row = conn.execute("SELECT id FROM speakers WHERE display_name = ?", (args.name,)).fetchone()
    if row is None:
        raise SystemExit(f"人物が見つかりません: {args.name}")
    with conn:
        conn.execute("DELETE FROM speakers WHERE id = ?", (row["id"],))
    print(f"「{args.name}」と声の登録データを削除しました")


# ---------------------------------------------------------------------- main
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="meetminutes", description="会議の録音を文字起こし・要約して暗号化DBに保存する")
    p.add_argument("--home", help="データフォルダ（既定: %%LOCALAPPDATA%%\\MeetMinutes）")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="データフォルダと暗号化DBを作る").set_defaults(func=cmd_init)

    sp = sub.add_parser("secrets", help="APIキーなどの登録・表示")
    sp.add_argument("action", choices=["set", "show"])
    sp.add_argument("name", choices=["anthropic", "hf-token", "db-key"])
    sp.set_defaults(func=cmd_secrets)

    sp = sub.add_parser("process", help="音声ファイルを処理して保存する")
    sp.add_argument("files", nargs="+", help="音声ファイル（複数なら順に結合）")
    sp.add_argument("--started-at", help="録音の開始時刻（例: 2026-12-13T14:00）。省略時はファイルの更新時刻から推定")
    sp.add_argument("--memo", help="メモ（場所・相手など）")
    sp.add_argument("--num-speakers", type=int, help="話者の人数が分かっていれば指定")
    sp.add_argument("--delete-audio", action="store_true", help="処理が成功したら元の音声ファイルを削除する")
    sp.add_argument("--no-summary", action="store_true", help="Claude での要約をしない")
    sp.set_defaults(func=cmd_process)

    sp = sub.add_parser("list", help="会議の一覧")
    sp.add_argument("--limit", type=int, default=30)
    sp.set_defaults(func=cmd_list)

    sp = sub.add_parser("show", help="会議の詳細")
    sp.add_argument("meeting", help="会議ID（先頭の数文字でよい）")
    sp.add_argument("--transcript", action="store_true", help="全文も表示")
    sp.set_defaults(func=cmd_show)

    sub.add_parser("speakers", help="登録済みの人物の一覧").set_defaults(func=cmd_speakers)

    sp = sub.add_parser("name", help="会議の話者に名前を付ける（声も登録される）")
    sp.add_argument("meeting")
    sp.add_argument("label", help="SPEAKER_00 または番号（1, 2, ...）")
    sp.add_argument("name")
    sp.set_defaults(func=cmd_name)

    sp = sub.add_parser("enroll", help="1人で話している音声から声を登録する")
    sp.add_argument("name")
    sp.add_argument("files", nargs="+")
    sp.add_argument("--me", action="store_true", help="自分の声として登録")
    sp.set_defaults(func=cmd_enroll)

    sp = sub.add_parser("summarize", help="要約をやり直す（失敗したときや名前を付けた後）")
    sp.add_argument("meeting")
    sp.set_defaults(func=cmd_summarize)

    sp = sub.add_parser("reindex", help="検索の索引を作り直す")
    g = sp.add_mutually_exclusive_group(required=True)
    g.add_argument("meeting", nargs="?")
    g.add_argument("--all", action="store_true")
    sp.set_defaults(func=cmd_reindex)

    sp = sub.add_parser("search", help="過去の記録を検索")
    sp.add_argument("query")
    sp.add_argument("--limit", type=int, default=10)
    sp.set_defaults(func=cmd_search)

    sp = sub.add_parser("ask", help="過去の記録に質問する（RAG）")
    sp.add_argument("question")
    sp.add_argument("--limit", type=int, default=12)
    sp.set_defaults(func=cmd_ask)

    sp = sub.add_parser("delete", help="会議を削除")
    sp.add_argument("meeting")
    sp.add_argument("-y", "--yes", action="store_true")
    sp.set_defaults(func=cmd_delete)

    sp = sub.add_parser("delete-speaker", help="人物と声の登録データを削除")
    sp.add_argument("name")
    sp.set_defaults(func=cmd_delete_speaker)
    return p


def main(argv: list[str] | None = None) -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    settings = load_settings(args.home)
    args.func(args, settings)


if __name__ == "__main__":
    main()
