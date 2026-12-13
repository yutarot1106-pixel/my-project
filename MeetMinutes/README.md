# MeetMinutes

会議や突発的な会話をスマホで録音し、自宅PCで「文字起こし → 話者分離 → 話者の特定 → 要約 → 暗号化DBに保存 → 検索・質問」まで行う個人用アプリです。

- 設計書: [docs/design.md](docs/design.md)
- 現在の段階: **マイルストーン1（PCで動くコマンドラインツール）**

```
server/              PC側（Python）
  src/meetminutes/
    cli.py           コマンド `meetminutes`
    pipeline.py      処理の流れ（変換 → 文字起こし → 話者分離 → 特定 → 要約 → 索引）
    audio.py         ffmpegでの変換
    transcribe.py    文字起こし（faster-whisper + kotoba-whisper）
    diarize.py       話者分離（pyannote.audio）
    merge.py         文字起こしと話者の対応付け
    speakers.py      声の照合・名前付け
    summarize.py     Claude APIでの要約・RAGの回答
    index.py         検索用のチャンク・埋め込み
    search.py        キーワード＋意味検索
    db.py            SQLCipher（暗号化DB）
    keystore.py      鍵の保管（Windows資格情報マネージャー）
  tests/
```

## 音声とデータの扱い

| データ | 行き先 |
|---|---|
| 音声 | PCの中だけで処理。外部には送らない |
| 声の特徴データ（埋め込み） | 暗号化DBの中だけ |
| 文字起こしのテキスト | 要約とRAGの回答のために **Claude API にだけ** 送る |
| DB | SQLCipher（AES-256）で暗号化。鍵は Windows資格情報マネージャー |

---

## Windows でのセットアップ

### かんたんセットアップ（おすすめ）

PowerShell を開き、次の4行を貼り付けて実行します。あとは画面の案内に従うだけです
（GitHub へのログインをブラウザで求められたら許可してください）。

```powershell
winget install --id Git.Git -e --silent --accept-package-agreements --accept-source-agreements
$env:Path = [Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [Environment]::GetEnvironmentVariable("Path","User")
git clone https://github.com/yutarot1106-pixel/meet-minutes.git "$HOME\meet-minutes"
powershell -ExecutionPolicy Bypass -File "$HOME\meet-minutes\setup-windows.ps1"
```

[setup-windows.ps1](setup-windows.ps1) が、以下の手動手順 1〜6 をまとめて行います（何度実行しても大丈夫です）。
途中で「PowerShell を開き直して」と出たら、開き直して4行目だけをもう一度実行してください。

### 手動で行う場合

以下は PowerShell で実行します。

### 1. 必要なソフト

```powershell
winget install Python.Python.3.12
winget install Gyan.FFmpeg
winget install Git.Git
```

インストール後、PowerShell を開き直してから `python --version` と `ffmpeg -version` が動くことを確認してください。

### 2. コードの取得と仮想環境

```powershell
cd $HOME
git clone <このリポジトリのURL> meet-minutes
cd meet-minutes\MeetMinutes\server   # 新しいリポジトリに移した後は cd meet-minutes\server

py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

「スクリプトの実行が無効」と出た場合は、一度だけ次を実行してから再度有効化します。
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`

### 3. ライブラリのインストール

GPUはNVIDIA製ではないので、**CPU版の PyTorch を先に入れます**（GPU版は数GBあり不要です）。

```powershell
pip install --upgrade pip
pip install torch torchaudio --index-url https://download.pytorch.org/whl/cpu
pip install -e ".[ml,dev]"
```

### 4. 話者分離モデルの利用登録（Hugging Face）

話者分離のモデルは、ダウンロードにだけ Hugging Face への登録が必要です（処理はすべてPCの中で行います）。

1. https://huggingface.co でアカウントを作る
2. https://huggingface.co/pyannote/speaker-diarization-community-1 を開き、利用条件に同意する
3. Settings → Access Tokens で「Read」権限のトークンを作る
4. 登録する:

```powershell
meetminutes secrets set hf-token
```

