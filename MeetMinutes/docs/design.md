# MeetMinutes 設計書（v0.3 ドラフト）

会議や突発的な会話をスマホで録音し、自宅PCで「文字起こし → 話者分離 → 話者の特定 → 要約 → DB保存 → 検索・RAG」まで処理する個人用アプリ。

最終更新: 2026-12-13（v0.3: PCのスペックとAndroidの端末情報を反映）

---

## 0. 決定事項

| 項目 | 決定 |
|---|---|
| スマホ | Android 17 / Xperia（型番 XQ-FE44） |
| 処理するPC | Windows 11 Pro / Intel Core Ultra 9 386H（16コア）/ メモリ32GB / Intel内蔵GPU（＋NPU）→ まずCPUで処理し、必要に応じてOpenVINOでGPU・NPUを使って加速する |
| 文字起こし・話者分離 | ローカルのPython（音声をPCの外に出さない） |
| 要約・抽出・RAGの回答 | Claude API（送るのはテキストだけ） |
| 通信 | Tailscale（自分の端末どうしだけのVPN。ポートは開けない） |
| PCの暗号化 | BitLocker（Windows 11 Proなので利用可能） |
| DBの暗号化 | SQLCipher（暗号化されたSQLite） |
| 音声ファイル | PCへの送信が確認できたらスマホから自動削除。PCでも処理が成功したら削除し、テキストだけ残す |
| 利用シーン | 不定期の会議と、突発的に始まる会話。長さもばらばら |

---

## 1. システム構成

```
┌──────────── Android アプリ ────────────┐
│ ・録音ボタン / クイック設定タイル / ウィジェット │
│ ・フォアグラウンドサービスで録音（画面が消えても継続）│
│ ・送信キュー（PCに届くまでリトライ）          │
│ ・送信が確認できたら端末の音声を削除          │
│ ・閲覧 / 話者の名前付け / 検索 / 質問        │
└───────────────┬────────────────────────┘
                │ HTTPS相当（Tailscale WireGuard）＋Bearerトークン
                ▼
┌──────────── Windows PC（Python） ─────────────┐
│ FastAPI（TailscaleのIPだけで待ち受け）          │
│   │                                          │
│   ├─ ジョブキュー（DBのjobsテーブル＋ワーカー1本）│
│   │    ① ffmpeg   m4a → 16kHzモノラルwav       │
│   │    ② 文字起こし faster-whisper＋kotoba-whisper │
│   │    ③ 話者分離  pyannote.audio              │
│   │    ④ 統合      発言と話者区間の重なりで紐付け │
│   │    ⑤ 話者の特定 声の埋め込み → 登録済みの声と照合│
│   │    ⑥ 要約・抽出 Claude API（構造化出力）  ← 外部はここだけ│
│   │    ⑦ 検索用の索引 チャンク化＋ローカル埋め込み＋FTS5 │
│   │    ⑧ 音声を削除                             │
│   │                                          │
│   └─ SQLCipher DB（BitLockerのドライブ上）       │
│        RAG: 検索（キーワード＋ベクトル）→ Claudeが回答 │
└──────────────────────────────────────────────┘
```

PCが電源オフのときは、録音はスマホの送信キューにたまり、PCが起動してTailscaleでつながった時点で自動送信される。

---

## 2. Android アプリ

### 2.1 技術選定
- **Kotlin＋Jetpack Compose（ネイティブ）**: Androidだけなので、バックグラウンド録音・クイック設定タイル・ウィジェットを確実に作れるネイティブを選ぶ。
- 録音: `MediaRecorder`（AAC / m4a、16kHz、モノラル、32〜64kbps → 1時間でおよそ15〜30MB）
- 送信: `WorkManager`（ネットワーク条件付き、指数バックオフでリトライ）
- 秘密情報: APIトークンは Android Keystore に保存
- 画面ロック: `BiometricPrompt`（アプリ起動時）
- 対象のAndroid: 自分の端末専用なので `minSdk` は高め（34）、`targetSdk` は最新にする

