<#
.SYNOPSIS
  Запускает диагностический скрипт на телефоне через очередь jhq и печатает вывод.

.DESCRIPTION
  Обёртка над scripts\phone\diag\*.sh и fix-guest-network.sh: делает LF-копию,
  пушит её в /sdcard/Download, отправляет команду в очередь и ждёт результат.
  Вывод задачи печатается целиком, копия лога остаётся в scripts\phone\logs.

  Скрипты:
    verify-proxy       состояние бота и счётчики conn-errors/conflict с последнего
                       старта; -ScriptArgs '--alert' dodatkowo шлёт тестовое
                       сообщение в Telegram через TELEGRAM_PROXY
    probe-net          доступность сети: воркер и нейтральные сайты, хост Termux
                       против гостя Debian
    probe-proxy        smoke-тест прокси: getMe через воркер, версия aiogram,
                       хвост лога бота
    probe-longpoll     какой режим опроса работает: timeout=0/10/30.
                       ВНИМАНИЕ: останавливает бота на время прогона
    stop-bot           остановить бота и не дать watchdog его поднять.
                       ВНИМАНИЕ: бот останется остановленным
    fix-guest-network  починить сеть rootfs: single-request-reopen в resolv.conf
                       и приоритет IPv4 в gai.conf (идемпотентно)

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\phone\run-diag.ps1 -Name verify-proxy
  powershell -ExecutionPolicy Bypass -File scripts\phone\run-diag.ps1 -Name verify-proxy -ScriptArgs '--alert'
  powershell -ExecutionPolicy Bypass -File scripts\phone\run-diag.ps1 -Name fix-guest-network
#>
param(
    [Parameter(Mandatory)]
    [ValidateSet('verify-proxy', 'probe-net', 'probe-proxy', 'probe-longpoll', 'stop-bot', 'fix-guest-network')]
    [string]$Name,
    [string]$Serial = "",
    [string]$ScriptArgs = "",
    [int]$TimeoutSec = 420
)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "lib\common.ps1")

$PhoneDir = $PSScriptRoot
$LogsDir  = Join-Path $PhoneDir "logs"
New-Item -ItemType Directory -Force -Path $LogsDir | Out-Null

# fix-guest-network.sh лежит рядом с рабочими скриптами телефона, прочие — в diag\
$src = Join-Path $PhoneDir "diag\$Name.sh"
if (-not (Test-Path $src)) { $src = Join-Path $PhoneDir "$Name.sh" }
if (-not (Test-Path $src)) { throw "run-diag: нет скрипта '$Name' ни в diag\, ни в $PhoneDir" }
if ($ScriptArgs -match "[`r`n;`"`$]") { throw "ScriptArgs не должен содержать переводов строк, точек с запятой, кавычек и `$: '$ScriptArgs'" }

$Serial = Resolve-Serial -Serial $Serial
Write-Host "== устройство: $Serial"
Write-Host "== диагностика: $Name$(if ($ScriptArgs) { " $ScriptArgs" })"

$null = Ensure-QueueDaemon -Serial $Serial -PhoneDir $PhoneDir

# LF обязателен: на телефоне скрипт исполняет bash из Termux
$local = Join-Path $env:TEMP "jhq-diag-$Name.sh"
Write-LfFile ([IO.File]::ReadAllText($src)) $local
$remote = "/sdcard/Download/$Name.sh"
$prev = $ErrorActionPreference
$ErrorActionPreference = 'Continue'   # adb push пишет прогресс в stderr
try {
    Invoke-Adb -Serial $Serial push $local $remote 2>$null | Out-Null
} finally { $ErrorActionPreference = $prev }
Remove-Item $local -ErrorAction SilentlyContinue

$line = "bash $remote$(if ($ScriptArgs) { " $ScriptArgs" })"
$res = Send-PhoneCommand -Serial $Serial -TimeoutSec $TimeoutSec -Label "diag-$Name" -DestDir $LogsDir -Line $line
if ($res.Log -and (Test-Path $res.Log)) {
    Get-Content $res.Log | ForEach-Object { Write-Host "   $_" }
}
if ($null -eq $res.Code) { throw "${Name}: нет кода выхода (таймаут $TimeoutSec с). Лог: $($res.Log)" }
if ($res.Code -ne 0) { Write-Warning "${Name} завершился с кодом $($res.Code)" }
Write-Host "== готово: код $($res.Code), лог: $($res.Log)"