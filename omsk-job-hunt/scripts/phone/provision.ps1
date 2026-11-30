<#
.SYNOPSIS
  Провижининг бота jobhunt на Android-телефон через USB (Termux + Debian proot).

.DESCRIPTION
  Фазы: preflight -> установка Termux/Termux:Boot -> настройки Android ->
  сборка payload -> serve.py + adb reverse -> ввод одной команды в терминал ->
  мониторинг прогресса по логу. Идемпотентный: повторный запуск продолжает с места.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\phone\provision.ps1
  powershell -ExecutionPolicy Bypass -File scripts\phone\provision.ps1 -SkipInstall -TimeoutSec 1800
#>
param(
    [string]$Serial = "",
    [int]$Port = 8765,
    [int]$TimeoutSec = 5400,
    [switch]$SkipInstall,
    [switch]$SkipSettings,
    [switch]$NoType   # не вводить команду (например, если вводишь вручную)
)

$ErrorActionPreference = "Stop"
$PhoneDir  = $PSScriptRoot
$RepoRoot  = (Get-Item $PhoneDir).Parent.Parent.FullName
$CacheDir  = Join-Path $PhoneDir "cache"
$Payload   = Join-Path $PhoneDir "payload"
$LogsDir   = Join-Path $PhoneDir "logs"
$ProgLog   = Join-Path $LogsDir "progress.log"

New-Item -ItemType Directory -Force -Path $CacheDir, $Payload, $LogsDir | Out-Null

# ---------------------------------------------------------------- adb
function Find-Adb {
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA "Android\Sdk\platform-tools\adb.exe"),
        (Join-Path $env:ProgramFiles "Android\platform-tools\adb.exe")
    )
    foreach ($c in $candidates) { if (Test-Path $c) { return $c } }
    $cmd = Get-Command adb.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    throw "adb не найден. Поставь platform-tools или задай путь в Find-Adb."
}
$ADB = Find-Adb
Write-Host "== adb: $ADB"

function AdbSerial { param([Parameter(ValueFromRemainingArguments)]$A) & $ADB -s $script:Serial @A }
function AdbShell { param([string]$Cmd) (AdbSerial shell $Cmd) -join "`n" }

if (-not $Serial) {
    $lines = @((& $ADB devices) | Where-Object { $_ -match "^(\S+)\s+device\s*$" })
    if ($lines.Count -eq 0) { throw "Нет авторизованных устройств. Подключи телефон и подтверди RSA-ключ." }
    if ($lines.Count -gt 1) { throw "Несколько устройств — укажи -Serial. $($lines -join '; ')" }
    $Serial = (($lines[0] -split "\s+")[0]).Trim()
}
Write-Host "== device: $Serial"
$state = (AdbSerial get-state 2>$null | Out-String).Trim()
if ($state -ne "device") { throw "Устройство $Serial не отвечает (get-state: '$state')." }

# ---------------------------------------------------------------- фаза 0: preflight (только чтение)
Write-Host "== [0/7] preflight"
$abi  = (AdbShell "getprop ro.product.cpu.abi").Trim()
$sdk  = [int](AdbShell "getprop ro.build.version.sdk").Trim()
$rel  = (AdbShell "getprop ro.build.version.release").Trim()
$model= (AdbShell "getprop ro.product.model").Trim()
Write-Host "   $model, Android $rel (SDK $sdk), ABI $abi"
if ($abi -ne "arm64-v8a") { throw "Нужен arm64-v8a (колёл pydantic-core под armhf нет), а тут $abi." }
if ($sdk -lt 24)          { throw "Termux требует Android 7.0+ (SDK 24), а тут SDK $sdk." }

$dfLine = (AdbShell "df -k /data") -split "`n" | Where-Object { $_ -match '\S' } | Select-Object -Last 1
$freeKb = 0
if (($dfLine -split '\s+').Count -ge 4) { $freeKb = [int64](($dfLine -split '\s+')[3] -replace '\D','') }
if ($freeKb -gt 0 -and $freeKb -lt 3145728) { throw "Мало места на /data: $([math]::Round($freeKb/1MB,1)) ГБ, нужно >= 3 ГБ." }
Write-Host "   /data free: $([math]::Round($freeKb/1MB,1)) ГБ"

