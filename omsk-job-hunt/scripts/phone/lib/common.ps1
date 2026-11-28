<#
.SYNOPSIS
  Общие помощники скриптов телефона: adb, будилка экрана, инжект команды в
  Termux, сервер артефактов, adb reverse, маркеры прогресса, скриншоты.

.DESCRIPTION
  Подключается точкой: . (Join-Path $PSScriptRoot "lib\common.ps1")
  Все функции принимают -Serial явно; путь к adb живёт в $script:ADB_PATH
  и выставляется при dot-source.
#>
$ErrorActionPreference = "Stop"

function Find-Adb {
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA "Android\Sdk\platform-tools\adb.exe"),
        (Join-Path $env:ProgramFiles "Android\platform-tools\adb.exe")
    )
    foreach ($c in $candidates) { if (Test-Path $c) { return $c } }
    $cmd = Get-Command adb.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    throw "adb не найден. Поставь platform-tools или добавь adb в PATH."
}
$script:ADB_PATH = Find-Adb

function Resolve-Serial {
    param([string]$Serial = "")
    if (-not $Serial) {
        $lines = @((& $script:ADB_PATH devices) | Where-Object { $_ -match "^(\S+)\s+device\s*$" })
        if ($lines.Count -eq 0) { throw "Нет авторизованных устройств. Подключи телефон и подтверди RSA-ключ." }
        if ($lines.Count -gt 1) { throw "Несколько устройств — укажи -Serial. $($lines -join '; ')" }
        $Serial = (($lines[0] -split "\s+")[0]).Trim()
    }
    $state = ((& $script:ADB_PATH -s $Serial get-state 2>$null) | Out-String).Trim()
    if ($state -ne "device") { throw "Устройство $Serial не отвечает (get-state: '$state')." }
    return $Serial
}

function Invoke-Adb {
    param([string]$Serial, [Parameter(ValueFromRemainingArguments)]$Rest)
    & $script:ADB_PATH -s $Serial @Rest
}

function Invoke-AdbShell {
    param([string]$Serial, [string]$Cmd)
    ((Invoke-Adb -Serial $Serial shell $Cmd) -join "`n")
}

function Wake-Device {
    param([string]$Serial)
    $wake = Invoke-AdbShell -Serial $Serial -Cmd "dumpsys power"
    if ($wake -match 'mWakefulness=Awake') { return }
    Write-Host "   экран спал — бужу и разблокирую"
    $null = Invoke-AdbShell -Serial $Serial -Cmd "input keyevent 224"
    Start-Sleep -Seconds 1
    $null = Invoke-AdbShell -Serial $Serial -Cmd "input swipe 360 1200 360 400 200"
    Start-Sleep -Seconds 2
}

function Focus-Termux {
    param([string]$Serial)
    $null = Invoke-AdbShell -Serial $Serial -Cmd "monkey -p com.termux -c android.intent.category.LAUNCHER 1"
    Start-Sleep -Seconds 3
}

function Send-TermuxCommand {
    <# Инжект одной строки в терминал Termux. IME коверкает input text, поэтому
       гасим Gboard на время ввода и ВСЕГДА возвращаем в finally. Жертвенный
       префикс "X;" делает съеденный MIUI первый символ безвредным. #>
    param([string]$Serial, [string]$Line)
    $escaped = ("X;" + $Line) -replace ' ', '%s'
    $null = Invoke-AdbShell -Serial $Serial -Cmd "ime disable com.google.android.inputmethod.latin/com.android.inputmethod.latin.LatinIME"
    $null = Invoke-AdbShell -Serial $Serial -Cmd "ime disable com.google.android.googlequicksearchbox/com.google.android.voicesearch.ime.VoiceInputMethodService"
    Focus-Termux -Serial $Serial
    $size = Invoke-AdbShell -Serial $Serial -Cmd "wm size"
    if ($size -match '(\d+)x(\d+)') {
        $w = [int]$Matches[1]; $h = [int]$Matches[2]
        $null = Invoke-AdbShell -Serial $Serial -Cmd ("input tap {0} {1}" -f [int]($w / 2), [int]($h * 0.35))
        Start-Sleep -Milliseconds 500
    }
    $null = Invoke-AdbShell -Serial $Serial -Cmd ("input text '{0}'" -f $escaped)
    Start-Sleep -Milliseconds 300
    $null = Invoke-Adb -Serial $Serial shell input keyevent 66    # ENTER
    Write-Host "   ввёл: $Line"
}