### 2.2 突発的な会話をすぐ録るための入口
1. **クイック設定タイル**（画面上部から引き下ろす「録音」ボタン）: ロック画面からでも1タップ
2. **ホーム画面のウィジェット**
3. **アプリ内の大きな録音ボタン**
4. 録音中は**常駐通知**に経過時間と「停止」ボタンを表示

**実装上の注意（Android 14以降の制約）**: マイクを使うフォアグラウンドサービスは、アプリが画面の裏にいる状態からは起動できない。そのため、タイルやウィジェットを押したら、**一瞬だけ透明な画面（Activity）を開き、そこから録音サービスを起動する**。タイルからの画面起動は `startActivityAndCollapse(PendingIntent)` を使う。

**Xperia固有の注意**: 省電力機能（STAMINAモードや電池の最適化）がバックグラウンドの処理を止めることがある。初回起動時に「このアプリを電池の最適化の対象から外す」設定へ案内する。

### 2.3 録音の仕様
- フォアグラウンドサービス（`foregroundServiceType="microphone"`）で録音し、画面OFFやほかのアプリの使用中も継続する
- **10分ごとにファイルを区切って保存**する。アプリが落ちたり電池が切れたりしても、それまでの分は残る。PC側で結合する
- メタデータ: 録音の開始・終了時刻（タイムゾーン付きISO8601）、端末ID、任意のメモ／タイトル
- 保存先はアプリ専用領域（ほかのアプリからは読めない）

### 2.4 送信と削除
1. 録音が終わったら送信キューに入れる
2. PCへアップロードし、ファイルのSHA-256ハッシュを一緒に送る
3. PCが受信してハッシュが一致したら `200 OK` を返す
4. **OKを受け取った時点で端末からファイルを削除する**
5. 失敗した場合は残したままリトライする（PCがオフでも録音は失われない）

### 2.5 画面
| 画面 | 内容 |
|---|---|
| ホーム | 録音ボタン、送信待ちの件数、処理中の会議 |
| 会議一覧 | 日時・タイトル・長さ・参加者・処理状態 |
| 会議の詳細 | 要約（短い版／詳細版）、決定事項、ToDo、話題の区切り、話者付きの全文 |
| 話者の確認 | 「話者1は誰？」と名前を選ぶか新しく登録する（一度教えれば次回から自動） |
| 検索 | キーワード＋意味検索で、該当する会議の該当箇所へ飛ぶ |
| 質問（RAG） | 「先月◯◯について誰が何て言ってた？」→ 出典（会議・時刻）付きで回答 |
| 設定 | PCのアドレス、トークン、録音の音質、生体認証 |

---

## 3. PC側（Python サーバー）

### 3.1 実行環境
- Windows 10/11、Python 3.11 または 3.12
- 主なライブラリ: `fastapi`、`uvicorn`、`faster-whisper`、`pyannote.audio`、`torch`（CPU版）、`sentence-transformers`、`sqlcipher3`、`keyring`、`anthropic`
- 外部ツール: `ffmpeg`
- Windowsのサービスとして常駐させる（NSSMまたはタスクスケジューラ）

### 3.2 処理パイプラインの詳細

| # | 段階 | 技術 | 備考 |
|---|---|---|---|
| 1 | 変換・結合 | ffmpeg | 区切られたファイルを結合し、16kHzモノラルのwavにする |
| 2 | 文字起こし | faster-whisper＋`kotoba-whisper-v2.0-faster` | CPUでint8。VADで無音を飛ばす。単語ごとのタイムスタンプも取る |
| 3 | 話者分離 | pyannote.audio（speaker-diarization 3.1以降） | 最初のモデル取得にだけHugging Faceのトークンが必要。処理は完全にローカル |
| 4 | 統合 | 自前の処理 | 各発言を、時間がいちばん重なる話者区間に割り当てる |
| 5 | 話者の特定 | 話者ごとの声の埋め込み（pyannoteの埋め込みモデル） | 登録済みの声とのコサイン類似度がしきい値以上なら自動で名前を付け、それ以外は「未確認」としてアプリで確認する |
| 6 | 要約・抽出 | Claude API | §4 |
| 7 | 索引づくり | チャンク化＋日本語の埋め込みモデル（ruriなど）＋FTS5 | §5 |
| 8 | 後片付け | ― | 成功したら音声を削除。失敗したらリトライ用に最大7日保持して、その後削除 |

