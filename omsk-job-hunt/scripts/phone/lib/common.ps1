<#
.SYNOPSIS
  Общие помощники скриптов телефона: adb, будилка экрана, инжект команды в
  Termux, сервер артефактов, adb reverse, маркеры прогресса, скриншоты.

.DESCRIPTION
  Подключается точкой: . (Join-Path $PSScriptRoot "lib\common.ps1")
  Все функции принимают -Serial явно; путь к adb живёт в $script:ADB_PATH
  и выставляется при dot-source.
#>
# ВАЖНО: не выставляем $ErrorActionPreference здесь. Файл подключается точкой,
# поэтому присваивание попало бы в область вызывающего скрипта и перекрыло его
# настройку. Именно так test-on-phone.ps1 молча умирал на первом же `2>$null`
# у adb push: при EAP=Stop PS-редирект stderr нативной команды превращается в
# терминирующую ошибку NativeCommandError. Каждый скрипт задаёт EAP сам, а
# функции, которым нужен редирект stderr, ставят Continue в своей области
# (Submit-PhoneScript, Wait-PhoneResult, Ensure-QueueDaemon).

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

# ---- M12.1: очередь команд вместо `input text` --------------------------------
# ПК кладёт скрипт в /sdcard/Download/jhq/incoming/, демон jhq-daemon.sh в Termux
# его исполняет и пишет код выхода в done/<имя>.rc. Не нужны IME, фокус и
# разблокированный экран. RUN_COMMAND-intent не подходит: adb-shell (uid 2000)
# не получает dangerous-разрешение com.termux.permission.RUN_COMMAND.

$script:QUEUE_DIR = "/sdcard/Download/jhq"

function Get-QueueState {
    <# Состояние очереди на телефоне: installed/alive/возраст heartbeat/глубина. #>
    param([string]$Serial)
    $raw = Invoke-AdbShell -Serial $Serial -Cmd 'Q=/sdcard/Download/jhq; echo "installed=$(test -d $Q/done && echo 1 || echo 0)"; echo "hb=$(cat $Q/heartbeat 2>/dev/null)"; echo "now=$(date +%s)"; echo "pid=$(cat $Q/daemon.pid 2>/dev/null)"; echo "pending=$(ls -1 $Q/incoming 2>/dev/null | wc -l)"; echo "running=$(ls -1 $Q/running 2>/dev/null | wc -l)"'
    $st = [pscustomobject]@{
        Installed    = $false
        Alive        = $false
        PidAlive     = $false
        HeartbeatAge = -1
        Pid          = ""
        Pending      = -1
        Running      = -1
        Raw          = $raw
    }
    $hb = 0; $now = 0
    foreach ($line in ($raw -split "`r?`n")) {
        $l = $line.Trim()
        if ($l -eq 'installed=1') { $st.Installed = $true }
        elseif ($l -match '^pid=(\d+)$') { $st.Pid = $Matches[1] }
        elseif ($l -match '^hb=(\d+)$') { $hb = [long]$Matches[1] }
        elseif ($l -match '^now=(\d+)$') { $now = [long]$Matches[1] }
        elseif ($l -match '^pending=(\d+)$') { $st.Pending = [int]$Matches[1] }
        elseif ($l -match '^running=(\d+)$') { $st.Running = [int]$Matches[1] }
    }
    if ($hb -gt 0 -and $now -gt 0) { $st.HeartbeatAge = [int]($now - $hb) }
    # Живость: heartbeat демон пишет каждые 2 с. Pid проверяем отдельным
    # запросом: kill -0 из adb-shell (uid 2000) не видит процесс Termux, а
    # пустой pid-файл дал бы ложное `test -d /proc/`.
    $st.Alive = ($st.HeartbeatAge -ge 0 -and $st.HeartbeatAge -le 10)
    if ($st.Pid) {
        $proc = ((Invoke-AdbShell -Serial $Serial -Cmd "test -d /proc/$($st.Pid) && echo 1 || echo 0") -join '').Trim()
        $st.PidAlive = ($proc -eq '1')
        $st.Alive = $st.Alive -or $st.PidAlive
    }
    return $st
}

function Submit-PhoneScript {
    <# Кладёт локальный файл в очередь телефона. Возвращает имя задачи (без .sh).
       Результат не ждёт — для этого Wait-PhoneResult. #>
    param(
        [string]$Serial,
        [string]$Path,
        [string]$Label = ""
    )
    if (-not (Test-Path $Path)) { throw "Submit-PhoneScript: нет файла $Path" }
    if (-not $Label) { $Label = [IO.Path]::GetFileNameWithoutExtension($Path) }
    $Label = ($Label -replace '[^A-Za-z0-9_.-]', '-')
    $name = "{0:yyyyMMdd-HHmmss}-{1}" -f (Get-Date), $Label
    $remote = "$($script:QUEUE_DIR)/incoming/$name.sh"
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'   # adb push пишет прогресс в stderr
    try {
        Invoke-Adb -Serial $Serial push $Path $remote 2>$null | Out-Null
    } finally { $ErrorActionPreference = $prev }
    return $name
}

function Submit-PhoneCommand {
    <# Одна строка bash в очередь телефона: делает временный скрипт и пушит его. #>
    param(
        [string]$Serial,
        [string]$Line,
        [string]$Label = "cmd"
    )
    $tmp = Join-Path $env:TEMP ("jhq-{0}.sh" -f [guid]::NewGuid().ToString("N").Substring(0, 8))
    Write-LfFile ("#!/data/data/com.termux/files/usr/bin/bash`nset -u`n" + $Line + "`n") $tmp
    try {
        $name = Submit-PhoneScript -Serial $Serial -Path $tmp -Label $Label
    } finally { Remove-Item $tmp -ErrorAction SilentlyContinue }
    Write-Host "   очередь: $name <- $Line"
    return $name
}