$batt = AdbShell "dumpsys battery"
$level = if ($batt -match 'level:\s*(\d+)') { [int]$Matches[1] } else { -1 }
$charging = $batt -match 'status:\s*2'
if ($level -lt 30 -and -not $charging) { Write-Warning "Заряд $level% и не на зарядке — подключи питание." }
Write-Host "   батарея: $level% $(if ($charging) {'(заряжается)'})"

$wifi = AdbShell "dumpsys wifi"
$wifiOk = -not ($wifi -match 'state:\s*DISCONNECTED/DISCONNECTED' -or $wifi -match 'mWifiInfo SSID: <unknown ssid>')
if (-not $wifiOk) {
    Write-Warning "Wi-Fi НЕ подключён. Установка и настройки пройдут, но перед вводом команды подключи телефон к Wi-Fi (pkg/apt/pip без интернета упадут)."
} else {
    Write-Host "   Wi-Fi: подключён"
}

$wake = AdbShell "dumpsys power"
if ($wake -notmatch 'mWakefulness=Awake') {
    Write-Warning "Экран выключен/заблокирован — input text не сработает. Разблокируй телефон."
}

# ---------------------------------------------------------------- фаза 1: APK
Write-Host "== [1/7] установка Termux + Termux:Boot"
$apks = @(
    @{ Name = "com.termux_1002.apk";      Urls = @(
        "https://f-droid.org/repo/com.termux_1002.apk",
        "https://ftp.lysator.liu.se/pub/fdroid/repo/com.termux_1002.apk",
        "https://mirrors.dotsrc.org/fdroid/repo/com.termux_1002.apk") },
    @{ Name = "com.termux.boot_1000.apk"; Urls = @(
        "https://f-droid.org/repo/com.termux.boot_1000.apk",
        "https://ftp.lysator.liu.se/pub/fdroid/repo/com.termux.boot_1000.apk",
        "https://mirrors.dotsrc.org/fdroid/repo/com.termux.boot_1000.apk") }
)
$installed = AdbShell "pm list packages com.termux"
if ($SkipInstall -and $installed -match 'package:com\.termux$') {
    Write-Host "   -SkipInstall: пропускаю"
} else {
    foreach ($a in $apks) {
        $dst = Join-Path $CacheDir $a.Name
        if (-not (Test-Path $dst) -or (Get-Item $dst).Length -lt 1KB) {
            Remove-Item $dst -ErrorAction SilentlyContinue
            foreach ($u in $a.Urls) {
                Write-Host "   скачиваю $($a.Name) с $u ..."
                & curl.exe --fail --location --silent --show-error --max-time 900 -o $dst $u
                if ($LASTEXITCODE -eq 0 -and (Test-Path $dst) -and (Get-Item $dst).Length -gt 1KB) { break }
                Remove-Item $dst -ErrorAction SilentlyContinue
            }
            if (-not (Test-Path $dst)) { throw "Не смог скачать $($a.Name) ни с одного зеркала" }
        }
        Write-Host "   install $($a.Name)"
        $out = (AdbSerial install -r $dst 2>&1) | Out-String
        if ($out -notmatch 'Success') {
            if ($out -match 'INSTALL_FAILED_USER_RESTRICTED') {
                throw "MIUI блокирует установку через USB. На телефоне: Настройки -> Расширенные настройки -> Для разработчиков -> включи 'Установка через USB' (нужен Mi-аккаунт и интернет на телефоне), затем перезапусти скрипт."
            }
            throw "adb install провалился: $($out.Trim())"
        }
    }
}

# ---------------------------------------------------------------- фаза 2: запуск Termux
Write-Host "== [2/7] запуск Termux"
$null = AdbShell "am start --user 0 -n com.termux/.app.TermuxActivity"
Start-Sleep -Seconds 2
# Termux:Boot надо открыть один раз, чтобы зарегистрировался BootReceiver
$null = AdbShell "monkey -p com.termux.boot -c android.intent.category.LAUNCHER 1"
Start-Sleep -Seconds 2
$null = AdbShell "am start --user 0 -n com.termux/.app.TermuxActivity"
Start-Sleep -Seconds 8   # первый запуск: распаковка bootstrap
$shot = Join-Path $LogsDir ("termux-{0:yyyyMMdd-HHmmss}.png" -f (Get-Date))
cmd /c "`"$ADB`" -s $Serial exec-out screencap -p > `"$shot`""   # бинарь минуя PS-пайплайн
Write-Host "   скриншот: $shot"

