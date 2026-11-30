<#
.SYNOPSIS
  Деплой нового кода бота на телефон (Termux + Debian proot) одной командой.

.DESCRIPTION
  Собирает payload/deploy.tar.gz, поднимает serve.py + adb reverse, пушит
  deploy.sh, вводит одну строку в Termux и следит за маркерами dep-* в
  logs/progress.log. Успех = «Start polling» после последнего стартового
  маркера в логе бота. Провал = скриншот + хвост лога + ненулевой exit.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\phone\deploy.ps1 -Message "дайджест каждые 24 ч"
  powershell -ExecutionPolicy Bypass -File scripts\phone\deploy.ps1 -Restart
  powershell -ExecutionPolicy Bypass -File scripts\phone\deploy.ps1 -SkipTests -NoType
#>
param(
    [string]$Serial = "",
    [int]$Port = 8765,
    [int]$TimeoutSec = 900,
    [string]$Message = "",
    [switch]$SkipTests,   # не гонять pytest на ПК перед отправкой
    [switch]$Restart,     # код не менялся: только перезапуск бота на телефоне
    [switch]$NoType,      # не отправлять: напечатать строку для ручного ввода
    [switch]$LegacyInject # транспорт до M12.1: печатать строку через input text
)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "lib\common.ps1")

$PhoneDir = $PSScriptRoot
$RepoRoot = (Get-Item $PhoneDir).Parent.Parent.FullName
$Payload  = Join-Path $PhoneDir "payload"
$LogsDir  = Join-Path $PhoneDir "logs"
$ProgLog  = Join-Path $LogsDir "progress.log"
New-Item -ItemType Directory -Force -Path $Payload, $LogsDir | Out-Null

if ($Message) { Write-Host "== деплой: $Message" }
$Serial = Resolve-Serial -Serial $Serial
Write-Host "== устройство: $Serial"

# ---- 1. локальные тесты: красное не уезжает на телефон --------------------
if (-not $Restart -and -not $SkipTests) {
    Write-Host "== [1/5] тесты на ПК"
    Push-Location $RepoRoot
    try {
        $out = (& python -m pytest -q 2>&1 | Out-String)
        $code = $LASTEXITCODE
    } finally { Pop-Location }
    ($out -split "`r?`n" | Select-Object -Last 4) | ForEach-Object { Write-Host "   $_" }
    if ($code -ne 0) { throw "Локальные тесты красные — деплой остановлен." }
} else {
    Write-Host "== [1/5] тесты на ПК пропущены"
}

# ---- 2. payload ------------------------------------------------------------
Write-Host "== [2/5] payload"
if (-not $Restart) {
    $tar = Build-AppTar -RepoRoot $RepoRoot -Dest (Join-Path $Payload "deploy.tar.gz")
    Write-Host ("   deploy.tar.gz: {0} КБ" -f [math]::Round($tar.Length / 1KB))
} else {
    Write-Host "   -Restart: архив не пересобираю"
}
Write-LfFile ([IO.File]::ReadAllText((Join-Path $PhoneDir "deploy-remote.sh"))) (Join-Path $Payload "deploy.sh")

# ---- 3. сервер, reverse, пуш триггера --------------------------------------
Write-Host "== [3/5] serve.py + adb reverse"
Start-ArtifactServer -PhoneDir $PhoneDir -Port $Port -LogsDir $LogsDir
Ensure-Reverse -Serial $Serial -Port $Port
Remove-Item $ProgLog -ErrorAction SilentlyContinue
if ($Restart) {
    $null = Invoke-AdbShell -Serial $Serial -Cmd "touch /sdcard/Download/deploy-restart"
} else {
    $null = Invoke-AdbShell -Serial $Serial -Cmd "rm -f /sdcard/Download/deploy-restart"
}
$null = Invoke-Adb -Serial $Serial push (Join-Path $Payload "deploy.sh") /sdcard/Download/deploy.sh
# скрипты ~/jobhunt-app едут рядом с триггером: deploy.sh синхронизирует их
foreach ($s in "start-bot-debian.sh", "watchdog.sh", "backup-db.sh") {
    Write-LfFile ([IO.File]::ReadAllText((Join-Path $PhoneDir $s))) (Join-Path $Payload $s)
    $null = Invoke-Adb -Serial $Serial push (Join-Path $Payload $s) "/sdcard/Download/$s"
}

# ---- 4. команда на телефон ---------------------------------------------------
# Транспорт по умолчанию — очередь jhq (M12.1): не нужны IME, фокус Termux и
# разблокированный экран. -LegacyInject возвращает печать строки через input text.
Write-Host "== [4/5] команда в Termux"
$taskName = ""
if ($NoType) {
    Write-Host "   введи в Termux вручную: bash /sdcard/Download/deploy.sh"
} else {
    $taskName = Invoke-PhoneLine -Serial $Serial -PhoneDir $PhoneDir -Label "deploy" `
        -Line "bash /sdcard/Download/deploy.sh" -Legacy:$LegacyInject
}

# ---- 5. прогресс и финальные проверки --------------------------------------
Write-Host "== [5/5] прогресс (маркеры dep-*)"
$result = Wait-ProgressMarker -Path $ProgLog -TimeoutSec $TimeoutSec -OnSilence {
    Write-Warning "60 секунд тишины — повторяю отправку (демон очереди жив? см. status.ps1)"
    $null = Invoke-PhoneLine -Serial $Serial -PhoneDir $PhoneDir -Label "deploy-retry" `
        -Line "bash /sdcard/Download/deploy.sh" -Legacy:$LegacyInject
}
$botTail = Invoke-AdbShell -Serial $Serial -Cmd "tail -n 12 /sdcard/Download/jobhunt-bot.log"
if ($LegacyInject) { Restore-Ime -Serial $Serial }   # очередь IME не трогает
if ($result -ne "done") {
    $shot = Save-Screenshot -Serial $Serial -Dest (Join-Path $LogsDir ("deploy-fail-{0:yyyyMMdd-HHmmss}.png" -f (Get-Date)))
    Write-Warning "Деплой не завершился ($result). Скриншот: $shot"
    Write-Warning "Хвост лога бота:"
    $botTail -split "`n" | ForEach-Object { Write-Warning "   $_" }
    $qs = Get-QueueState -Serial $Serial
    Write-Warning ("Очередь: installed={0} alive={1} pid={2} heartbeat={3} с, ждёт {4}, исполняется {5}" -f `
        $qs.Installed, $qs.Alive, $qs.Pid, $qs.HeartbeatAge, $qs.Pending, $qs.Running)
    if ($taskName -and $taskName -ne "legacy") {
        $tl = Wait-PhoneResult -Serial $Serial -Name $taskName -TimeoutSec 5 -DestDir $LogsDir
        Write-Warning "Задача очереди: код=$($tl.Code), лог: $($tl.Log)"
    }
    Write-Warning "Ручной запуск в Termux: bash /sdcard/Download/deploy.sh (или deploy.ps1 -LegacyInject)"
    exit 1
}
$procs = Invoke-AdbShell -Serial $Serial -Cmd "ps -A | grep python"
if (Select-String -Path $ProgLog -Pattern 'dep-05-net-bad' -Quiet) {
    Write-Warning "Телефон не достучался до базы Bot API (api.telegram.org или TELEGRAM_PROXY из .env): бот жив и будет ретраить сам. Проверь с ПК: curl https://api.telegram.org/"
}
Write-Host "== ГОТОВО"
Write-Host "   процессы: $($procs -replace "`n", ' | ')"
Write-Host "   хвост лога бота:"
$botTail -split "`n" | ForEach-Object { Write-Host "   $_" }
exit 0