function Wait-PhoneResult {
    <# Ждёт done/<имя>.rc; по желанию забирает лог задачи. Code = $null при таймауте. #>
    param(
        [string]$Serial,
        [string]$Name,
        [int]$TimeoutSec = 600,
        [string]$DestDir = ""
    )
    $rc = "$($script:QUEUE_DIR)/done/$Name.rc"
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    $code = $null
    while ((Get-Date) -lt $deadline) {
        $r = ((Invoke-AdbShell -Serial $Serial -Cmd "test -f $rc && cat $rc") -join "").Trim()
        if ($r -match '^\d+$') { $code = [int]$r; break }
        Start-Sleep -Seconds 2
    }
    $local = ""
    if ($DestDir) {
        New-Item -ItemType Directory -Force -Path $DestDir | Out-Null
        $local = Join-Path $DestDir "$Name.log"
        $prev = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try { Invoke-Adb -Serial $Serial pull "$($script:QUEUE_DIR)/logs/$Name.log" $local 2>$null | Out-Null }
        finally { $ErrorActionPreference = $prev }
    }
    return [pscustomobject]@{ Name = $Name; Code = $code; Log = $local }
}

function Send-PhoneCommand {
    <# Отправить строку в очередь и дождаться кода выхода. Удобно для разовых проверок. #>
    param(
        [string]$Serial,
        [string]$Line,
        [int]$TimeoutSec = 300,
        [string]$Label = "cmd",
        [string]$DestDir = ""
    )
    $name = Submit-PhoneCommand -Serial $Serial -Line $Line -Label $Label
    return Wait-PhoneResult -Serial $Serial -Name $name -TimeoutSec $TimeoutSec -DestDir $DestDir
}

function Ensure-QueueDaemon {
    <# Демон очереди жив? Если нет — ставит/перезапускает его legacy-инжектом
       (единственное место, где ещё нужен input text). Возвращает $true. #>
    param(
        [string]$Serial,
        [string]$PhoneDir,
        [int]$MaxHeartbeatAgeSec = 120
    )
    $st = Get-QueueState -Serial $Serial
    if ($st.Installed -and $st.Alive -and $st.HeartbeatAge -ge 0 -and $st.HeartbeatAge -lt $MaxHeartbeatAgeSec) {
        Write-Host ("   очередь жива: heartbeat {0} с назад, ждёт {1}, исполняется {2}" -f $st.HeartbeatAge, $st.Pending, $st.Running)
        return $true
    }
    Write-Host ("   очередь не отвечает (installed={0} alive={1} hb={2}) — устанавливаю" -f $st.Installed, $st.Alive, $st.HeartbeatAge)
    $payload = Join-Path $PhoneDir "payload"
    New-Item -ItemType Directory -Force -Path $payload | Out-Null
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        # исходники лежат рядом со скриптами телефона: payload/ в .gitignore,
        # туда кладём только LF-копии для отправки
        foreach ($f in "jhq-daemon.sh", "install-queue.sh") {
            $src = Join-Path $PhoneDir $f
            if (-not (Test-Path $src)) { throw "Ensure-QueueDaemon: нет $src" }
            $p = Join-Path $payload $f
            Write-LfFile ([IO.File]::ReadAllText($src)) $p   # LF обязателен для bash
            Invoke-Adb -Serial $Serial push $p "/sdcard/Download/$f" 2>$null | Out-Null
        }
        Wake-Device -Serial $Serial
        Send-TermuxCommand -Serial $Serial -Line "bash /sdcard/Download/install-queue.sh"
        Start-Sleep -Seconds 8
        Restore-Ime -Serial $Serial
        $inst = Join-Path (Join-Path $PhoneDir "logs") ("queue-install-{0:yyyyMMdd-HHmmss}.txt" -f (Get-Date))
        Invoke-Adb -Serial $Serial pull /sdcard/Download/jhq-install.txt $inst 2>$null | Out-Null
        if (Test-Path $inst) { Get-Content $inst | ForEach-Object { Write-Host "   $_" } }
    } finally { $ErrorActionPreference = $prev }
    $st2 = Get-QueueState -Serial $Serial
    if (-not ($st2.Installed -and $st2.Alive)) {
        throw "Демон очереди не поднялся. Последнее: $($st2.Raw -replace "`r?`n", ' | ')"
    }
    Write-Host ("   очередь поднята: heartbeat {0} с назад" -f $st2.HeartbeatAge)
    return $true
}

function Invoke-PhoneLine {
    <# Единая точка отправки строки на телефон: очередь по умолчанию, -Legacy —
       старый инжект через input text. Возвращает имя задачи или "legacy". #>
    param(
        [string]$Serial,
        [string]$Line,
        [string]$PhoneDir,
        [string]$Label = "cmd",
        [switch]$Legacy
    )
    if ($Legacy) {
        Wake-Device -Serial $Serial
        Send-TermuxCommand -Serial $Serial -Line $Line
        return "legacy"
    }
    $null = Ensure-QueueDaemon -Serial $Serial -PhoneDir $PhoneDir
    return Submit-PhoneCommand -Serial $Serial -Line $Line -Label $Label
}
