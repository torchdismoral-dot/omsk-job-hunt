#Requires -Version 5.1
<#
.SYNOPSIS
  Публикует шторку на GitHub Pages: пересобирает webapp-dist и пушит его
  в отдельный публичный репозиторий omsk-job-hunt-web.

.DESCRIPTION
  GitHub Pages раздаёт статику без инъекций и без платы; основной репозиторий
  остаётся приватным. Каталог web-репозитория лежит рядом с git-корнем
  (D:\CLAUDE CODE\omsk-job-hunt-web) и игнорируется основным репозиторием.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'

$projectRoot = Split-Path -Parent $PSScriptRoot
$gitRoot = Split-Path -Parent $projectRoot
$webRepo = Join-Path $gitRoot 'omsk-job-hunt-web'
$dist = Join-Path $projectRoot 'webapp-dist'

Write-Host '== пересборка webapp-dist'
python (Join-Path $projectRoot 'scripts\build_webapp_dist.py')
if ($LASTEXITCODE -ne 0) { throw 'build_webapp_dist.py завершился с ошибкой' }

if (-not (Test-Path (Join-Path $webRepo '.git'))) {
    throw "нет клона web-репозитория: $webRepo (git clone https://github.com/torchdismoral-dot/omsk-job-hunt-web.git)"
}

Write-Host '== копирование файлов в web-репозиторий'
Copy-Item (Join-Path $dist '*') $webRepo -Force

Write-Host '== коммит и push'
git -C $webRepo add -A
$status = git -C $webRepo status --porcelain
if (-not $status) {
    Write-Host '   изменений нет — push не нужен'
    return
}
git -C $webRepo -c user.name='torchdismoral-dot' -c user.email='torchdismoral-dot@users.noreply.github.com' `
    commit -q -m ("sync шторки OmWork: " + (Get-Date -Format 'yyyy-MM-dd HH:mm'))
git -C $webRepo push -q origin main
Write-Host '== опубликовано: https://torchdismoral-dot.github.io/omsk-job-hunt-web/'