# ---------------------------------------------------------------- фаза 3: настройки Android
if (-not $SkipSettings) {
    Write-Host "== [3/7] настройки Android (фон, doze, экран)"
    $settings = @(
        'svc power stayon usb',
        'settings put global wifi_sleep_policy 2',
        'settings put global settings_enable_monitor_phantom_procs false',
        'appops set com.termux RUN_IN_BACKGROUND allow',
        'appops set com.termux RUN_ANY_IN_BACKGROUND allow',
        'appops set com.termux WAKE_LOCK allow',
        'dumpsys deviceidle whitelist +com.termux',
        'appops set com.termux.boot RUN_IN_BACKGROUND allow',
        'appops set com.termux.boot RUN_ANY_IN_BACKGROUND allow',
        # Android 12+: лимит phantom processes; на Android 10 команда просто ничего не сделает
        'device_config put activity_manager max_phantom_processes 2147483647',
        # MIUI: автозапуск (best effort, опция может отсутствовать)
        'appops set com.termux BOOT_COMPLETED allow',
        'appops set com.termux 10008 allow',
        'appops set com.termux 10021 allow'
    )
    foreach ($s in $settings) {
        $r = AdbShell $s
        if ($r) { Write-Host "   $s -> $($r.Trim())" } else { Write-Host "   $s -> ok" }
    }
} else { Write-Host "== [3/7] -SkipSettings: пропускаю" }

# Wi-Fi нужен с этого момента: телефон начнёт качать пакеты и артефакты
if (-not $wifiOk) {
    $wifi2 = AdbShell "dumpsys wifi"
    if ($wifi2 -match 'state:\s*DISCONNECTED/DISCONNECTED' -or $wifi2 -match 'mWifiInfo SSID: <unknown ssid>') {
        throw "Termux установлен и настроен, но Wi-Fi так и не подключён. Подключи телефон к Wi-Fi и перезапусти с -SkipInstall."
    }
}

# ---------------------------------------------------------------- фаза 4: payload + сервер + reverse
Write-Host "== [4/7] payload, serve.py, adb reverse"

# архив кода (bsdtar есть в Windows 10+)
$appTar = Join-Path $Payload "app.tar.gz"
Push-Location $RepoRoot
& tar.exe -czf $appTar src main.py config.yaml requirements.txt
Pop-Location
if ($LASTEXITCODE -ne 0) { throw "tar не собрал app.tar.gz" }
Write-Host "   app.tar.gz: $([math]::Round((Get-Item $appTar).Length/1KB,0)) КБ"

function Write-LfFile([string]$Text, [string]$Dest) {
    $Text = $Text -replace "`r`n", "`n"
    [IO.File]::WriteAllText($Dest, $Text, (New-Object System.Text.UTF8Encoding($false)))
}
$shFiles = @(
    @{ S = "bootstrap-phone.sh";  D = "b.sh" },
    @{ S = "bootstrap-native.sh"; D = "n.sh" },
    @{ S = "setup-container.sh";  D = "setup-container.sh" },
    @{ S = "fix-guest-network.sh"; D = "fix-guest-network.sh" },
    @{ S = "setup-termux-native.sh"; D = "setup-termux-native.sh" },
    @{ S = "start-bot.sh";        D = "start-bot.sh" },
    @{ S = "backup.sh";           D = "backup.sh" }
)
foreach ($f in $shFiles) {
    Write-LfFile ([IO.File]::ReadAllText((Join-Path $PhoneDir $f.S))) (Join-Path $Payload $f.D)
}

# .env для телефона: локальные секреты + переопределения под телефон
$envFile = Join-Path $RepoRoot ".env"
if (-not (Test-Path $envFile)) { throw "Нет $envFile — нечего отправлять на телефон." }
$envLines = @(Get-Content $envFile | Where-Object {
    $_ -notmatch '^(WEBAPP_URL|WEBAPP_ENABLED|WEBAPP_PORT|JOBHUNT_DB|JOBHUNT_FSM_DB|JOBHUNT_LOG_FILE|TZ|PYTHONUNBUFFERED)\s*='
})
$envLines += @(
    'WEBAPP_ENABLED=0',
    'JOBHUNT_DB=/data/data/com.termux/files/home/jobhunt-data/jobhunt.db',
    'JOBHUNT_FSM_DB=/data/data/com.termux/files/home/jobhunt-data/fsm.db',
    'TZ=Asia/Omsk',
    'PYTHONUNBUFFERED=1'
)
Write-LfFile ($envLines -join "`r`n") (Join-Path $Payload "env")
Write-Host "   env: $($envLines.Count) строк (секреты из локального .env, веб-шторка выключена)"

