<#
.SYNOPSIS
  Прописывает транспорт Telegram (TELEGRAM_PROXY и тайминги опроса) в .env телефона.

.DESCRIPTION
  Пушит set-env-var.sh и исполняет его через очередь jhq. Провайдер режет
  api.telegram.org, поэтому бот ходит в Telegram через reverse-proxy (Cloudflare
  Worker) по пути {TELEGRAM_PROXY}/bot<token>/<method>.

  Воркер не переносит long poll: запрос, живущий дольше ~4.5 с, он дублирует, и
  Telegram отвечает 409 Conflict (измерено, см. SPEC.md раздел 16.4). Поэтому по
  умолчанию ставим короткие опросы с паузой — TELEGRAM_POLLING_TIMEOUT=0 и
  TELEGRAM_POLL_DELAY=2.5: это ~35 тыс. запросов в сутки при лимите Worker
  100 тыс. Если воркер починить (убрать дедлайн/повтор), возвращаем
  -PollingTimeout 30 -PollDelay 0, предварительно проверив зондом
  scripts\phone\diag\probe-longpoll.sh (или run-diag.ps1 -Name probe-longpoll).

  Бота НЕ перезапускает — для этого deploy.ps1 (или -Restart здесь).

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\phone\set-telegram-proxy.ps1
  powershell -ExecutionPolicy Bypass -File scripts\phone\set-telegram-proxy.ps1 -Restart
  powershell -ExecutionPolicy Bypass -File scripts\phone\set-telegram-proxy.ps1 -PollingTimeout 30 -PollDelay 0
#>
param(
    [string]$Serial = "",
    [string]$Url = "https://omwork-proxy.torchdismoral.workers.dev",
    [string]$PollingTimeout = "0",
    [string]$PollDelay = "2.5",
    [int]$TimeoutSec = 180,
    [switch]$Restart   # сразу перезапустить бота (deploy.ps1 -Restart)
)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "lib\common.ps1")

$PhoneDir = $PSScriptRoot
$Payload  = Join-Path $PhoneDir "payload"
$LogsDir  = Join-Path $PhoneDir "logs"
New-Item -ItemType Directory -Force -Path $Payload, $LogsDir | Out-Null

if ($Url -notmatch '^https?://\S+$') { throw "Url должен быть http(s)-адресом без пробелов, получено: '$Url'" }
if ($PollingTimeout -notmatch '^\d+$') { throw "PollingTimeout — целое число секунд (0 = без long poll), получено: '$PollingTimeout'" }
if ($PollDelay -notmatch '^\d+(\.\d+)?$') { throw "PollDelay — секунды с точкой (не запятой), получено: '$PollDelay'" }
$Url = $Url.TrimEnd('/')

$pairs = @(
    "TELEGRAM_PROXY=$Url",
    "TELEGRAM_POLLING_TIMEOUT=$PollingTimeout",
    "TELEGRAM_POLL_DELAY=$PollDelay"
)
$Serial = Resolve-Serial -Serial $Serial
Write-Host "== устройство: $Serial"
$pairs | ForEach-Object { Write-Host "   $_" }

$null = Ensure-QueueDaemon -Serial $Serial -PhoneDir $PhoneDir

# LF обязателен: на телефоне скрипт исполняет bash из Termux
$local = Join-Path $Payload "set-env-var.sh"
Write-LfFile ([IO.File]::ReadAllText((Join-Path $PhoneDir "set-env-var.sh"))) $local
$prev = $ErrorActionPreference
$ErrorActionPreference = 'Continue'   # adb push пишет прогресс в stderr
try {
    Invoke-Adb -Serial $Serial push $local /sdcard/Download/set-env-var.sh 2>$null | Out-Null
} finally { $ErrorActionPreference = $prev }

$quoted = ($pairs | ForEach-Object { "'$_'" }) -join ' '
$res = Send-PhoneCommand -Serial $Serial -TimeoutSec $TimeoutSec -Label "set-env" -DestDir $LogsDir `
    -Line "bash /sdcard/Download/set-env-var.sh $quoted"
if ($res.Log -and (Test-Path $res.Log)) {
    Get-Content $res.Log | ForEach-Object { Write-Host "   $_" }
}
if ($res.Code -ne 0) {
    throw "set-env-var.sh завершился с кодом $($res.Code) (null = таймаут). Лог: $($res.Log)"
}
Write-Host "== .env на телефоне обновлён"
if ($Restart) {
    & (Join-Path $PSScriptRoot "deploy.ps1") -Serial $Serial -Restart
} else {
    Write-Host "== дальше перезапусти бота: deploy.ps1 -Restart (или полный deploy.ps1)"
}