function Restore-Ime {
    <# Возвращает пользователю Gboard. Вызывается В КОНЦЕ скрипта: повторный
       инжект при тишине должен идти с погашенной IME, иначе текст коверкается. #>
    param([string]$Serial)
    $null = Invoke-AdbShell -Serial $Serial -Cmd "ime enable com.google.android.inputmethod.latin/com.android.inputmethod.latin.LatinIME"
    $null = Invoke-AdbShell -Serial $Serial -Cmd "ime set com.google.android.inputmethod.latin/com.android.inputmethod.latin.LatinIME"
}

function Write-LfFile {
    param([string]$Text, [string]$Dest)
    $Text = $Text -replace "`r`n", "`n"
    [IO.File]::WriteAllText($Dest, $Text, (New-Object System.Text.UTF8Encoding($false)))
}

function Build-AppTar {
    param([string]$RepoRoot, [string]$Dest)
    Push-Location $RepoRoot
    try {
        & tar.exe -czf $Dest --exclude=__pycache__ --exclude='*.pyc' src main.py config.yaml requirements.txt
        if ($LASTEXITCODE -ne 0) { throw "tar не собрал $Dest" }
    } finally { Pop-Location }
    return (Get-Item $Dest)
}

function Start-ArtifactServer {
    param([string]$PhoneDir, [int]$Port, [string]$LogsDir)
    if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) {
        Write-Host "   serve.py уже слушает 127.0.0.1:$Port"
        return
    }
    $py = Get-Command python -ErrorAction SilentlyContinue
    if (-not $py) { throw "python не найден в PATH" }
    $serveOut = Join-Path $LogsDir "serve.out.log"
    $serveErr = Join-Path $LogsDir "serve.err.log"
    $serve = Start-Process -FilePath $py.Source `
        -ArgumentList "`"$PhoneDir\serve.py`"", "--port", "$Port" `
        -WindowStyle Hidden -RedirectStandardOutput $serveOut -RedirectStandardError $serveErr -PassThru
    Start-Sleep -Seconds 2
    if ($serve.HasExited) { throw "serve.py сразу умер, см. $serveOut и $serveErr" }
    if (-not (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)) {
        throw "serve.py не слушает 127.0.0.1:$Port"
    }
    Write-Host "   serve.py pid=$($serve.Id) на 127.0.0.1:$Port"
}

function Ensure-Reverse {
    param([string]$Serial, [int]$Port)
    $null = Invoke-Adb -Serial $Serial reverse --remove-all
    $null = Invoke-Adb -Serial $Serial reverse "tcp:$Port" "tcp:$Port"
    Write-Host "   adb reverse tcp:$Port -> tcp:$Port"
}

function Wait-ProgressMarker {
    <# Хвостит logs/progress.log (его пишет serve.py по GET /log/<step> с телефона).
       Возвращает "done" | "fail:<строка>" | "timeout". #>
    param(
        [string]$Path,
        [int]$TimeoutSec,
        [string]$DonePattern = 'DONE',
        [string]$FailPattern = 'FAIL:',
        [int]$SilenceSec = 60,
        [scriptblock]$OnSilence = $null
    )
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    $seen = 0
    $lastSeenAt = Get-Date
    $fired = $false
    while ((Get-Date) -lt $deadline) {
        if (Test-Path $Path) {
            $all = @(Get-Content $Path)
            if ($all.Count -gt $seen) {
                $all[$seen..($all.Count - 1)] | ForEach-Object { Write-Host "   $_" }
                $seen = $all.Count
                $lastSeenAt = Get-Date
            }
            $last = $all | Select-Object -Last 1
            if ($last -match $DonePattern) { return "done" }
            if ($last -match $FailPattern) { return "fail:$last" }
        }
        # минута тишины: инжект мог не дойти (фокус, локскрин) — даём шанс повтору
        if (-not $fired -and $OnSilence -and ((Get-Date) - $lastSeenAt).TotalSeconds -gt $SilenceSec) {
            $fired = $true
            & $OnSilence
            $lastSeenAt = Get-Date
        }
        Start-Sleep -Seconds 3
    }
    return "timeout"
}

function Save-Screenshot {
    param([string]$Serial, [string]$Dest)
    cmd /c "`"$($script:ADB_PATH)`" -s $Serial exec-out screencap -p > `"$Dest`""   # бинарь минуя PS-пайплайн
    return $Dest
}