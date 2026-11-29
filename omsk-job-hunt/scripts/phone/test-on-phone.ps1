<#
.SYNOPSIS
  Прогон тестов проекта НА ТЕЛЕФОНЕ: python 3.11 + тот же aiogram, что в проде.

.DESCRIPTION
  Кладёт tests/, conftest.py, pytest.ini и src/ в /sdcard/jhtests, запускает
  test-remote.sh в Termux (тот гонит pytest внутри Debian-proot), забирает
  отчёт в scripts/phone/logs/tests-<время>.log. Exit-код = код pytest.
  src/ обязателен: test_webapp_server.py ищет статику относительно корня тестов.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\phone\test-on-phone.ps1
  powershell -ExecutionPolicy Bypass -File scripts\phone\test-on-phone.ps1 -Filter "webapp"
#>
param(
    [string]$Serial = "",
    [int]$Port = 8765,
    [string]$Filter = "",     # передаётся pytest как -k
    [switch]$Keep,            # не чистить /sdcard/jhtests после прогона
    [int]$TimeoutSec = 1800
)
$ErrorActionPreference = "Continue"  # adb/shell прогресс в stderr не должен ронять скрипт: успех проверяем по маркерам и коду pytest
. (Join-Path $PSScriptRoot "lib\common.ps1")

$PhoneDir = $PSScriptRoot
$RepoRoot = (Get-Item $PhoneDir).Parent.Parent.FullName
$Payload  = Join-Path $PhoneDir "payload"
$LogsDir  = Join-Path $PhoneDir "logs"
$ProgLog  = Join-Path $LogsDir "progress.log"
New-Item -ItemType Directory -Force -Path $Payload, $LogsDir | Out-Null

$Serial = Resolve-Serial -Serial $Serial
Write-Host "== устройство: $Serial"

Write-Host "== [1/4] кладу тесты и src на телефон"
$null = Invoke-AdbShell -Serial $Serial -Cmd "rm -rf /sdcard/jhtests /sdcard/Download/test-filter"
$null = Invoke-AdbShell -Serial $Serial -Cmd "mkdir -p /sdcard/jhtests"
$ErrorActionPreference = 'Continue'  # adb push пишет прогресс в stderr
Invoke-Adb -Serial $Serial push (Join-Path $RepoRoot "tests") /sdcard/jhtests/ 2>$null | Out-Null
Invoke-Adb -Serial $Serial push (Join-Path $RepoRoot "conftest.py") /sdcard/jhtests/ 2>$null | Out-Null
Invoke-Adb -Serial $Serial push (Join-Path $RepoRoot "pytest.ini") /sdcard/jhtests/ 2>$null | Out-Null
Invoke-Adb -Serial $Serial push (Join-Path $RepoRoot "src") /sdcard/jhtests/ 2>$null | Out-Null
Invoke-Adb -Serial $Serial push (Join-Path $RepoRoot "webapp-dist") /sdcard/jhtests/ 2>$null | Out-Null
$ErrorActionPreference = 'Stop'
if ($Filter) {
    $tmp = Join-Path $env:TEMP "test-filter.txt"
    Set-Content -Path $tmp -Value $Filter -Encoding ASCII -NoNewline
    Invoke-Adb -Serial $Serial push $tmp /sdcard/Download/test-filter 2>$null | Out-Null
    Write-Host "   фильтр: -k $Filter"
}

Write-Host "== [2/4] serve.py + adb reverse + триггер"
Write-LfFile ([IO.File]::ReadAllText((Join-Path $PhoneDir "test-remote.sh"))) (Join-Path $Payload "test.sh")
Start-ArtifactServer -PhoneDir $PhoneDir -Port $Port -LogsDir $LogsDir
Ensure-Reverse -Serial $Serial -Port $Port
Remove-Item $ProgLog -ErrorAction SilentlyContinue
Invoke-Adb -Serial $Serial push (Join-Path $Payload "test.sh") /sdcard/Download/test-remote.sh 2>$null | Out-Null
Wake-Device -Serial $Serial
Send-TermuxCommand -Serial $Serial -Line "bash /sdcard/Download/test-remote.sh"

Write-Host "== [3/4] жду маркеры t-*"
$result = Wait-ProgressMarker -Path $ProgLog -TimeoutSec $TimeoutSec -OnSilence {
    Write-Warning "60 секунд тишины — повторяю ввод (экран разблокирован, Termux спереди?)"
    Send-TermuxCommand -Serial $Serial -Line "bash /sdcard/Download/test-remote.sh"
}

Write-Host "== [4/4] отчёт"
Restore-Ime -Serial $Serial
$report = Join-Path $LogsDir ("tests-{0:yyyyMMdd-HHmmss}.log" -f (Get-Date))
Invoke-Adb -Serial $Serial pull /sdcard/Download/tests.log $report 2>$null | Out-Null
Get-Content $report | Select-Object -Last 25 | ForEach-Object { Write-Host "   $_" }
Write-Host "   отчёт: $report"
if (-not $Keep) { $null = Invoke-AdbShell -Serial $Serial -Cmd "rm -rf /sdcard/jhtests /sdcard/Download/test-filter" }
if ($result -ne "done") {
    $shot = Save-Screenshot -Serial $Serial -Dest (Join-Path $LogsDir ("tests-fail-{0:yyyyMMdd-HHmmss}.png" -f (Get-Date)))
    Write-Warning "Прогон не завершился успехом ($result). Скриншот: $shot"
    exit 1
}
exit 0
