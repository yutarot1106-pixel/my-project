# MeetMinutes の Windows セットアップ（Windows PowerShell 5.1 / PowerShell 7 で動作）
# やること: Python 3.12 / ffmpeg / Git のインストール → 仮想環境とライブラリ → 動作テスト
#           → `meetminutes` コマンドの登録 → 暗号化DBの作成 → APIキー等の登録
# 何度実行しても大丈夫（済んでいる手順は飛ばす）。

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
$Server = Join-Path $Root "server"
if (-not (Test-Path (Join-Path $Server "pyproject.toml"))) {
    $Server = Join-Path $Root "MeetMinutes\server"
}
if (-not (Test-Path (Join-Path $Server "pyproject.toml"))) {
    throw "server\pyproject.toml が見つかりません。リポジトリの中にあるこのスクリプトを実行してください"
}

function Step($msg) { Write-Host "`n=== $msg ===" -ForegroundColor Cyan }
function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
                [Environment]::GetEnvironmentVariable("Path", "User")
}
function Run {
    # 外部コマンドを実行し、失敗したら止める
    param([string]$Exe, [string[]]$Arguments)
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "失敗しました: $Exe $($Arguments -join ' ')" }
}
function Winget-Install($id) {
    winget install --id $id -e --silent --accept-package-agreements --accept-source-agreements
    Refresh-Path
}
function Has-Python312 {
    try { & py -3.12 -c "import sys" 2>$null; return ($LASTEXITCODE -eq 0) } catch { return $false }
}

Step "1/6 必要なソフト（Git / Python 3.12 / ffmpeg）"
if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Winget-Install "Git.Git" } else { Write-Host "Git: インストール済み" }
if (-not (Has-Python312)) { Winget-Install "Python.Python.3.12" } else { Write-Host "Python 3.12: インストール済み" }
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) { Winget-Install "Gyan.FFmpeg" } else { Write-Host "ffmpeg: インストール済み" }
if (-not (Has-Python312)) { throw "Python 3.12 が見つかりません。PowerShell を開き直して、もう一度このスクリプトを実行してください" }
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) { throw "ffmpeg が見つかりません。PowerShell を開き直して、もう一度このスクリプトを実行してください" }

Step "2/6 仮想環境とライブラリ（初回は数分〜十数分かかります）"
$Venv = Join-Path $Server ".venv"
$Py = Join-Path $Venv "Scripts\python.exe"
if (-not (Test-Path $Py)) { Run "py" @("-3.12", "-m", "venv", $Venv) }
Run $Py @("-m", "pip", "install", "--upgrade", "pip", "--quiet")
# GPUはNVIDIA製ではないのでCPU版のPyTorchを入れる（GPU版は数GBあり不要）
Run $Py @("-m", "pip", "install", "torch", "torchaudio", "--index-url", "https://download.pytorch.org/whl/cpu", "--quiet")
Run $Py @("-m", "pip", "install", "-e", "$Server[ml,dev]", "--quiet")

Step "3/6 動作テスト"
Run $Py @("-m", "pytest", "-q", (Join-Path $Server "tests"))

Step "4/6 meetminutes コマンドの登録"
$Bin = Join-Path $Root "bin"
New-Item -ItemType Directory -Force -Path $Bin | Out-Null
$Exe = Join-Path $Venv "Scripts\meetminutes.exe"
Set-Content -Path (Join-Path $Bin "meetminutes.cmd") -Value "@`"$Exe`" %*" -Encoding ASCII
$UserPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (-not ($UserPath -split ";" | Where-Object { $_ -eq $Bin })) {
    [Environment]::SetEnvironmentVariable("Path", ($UserPath.TrimEnd(";") + ";" + $Bin), "User")
}
Refresh-Path
Write-Host "どこからでも meetminutes と打てば使えます（新しく開いた PowerShell でも有効）"

Step "5/6 暗号化DBの作成"
Run $Exe @("init")
Write-Host ""
Write-Host "下に表示する鍵を、パスワード管理ツールなどに必ず控えてください。" -ForegroundColor Yellow
Write-Host "Windows を入れ直すなどして鍵を失うと、DBは二度と読めません。" -ForegroundColor Yellow
Run $Exe @("secrets", "show", "db-key")
Read-Host "控えたら Enter を押してください"

Step "6/6 APIキーなどの登録（入力は画面に表示されません。登録済みなら空のまま Enter で飛ばせます）"
Write-Host "[Claude API キー] ブラウザで開くページでキーを作り、貼り付けてください。"
Start-Process "https://console.anthropic.com/settings/keys"
Run $Exe @("secrets", "set", "anthropic")

Write-Host ""
Write-Host "[Hugging Face トークン] 話者分離モデルのダウンロードにだけ使います（処理はすべてPC内）。"
Write-Host "  1. 開いたページでログインし、利用条件に同意する"
Write-Host "  2. もう1つのページで Read 権限のトークンを作り、貼り付ける"
Start-Process "https://huggingface.co/pyannote/speaker-diarization-community-1"
Start-Process "https://huggingface.co/settings/tokens"
Run $Exe @("secrets", "set", "hf-token")

# BitLocker の状態（管理者権限なしで読める方法）
try {
    $bl = (New-Object -ComObject Shell.Application).NameSpace("C:").Self.ExtendedProperty("System.Volume.BitLockerProtection")
    if ($bl -eq 1 -or $bl -eq 3 -or $bl -eq 5) {
        Write-Host "`nBitLocker: C: ドライブは保護されています" -ForegroundColor Green
    } else {
        Write-Host "`nBitLocker: C: ドライブが保護されていない可能性があります。設定 → プライバシーとセキュリティ → デバイスの暗号化 / BitLocker を確認してください" -ForegroundColor Yellow
    }
} catch { }

Write-Host "`nセットアップ完了。試運転:" -ForegroundColor Green
Write-Host '  meetminutes process "録音ファイルのパス" --num-speakers 2 --memo "試運転"'