### 5. Claude API の準備

https://console.anthropic.com でAPIキーを作り、登録します（入力は画面に表示されません）。

```powershell
meetminutes secrets set anthropic
```

`ant auth login`（Anthropicのコマンドラインツールでのブラウザログイン）を済ませている場合は、キーの登録は不要です。

### 6. 暗号化DBの作成

```powershell
meetminutes init
meetminutes secrets show db-key
```

**表示された鍵はパスワード管理ツールなどに必ず控えてください。** Windowsを入れ直すなどして鍵を失うと、DBは二度と読めません。
控えた鍵は `meetminutes secrets set db-key` で登録し直せます。

### 7. BitLocker の確認（管理者の PowerShell）

```powershell
manage-bde -status C:
```

「保護状態: 保護はオン」になっていればOKです。データは `%LOCALAPPDATA%\MeetMinutes` に保存されます。

---

## 使い方

### 最初の試運転（処理時間の計測を兼ねる）

スマホで数分の会話を録音し（**相手の同意を取ってください**）、PCにコピーして処理します。
初回はモデルのダウンロード（合計で数GB）があるので時間がかかります。

```powershell
meetminutes process .\rec.m4a --num-speakers 2 --memo "試運転"
```

最後に段階ごとの処理時間（秒）が表示されます。**この数字を教えてもらえれば、設定を調整します。**

| オプション | 意味 |
|---|---|
| `--started-at 2026-12-13T14:00` | 録音の開始時刻（省略時はファイルの更新時刻から推定） |
| `--num-speakers 3` | 人数が分かっていれば指定すると精度が上がる |
| `--delete-audio` | 成功したら元の音声ファイルを削除する |
| `--no-summary` | Claude での要約をしない（文字起こしだけ） |
| 複数のファイル | 順に結合して1つの会議として処理する |

### 確認と話者の名前付け

```powershell
meetminutes list                       # 一覧
meetminutes show 1a2b3c4d --transcript # 詳細と全文（IDは先頭の数文字でよい）
meetminutes name 1a2b3c4d 1 自分       # 「話者1」を「自分」にする（声も登録される）
meetminutes name 1a2b3c4d 2 田中
meetminutes summarize 1a2b3c4d         # 名前を付けた後に要約をやり直す（任意）
```

一度名前を付けると、次の会議からは声の照合で自動的に名前が付きます。

自分の声は、1人で30秒〜1分ほど話した録音から先に登録しておくと便利です。

```powershell
meetminutes enroll 自分 .\my-voice.m4a --me
```

### 検索と質問

```powershell
meetminutes search "予算"
meetminutes ask "先月の打ち合わせで予算について誰が何と言っていた？"
```

### 削除

```powershell
meetminutes delete 1a2b3c4d         # 会議を丸ごと削除
meetminutes delete-speaker 田中     # 人物と声の登録データを削除
```

---

## 設定（任意）

`%LOCALAPPDATA%\MeetMinutes\config.toml` を作ると既定値を変えられます。例は [server/config.example.toml](server/config.example.toml)。

## テスト

```powershell
python -m pytest
```

テストは仮のモデルを使うので、重いライブラリやAPIキーが無くても動きます。

## うまくいかないとき

| 症状 | 対処 |
|---|---|
| `ffmpeg が見つかりません` | `winget install Gyan.FFmpeg` の後、PowerShell を開き直す |
| 話者分離モデルを読み込めない | Hugging Face で利用条件に同意したか、`secrets set hf-token` を確認 |
| `torchcodec` のインストールに失敗する | pyannote.audio が依存しています。このツールは音声を自前で読み込むため、`pip install pyannote.audio --no-deps` の後に torchcodec 以外の依存を入れる方法で回避できます（発生したら相談してください） |
| シンボリックリンクに関する警告 | Hugging Face のキャッシュに関する警告で、動作には影響しません |
| 文字起こしが遅い | `config.toml` で `whisper_beam_size = 1` にすると速くなります（精度は少し下がります） |