# базы: предпочитаем выгрузку с Amvera, иначе локальные
$dbSource = $RepoRoot
$amvera = Join-Path $RepoRoot "backup-amvera"
if ((Test-Path (Join-Path $amvera "jobhunt.db")) -and (Test-Path (Join-Path $amvera "fsm.db"))) {
    $dbSource = $amvera
    Write-Host "   базы: из backup-amvera (прод-данные)"
} else {
    Write-Host "   базы: локальные из корня репо (backup-amvera не найдена)"
}
Copy-Item (Join-Path $dbSource "jobhunt.db") (Join-Path $Payload "jobhunt.db") -Force
Copy-Item (Join-Path $dbSource "fsm.db")     (Join-Path $Payload "fsm.db")     -Force

# убить старый serve.py на порту, запустить новый
$conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($conn) { $conn | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue } }
Remove-Item $ProgLog -ErrorAction SilentlyContinue
$serveOut = Join-Path $LogsDir "serve.out.log"
$serveErr = Join-Path $LogsDir "serve.err.log"
$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) { throw "python не найден в PATH" }
$serve = Start-Process -FilePath $py.Source -ArgumentList "`"$PhoneDir\serve.py`"","--port","$Port" `
    -WindowStyle Hidden -RedirectStandardOutput $serveOut -RedirectStandardError $serveErr -PassThru
Start-Sleep -Seconds 2
if ($serve.HasExited) { throw "serve.py сразу умер, см. $serveOut и $serveErr" }
if (-not (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)) {
    throw "serve.py не слушает 127.0.0.1:$Port"
}
Write-Host "   serve.py pid=$($serve.Id) на 127.0.0.1:$Port"

$null = AdbSerial reverse --remove-all
$null = AdbSerial reverse "tcp:$Port" "tcp:$Port"
Write-Host "   adb reverse tcp:$Port -> tcp:$Port"


# ---------------------------------------------------------------- инжект строки
function Inject-Line {
    <# Печатает строку в Termux через input text. IME коверкает текст (съедает и
       добавляет символы), поэтому гасим Gboard и Voice Input на время ввода;
       клавиатуру возвращаем в фазе «финал». Жертвенный префикс "X;" делает
       потерю первого символа (MIUI) безвредной. Инжект нужен ТОЛЬКО для
       бутстрапа: после установки очереди deploy/test работают без него. #>
    param([string]$Text)
    $esc = ("X;" + $Text) -replace ' ', '%s'
    $null = AdbShell "ime disable com.google.android.inputmethod.latin/com.android.inputmethod.latin.LatinIME"
    $null = AdbShell "ime disable com.google.android.googlequicksearchbox/com.google.android.voicesearch.ime.VoiceInputMethodService"
    $null = AdbShell "am start --user 0 -n com.termux/.app.TermuxActivity"
    Start-Sleep -Seconds 2
    $null = AdbSerial shell input keyevent 111   # ESC: убрать экранную клавиатуру, чтобы тап не печатал мусор
    Start-Sleep -Milliseconds 700
    $size = AdbShell "wm size"   # Physical size: 720x1520
    if ($size -match '(\d+)x(\d+)') {
        $w = [int]$Matches[1]; $h = [int]$Matches[2]
        $null = AdbShell "input tap $([int]($w/2)) $([int]($h*0.35))"   # фокус в терминал ВЫШЕ клавиатуры
        Start-Sleep -Milliseconds 500
    }
    $null = AdbSerial shell "input text '$esc'"
    Start-Sleep -Milliseconds 300
    $null = AdbSerial shell input keyevent 66   # ENTER
    Write-Host "   ввёл: $Text"
}

# ---------------------------------------------------------------- фаза 5: ввод одной строки
$line = "pkg i -y curl; curl -s http://127.0.0.1:$Port/n.sh -o n.sh; bash n.sh"
if (-not $NoType) {
    Write-Host "== [5/7] ввод команды в Termux"
    Inject-Line -Text $line
} else {
    Write-Host "== [5/7] -NoType: введи в терминал Termux вручную:"
    Write-Host "   $line"
}

