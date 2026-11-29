<#
.SYNOPSIS
  Диагностика бота на телефоне: скриншот, процессы Termux, лог прогресса, хвост bot.log.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\phone\status.ps1
#>
param(
    [string]$Serial = ""
)
$ErrorActionPreference = "Stop"
$PhoneDir = $PSScriptRoot
$LogsDir  = Join-Path $PhoneDir "logs"
New-Item -ItemType Directory -Force -Path $LogsDir | Out-Null

function Find-Adb {
    $c = Join-Path $env:LOCALAPPDATA "Android\Sdk\platform-tools\adb.exe"
    if (Test-Path $c) { return $c }
    $cmd = Get-Command adb.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    throw "adb не найден"
}
$ADB = Find-Adb
if (-not $Serial) {
    $lines = @((& $ADB devices) | Where-Object { $_ -match "^(\S+)\s+device\s*$" })
    if (-not $lines) { throw "Нет авторизованных устройств." }
    $Serial = (($lines[0] -split "\s+")[0]).Trim()
}

Write-Host "== устройство: $Serial"
$shot = Join-Path $LogsDir ("status-{0:yyyyMMdd-HHmmss}.png" -f (Get-Date))
cmd /c "`"$ADB`" -s $Serial exec-out screencap -p > `"$shot`""   # бинарь минуя PS-пайплайн
Write-Host "== скриншот: $shot"

Write-Host "== процессы Termux:"
(& $ADB -s $Serial shell "ps -A | grep -E 'termux|proot' | head -20") -join "`n"

Write-Host "== TermuxService:"
$svc = (& $ADB -s $Serial shell "dumpsys activity services com.termux | grep -E 'ServiceRecord|app='") -join "`n"
if ($svc) { $svc } else { Write-Host "   (не запущен)" }

Write-Host "== bot.pid / хвост bot.log (Debian proot):"
(& $ADB -s $Serial shell "cat /data/data/com.termux/files/home/jobhunt-app/bot-debian.pid 2>/dev/null; echo ---; tail -n 15 /sdcard/Download/jobhunt-bot.log 2>/dev/null") -join "`n"

$ProgLog = Join-Path $LogsDir "progress.log"
if (Test-Path $ProgLog) {
    Write-Host "== последние шаги прогресса:"
    Get-Content $ProgLog | Select-Object -Last 15
}

Write-Host "== watchdog (последние 5 строк):"
(& $ADB -s $Serial shell "tail -n 5 /sdcard/Download/jobhunt-watchdog.log 2>/dev/null") -join "`n"

Write-Host "== батарея / бэкапы:"
(& $ADB -s $Serial shell "dumpsys battery | grep -E 'level|temperature'; echo '--- последние бэкапы:'; ls -1t /sdcard/Download/backup/ 2>/dev/null | head -3") -join "`n"