**処理時間の目安（Core Ultra 9 386H のCPU 16コア、1時間の音声）**: 文字起こしで10〜25分、話者分離で5〜10分ほど（推定）。実際のPCで計測して確定させる（マイルストーン1）。
処理は急がないのでキューで順番に流し、終わったらスマホに通知する。遅すぎる場合の選択肢:
- **OpenVINO**（Intel製の推論エンジン）で、内蔵GPUやNPUを使って文字起こしを速くする
- whisper.cpp（OpenVINOまたはVulkanで加速）に切り替える
- 文字起こしだけ小さいモデルにして、誤変換はClaudeの後処理で補正する

メモリが32GBあるので、文字起こし・話者分離・埋め込みの各モデルを同時に読み込んでも余裕がある。

### 3.3 話者の特定の流れ
1. 初回は全員が「未確認（話者1、話者2…）」になる
2. アプリで「話者1＝自分」「話者2＝田中さん」と名前を付ける
3. その会議の声の埋め込みを `voiceprints` に保存する（同じ人の埋め込みが増えるほど精度が上がる）
4. 次の会議からは自動で照合し、自信がないときだけ確認を求める
5. 補助として、Claudeが文脈から推測した名前の候補（「田中さんどう思う？」の直後に話した人、など）を確認画面に出す
6. **まず自分の声を登録しておく**と、最初から「自分／それ以外」が分かれる

---

## 4. Claude API の使い方

- モデル: `claude-opus-5-5`（既定）。思考は adaptive、`effort` は明示的に指定する
- 入力: 話者名と時刻つきの全文（例: `[00:12:34] 田中: 〜`）
  - 1時間の会話はおよそ2〜4万トークン。コンテキスト上限は100万トークンなので、分割せずに一度で渡せる
- 出力: **構造化出力（JSONスキーマ）**で毎回同じ形にする

```json
{
  "title": "自動でつけるタイトル",
  "summary_short": "3行要約",
  "summary_detail": "詳細な要約（Markdown）",
  "decisions": ["決定事項..."],
  "action_items": [{"task": "...", "owner": "田中", "due": "2026-12-20 または null"}],
  "open_questions": ["未解決の論点..."],
  "topics": [{"title": "...", "start_sec": 0, "end_sec": 600}],
  "tags": ["..."],
  "speaker_hints": [{"label": "SPEAKER_01", "guessed_name": "田中", "reason": "..."}],
  "transcript_fixes": [{"original": "誤変換", "corrected": "修正後"}]
}
```

- **費用の目安**: 1時間の会議1件あたり、入力が約3万トークン×$4/100万トークン＋出力が約3千トークン×$20/100万トークンで、**およそ$0.2（30円前後）**
- RAGの回答: 検索で見つかった上位のチャンク（会議の日時・話者・時刻つき）を渡し、出典つきで答えさせる
- APIキーはPCの Windows資格情報マネージャー（`keyring`）に保存し、スマホには置かない
- Claudeの判断で回答が断られた場合（stop_reasonが `refusal`）に、別のモデルで再実行する設定（server-side fallback）を実装時に入れる

---

## 5. データベース（SQLCipher）

### 5.1 テーブル

※実装の正式なスキーマは `server/src/meetminutes/db.py`。以下は概要（実装では `open_questions` テーブルと、話者の候補名 `hint_name` などを追加している）。