# ---------------------------------------------------------------- фаза 6: мониторинг
Write-Host "== [6/7] мониторинг прогресса (лог: $ProgLog)"
$deadline = (Get-Date).AddSeconds($TimeoutSec)
$start = Get-Date
$seen = 0
$failed = $false
$retried = $NoType.IsPresent
while ((Get-Date) -lt $deadline) {
    if (Test-Path $ProgLog) {
        $all = @(Get-Content $ProgLog)
        if ($all.Count -gt $seen) {
            $all[$seen..($all.Count-1)] | ForEach-Object { Write-Host "   $_" }
            $seen = $all.Count
        }
        $last = $all | Select-Object -Last 1
        if ($last -match 'DONE')  { Write-Host "== ГОТОВО"; break }
        if ($last -match 'FAIL:') { $failed = $true; Write-Warning "Провал: $last"; break }
    } elseif (-not $retried -and ((Get-Date) - $start).TotalSeconds -gt 60) {
        # минута тишины: команда могла не дойти (фокус, keyguard) — пробуем ещё раз
        $retried = $true
        Write-Warning "60 секунд тишины — повторяю ввод (экран должен быть разблокирован, Termux на переднем плане)"
        Inject-Line -Text $line
    }
    Start-Sleep -Seconds 5
}
if ($seen -eq 0) {
    Write-Warning "Прогресса нет. Смотри скриншот в $LogsDir; строка для ручного ввода:"
    Write-Warning "   $line"
}

# ---------------------------------------------------------------- фаза 7: очередь команд (M12.1)
# Ставим демон очереди jhq: дальше deploy.ps1 и test-on-phone.ps1 отправляют
# команды через adb push, без input text (экран, фокус Termux и IME не нужны).
Write-Host "== [7/7] очередь команд jhq"
foreach ($f in "jhq-daemon.sh", "install-queue.sh") {
    Write-LfFile ([IO.File]::ReadAllText((Join-Path $PhoneDir $f))) (Join-Path $Payload $f)
    $null = AdbSerial push (Join-Path $Payload $f) "/sdcard/Download/$f"
}
if (-not $NoType) {
    Inject-Line -Text "bash /sdcard/Download/install-queue.sh"
} else {
    Write-Host "   введи в Termux вручную: bash /sdcard/Download/install-queue.sh"
}
$hbOk = $false
for ($i = 0; $i -lt 15; $i++) {
    Start-Sleep -Seconds 2
    $hb  = (AdbShell "cat /sdcard/Download/jhq/heartbeat 2>/dev/null").Trim()
    $now = (AdbShell "date +%s").Trim()
    if ($hb -match '^\d+$' -and $now -match '^\d+$' -and (([long]$now - [long]$hb) -le 10)) { $hbOk = $true; break }
}
if ($hbOk) {
    $qpid = (AdbShell "cat /sdcard/Download/jhq/daemon.pid 2>/dev/null").Trim()
    Write-Host "   очередь жива: heartbeat свежий, демон pid=$qpid"
} else {
    Write-Warning "Демон очереди не поднялся — см. /sdcard/Download/jhq-install.txt и /sdcard/Download/jhq/daemon.log"
}

# финальные проверки
Write-Host "== финал"
# возвращаем пользователю клавиатуру, которую гасили на время инжекта
$null = AdbShell "ime enable com.google.android.inputmethod.latin/com.android.inputmethod.latin.LatinIME"
$null = AdbShell "ime set com.google.android.inputmethod.latin/com.android.inputmethod.latin.LatinIME"
$svc = AdbShell "dumpsys activity services com.termux"
if ($svc -match 'TermuxService') { Write-Host "   TermuxService: жив" } else { Write-Warning "TermuxService не найден в dumpsys" }
$shot2 = Join-Path $LogsDir ("final-{0:yyyyMMdd-HHmmss}.png" -f (Get-Date))
cmd /c "`"$ADB`" -s $Serial exec-out screencap -p > `"$shot2`""
Write-Host "   скриншот: $shot2"
Write-Host ""
Write-Host "Осталось руками (MIUI): Настройки -> Приложения -> Termux -> Автозапуск = вкл;"
Write-Host "Контроль расхода батареи = 'Нет'. Затем перезагрузи телефон и проверь:"
Write-Host "   powershell -ExecutionPolicy Bypass -File scripts\phone\status.ps1"
if ($failed -or $seen -eq 0) { exit 1 }

