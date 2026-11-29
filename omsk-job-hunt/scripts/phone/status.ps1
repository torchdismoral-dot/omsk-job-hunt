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

Write-Host "== очередь команд jhq (транспорт deploy/test, M12.1):"
$qraw = (& $ADB -s $Serial shell 'Q=/sdcard/Download/jhq; echo "installed=$(test -d $Q/done && echo 1 || echo 0)"; echo "hb=$(cat $Q/heartbeat 2>/dev/null)"; echo "now=$(date +%s)"; echo "pid=$(cat $Q/daemon.pid 2>/dev/null)"; echo "pending=$(ls -1 $Q/incoming 2>/dev/null | wc -l)"; echo "running=$(ls -1 $Q/running 2>/dev/null | wc -l)"; echo "done=$(ls -1 $Q/done 2>/dev/null | wc -l)"; echo "lock=$(test -f /sdcard/Download/deploy-lock && echo yes || echo no)"') -join "`n"
$hv = @{}
foreach ($l in ($qraw -split "`r?`n")) { if ($l -match '^\s*([a-z]+)=(.*)$') { $hv[$Matches[1]] = $Matches[2].Trim() } }
if ($hv['installed'] -eq '1') {
    $age = -1
    if ($hv['hb'] -match '^\d+$' -and $hv['now'] -match '^\d+$') { $age = [long]$hv['now'] - [long]$hv['hb'] }
    $aliveTxt = if ($age -ge 0 -and $age -le 10) { 'ЖИВ' } else { 'МЁРТВ (демон не пишет heartbeat)' }
    Write-Host ("   демон pid={0}, heartbeat {1} с назад -> {2}" -f $hv['pid'], $age, $aliveTxt)
    Write-Host ("   в очереди: ждёт {0}, исполняется {1}, всего задач {2}; deploy-lock: {3}" -f $hv['pending'], $hv['running'], $hv['done'], $hv['lock'])
    # имена задач и их коды читаем по отдельности: adb shell съедает вложенные
    # кавычки, а ">" в строке устройства превратился бы в редирект
    $names = ((& $ADB -s $Serial shell 'ls -1t /sdcard/Download/jhq/done 2>/dev/null | head -3') -join "`n") -split "`r?`n" | Where-Object { $_.Trim() }
    if ($names) {
        Write-Host "   последние задачи:"
        foreach ($n in $names) {
            $n = $n.Trim()
            $code = ((& $ADB -s $Serial shell "cat /sdcard/Download/jhq/done/$n") -join '').Trim()
            Write-Host "     $n -> code $code"
        }
    }
} else {
    Write-Host "   не установлена — deploy.ps1/test-on-phone.ps1 поставят сами (Ensure-QueueDaemon)"
}

Write-Host "== watchdog (последние 5 строк):"
(& $ADB -s $Serial shell "tail -n 5 /sdcard/Download/jobhunt-watchdog.log 2>/dev/null") -join "`n"

Write-Host "== батарея / бэкапы:"
(& $ADB -s $Serial shell "dumpsys battery | grep -E 'level|temperature'; echo '--- последние бэкапы:'; ls -1t /sdcard/Download/backup/ 2>/dev/null | head -3") -join "`n"