```sql
-- 会議（録音1回 = 1件）
meetings(
  id TEXT PRIMARY KEY,            -- UUID
  started_at TEXT NOT NULL,       -- ISO8601（タイムゾーン付き）
  ended_at TEXT,
  duration_sec REAL,
  title TEXT,
  memo TEXT,
  status TEXT NOT NULL,           -- uploaded / processing / needs_review / done / error
  created_at TEXT NOT NULL
)

-- 人物
speakers(
  id TEXT PRIMARY KEY,
  display_name TEXT NOT NULL,
  is_me INTEGER DEFAULT 0,
  created_at TEXT NOT NULL
)

-- 声の埋め込み（1人につき複数件）
voiceprints(
  id TEXT PRIMARY KEY,
  speaker_id TEXT REFERENCES speakers(id) ON DELETE CASCADE,
  embedding BLOB NOT NULL,        -- float32の配列
  source_meeting_id TEXT,
  created_at TEXT NOT NULL
)

-- 会議ごとの話者ラベルと人物の対応
meeting_speakers(
  meeting_id TEXT REFERENCES meetings(id) ON DELETE CASCADE,
  label TEXT,                     -- SPEAKER_00 など
  speaker_id TEXT REFERENCES speakers(id),  -- 未確認ならNULL
  confidence REAL,
  embedding BLOB,
  PRIMARY KEY(meeting_id, label)
)

-- 発言
segments(
  id INTEGER PRIMARY KEY,
  meeting_id TEXT REFERENCES meetings(id) ON DELETE CASCADE,
  start_sec REAL, end_sec REAL,
  label TEXT,                     -- meeting_speakersのlabel
  text TEXT NOT NULL
)

summaries(meeting_id TEXT PRIMARY KEY REFERENCES meetings(id) ON DELETE CASCADE,
          summary_short TEXT, summary_detail TEXT, raw_json TEXT, model TEXT, created_at TEXT)
decisions(id INTEGER PRIMARY KEY, meeting_id TEXT REFERENCES meetings(id) ON DELETE CASCADE, text TEXT)
action_items(id INTEGER PRIMARY KEY, meeting_id TEXT REFERENCES meetings(id) ON DELETE CASCADE,
             task TEXT, owner_text TEXT, owner_speaker_id TEXT, due_date TEXT, done INTEGER DEFAULT 0)
topics(id INTEGER PRIMARY KEY, meeting_id TEXT REFERENCES meetings(id) ON DELETE CASCADE,
       title TEXT, start_sec REAL, end_sec REAL)
tags(meeting_id TEXT REFERENCES meetings(id) ON DELETE CASCADE, tag TEXT, PRIMARY KEY(meeting_id, tag))

-- 検索用のチャンク（500文字前後、少し重ねて区切る）
chunks(
  id INTEGER PRIMARY KEY,
  meeting_id TEXT REFERENCES meetings(id) ON DELETE CASCADE,
  start_sec REAL, end_sec REAL,
  text TEXT NOT NULL,             -- 「話者名: 発言」形式
  embedding BLOB                  -- ローカルの埋め込みモデルで作る
)
CREATE VIRTUAL TABLE chunks_fts USING fts5(text, content='chunks', content_rowid='id', tokenize='trigram');

-- 処理ジョブ
jobs(
  meeting_id TEXT PRIMARY KEY REFERENCES meetings(id) ON DELETE CASCADE,
  stage TEXT,                     -- convert / transcribe / diarize / identify / summarize / index / cleanup
  status TEXT,                    -- queued / running / failed / done
  attempts INTEGER DEFAULT 0,
  error TEXT,
  updated_at TEXT
)
```

### 5.2 検索
- **キーワード検索**: FTS5の trigram トークナイザ（日本語でも単語の切り方を気にせず部分一致で探せる）
- **意味検索**: チャンクの埋め込みを読み込み、numpyでコサイン類似度を総当たりで計算する
  - 個人で使う規模（数万チャンク）なら一瞬で終わる。SQLCipherと拡張機能の相性問題も避けられる
  - 量が大きく増えたら sqlite-vec などに移行する
- **ハイブリッド**: 2つの結果を合算（RRF）して上位k件をClaudeに渡す

### 5.3 鍵の管理
- SQLCipherの鍵はランダムに生成し、Windows資格情報マネージャー（DPAPIで保護される）に保存する
- バックアップはDBファイルのコピー（暗号化されたまま）を、別のBitLockerドライブなどに置く

---

## 6. API（PC ⇔ スマホ）

すべてに `Authorization: Bearer <トークン>` が必要。待ち受けはTailscaleのIP（100.x.x.x）だけ。

| メソッド | パス | 内容 |
|---|---|---|
| POST | `/recordings` | 音声のアップロード（multipart: 区切ったファイル群、started_at、ended_at、sha256、memo）→ `meeting_id` |
| GET | `/meetings` | 一覧（ページング、期間・タグ・人物で絞り込み） |
| GET | `/meetings/{id}` | 詳細（要約・決定事項・ToDo・話題・全文） |
| GET | `/meetings/{id}/status` | 処理の進み具合 |
| PATCH | `/meetings/{id}` | タイトル・メモの編集 |
| DELETE | `/meetings/{id}` | 会議を丸ごと削除 |
| PATCH | `/meetings/{id}/speakers/{label}` | 話者ラベルに人物を割り当てる（既存の人物、または新規の名前） |
| GET/POST | `/speakers` | 人物の一覧・追加 |
| DELETE | `/speakers/{id}` | 人物と声の登録データを削除 |
| PATCH | `/action_items/{id}` | ToDoを完了にする・編集する |
| GET | `/search?q=...` | ハイブリッド検索 |
| POST | `/ask` | RAGで質問 → 回答＋出典 |

処理完了の通知は、まずはアプリ起動時の確認とWorkManagerでの定期確認（15分ごと）で済ませる。FCMのプッシュ通知はGoogle経由になるので使わない。

---

## 7. セキュリティ

| 対象 | 対策 |
|---|---|
| 通信 | Tailscaleだけ。ルーターのポート開放はしない。WindowsファイアウォールでTailscaleのインターフェース以外を遮断。必要ならTailscaleのACLで「スマホ → PCのこのポート」だけを許可 |
| 認証 | 長いランダムなBearerトークン（スマホではKeystoreに保存） |
| PCのディスク | BitLocker（Windows 11 Pro）。`manage-bde -status C:` で有効になっているか確認する。回復キーはPCの外に保管する |
| DB | SQLCipher（AES-256）。鍵は資格情報マネージャーに保存 |
| 音声 | スマホでは送信が確認できたら削除。PCでは処理が成功したら削除（失敗しても最大7日で削除）。処理中の一時ファイルもBitLockerのドライブ上だけに置く |
| 外部への送信 | Claude APIへ送るのはテキストだけ。声と声の埋め込みは外に出さない |
| スマホ | アプリ起動時に生体認証。録音はアプリ専用領域に置く。アプリのバックアップ（`allowBackup`）は無効にする |
| ログ | 発言の内容はログに出さない（会議IDと処理段階だけ） |
| 運用 | 録音の前に相手へ伝える。声の登録データは生体情報なので、本人から求められたら削除する（`DELETE /speakers/{id}`） |

---

## 8. マイルストーン

| # | 内容 | 完了の条件 |
|---|---|---|
| M1 ✅実装済み（実機での計測待ち） | PCで動く処理パイプライン（コマンドラインツール）: 音声ファイル → 文字起こし → 話者分離 → Claudeで要約 → DB | 手元の音声1本で全段階が通り、**処理時間を計測**できる |
| M2 | FastAPIのサーバー化＋ジョブキュー＋Tailscaleでの接続 | スマホのブラウザから `/meetings` が見られる |
| M3 | Androidの録音＋送信＋自動削除（クイック設定タイル・ウィジェットも） | 画面を消しても1時間録音でき、PCに届いた後に端末から消える |
| M4 | Androidでの閲覧＋話者の名前付け＋自動での話者の特定 | 2回目の会議から自分の名前が自動で付く |
| M5 | 検索＋RAGでの質問 | 過去の会議に質問すると出典つきで答えが返る |

---

## 9. 未確定の事項

1. ~~PCのスペック~~ → 確認済み（§0）
2. ~~Androidのバージョンと機種~~ → 確認済み（§0）
3. 開発の置き場所（このリポジトリの `MeetMinutes/` にするか、新しいリポジトリにするか。PCにある `MeetMinutes` フォルダとの関係）
