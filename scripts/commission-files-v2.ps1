param(
    [switch]$Activate, [switch]$Resume, [switch]$Rollback,
    [string]$RuntimeDirectory = (Join-Path $env:LOCALAPPDATA 'BlackBox/MediaStore01/runtime'),
    [string]$Repository, [string]$Python
)
$ErrorActionPreference = 'Stop'
$private = Split-Path $RuntimeDirectory -Parent
$stage = Join-Path $RuntimeDirectory 'files-v2'
$active = Join-Path $stage 'active.json'
$original = Get-Content (Join-Path $RuntimeDirectory 'commissioning.json') -Raw | ConvertFrom-Json
$id = 'sha256:9237ceeac72d7ad6a298d01f301735462ff4d688094085a14bcecc0e0701ce5a'
$tag = 'media-sync-api-blackbox:files-source-v2'
$guardArgs = @{Root=$original.root; ExpectedVolumeId=$original.volume_id; ExpectedStoreId=$original.store_id; PublicRoots=@($original.public_roots)}
$verified = & (Join-Path $RuntimeDirectory 'verify_blackbox_volume.ps1') @guardArgs | ConvertFrom-Json
if (-not $verified.verified -or (Get-Partition -DriveLetter B).AccessPaths -notcontains $original.volume_id) { throw 'Volume identity mismatch' }
$item = Get-Item -LiteralPath 'B:\Video\Projects'
while ($item.FullName -ne 'B:\') {
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Source reparse point rejected' }
    $item = $item.Parent
    if (-not $item) { throw 'Source ancestry unavailable' }
}
if ((& docker image inspect $tag --format '{{.Id}}' 2>$null) -ne $id) { throw 'Source image identity mismatch' }
function Invoke-SourceCompose([string]$Action) {
    & docker compose --env-file (Join-Path $stage 'compose.env') -p blackbox-files-v2 -f (Join-Path $stage 'source.compose.yaml') $Action blackbox-files
    if ($LASTEXITCODE -ne 0) { throw 'Source service operation failed' }
}
function Start-Source {
    & docker compose --env-file (Join-Path $stage 'compose.env') -p blackbox-files-v2 -f (Join-Path $stage 'source.compose.yaml') up -d --pull never --no-build --no-deps blackbox-files
    if ($LASTEXITCODE -ne 0) { throw 'Source service start failed' }
}
$container = 'blackbox-files-v2-blackbox-files-1'
if ($Rollback) {
    if (-not (Test-Path -LiteralPath $active)) { throw 'No active source release' }
    Invoke-SourceCompose 'stop'
    Move-Item -LiteralPath $active -Destination (Join-Path $stage 'rolled-back.json')
    Write-Output 'Private filesystem listener stopped'
    return
}
if (-not $Activate -and -not $Resume) {
    if (-not (Test-Path -LiteralPath $active)) { throw 'Source release is inactive' }
    $running = & docker inspect $container --format '{{.State.Running}} {{.Image}}' 2>$null
    if ($running -eq ('true ' + $id)) { return }
    if ($LASTEXITCODE -eq 0 -and $running -like 'true *') { throw 'Unexpected source image' }
    Start-Source
    return
}
if (-not $Repository -or -not $Python -or ($Activate -and $Resume)) { throw 'Invalid activation state' }
if (($Activate -and (Test-Path -LiteralPath $stage)) -or
    ($Resume -and (-not (Test-Path -LiteralPath $stage) -or (Test-Path -LiteralPath $active)))) { throw 'Invalid activation state' }
$live = & docker inspect blackbox-origin-blackbox-origin-1 --format '{{.State.Running}} {{.Image}}'
if ($live -ne ('true ' + $original.image_id)) { throw 'Canonical origin changed' }
$sourceId = (Get-Content (Join-Path $RuntimeDirectory 'files-source-id.txt') -Raw).Trim()
if ($sourceId -notmatch '^desktop-files-[a-f0-9]{32}$') { throw 'Invalid source identity' }
if ($Activate) {
    [void][IO.Directory]::CreateDirectory($stage)
    Copy-Item -LiteralPath (Join-Path $Repository 'docker/blackbox-files.private.compose.yaml') -Destination (Join-Path $stage 'source.compose.yaml')
} elseif ((Get-FileHash -LiteralPath (Join-Path $Repository 'docker/blackbox-files.private.compose.yaml')).Hash -ne
          (Get-FileHash -LiteralPath (Join-Path $stage 'source.compose.yaml')).Hash) { throw 'Staged source configuration changed' }
Copy-Item -LiteralPath $PSCommandPath -Destination (Join-Path $stage 'start.ps1') -Force
Copy-Item -LiteralPath (Join-Path $Repository 'scripts/verify-files-origin.py') -Destination (Join-Path $stage 'verify-files-origin.py') -Force
$lines = @(Get-Content (Join-Path $RuntimeDirectory 'compose.env'))
$lines += @(('BLACKBOX_FILES_IMAGE=' + $tag), ('BLACKBOX_FILES_SOURCE_ID=' + $sourceId),
    'BLACKBOX_FILES_HOST_ROOT=B:/Video/Projects', ('BLACKBOX_FILES_POLICY=' + (Join-Path $private 'auth/files.sha256')))
if ($Activate) {
    [IO.File]::WriteAllLines((Join-Path $stage 'compose.env'), [string[]]$lines, [Text.UTF8Encoding]::new($false))
} elseif (@(Compare-Object -ReferenceObject $lines -DifferenceObject @(Get-Content (Join-Path $stage 'compose.env'))).Count -ne 0) {
    throw 'Staged source environment changed'
}
& docker compose --env-file (Join-Path $stage 'compose.env') -p blackbox-files-v2 -f (Join-Path $stage 'source.compose.yaml') config --quiet
if ($LASTEXITCODE -ne 0) { throw 'Source configuration invalid' }
$startup = Join-Path $RuntimeDirectory 'start_blackbox_origin.ps1'
$backup = Join-Path $RuntimeDirectory 'start_blackbox_origin.ps1.before-files-v2'
$startupText = [IO.File]::ReadAllText($startup)
$anchor = '$ErrorActionPreference = ''Stop'''
if ([regex]::Matches($startupText,[regex]::Escape($anchor)).Count -ne 1) { throw 'Startup guard changed' }
if (Test-Path -LiteralPath $backup) {
    if ((Get-FileHash -LiteralPath $startup).Hash -ne (Get-FileHash -LiteralPath $backup).Hash) { throw 'Startup backup differs' }
} else { [IO.File]::Copy($startup, $backup, $false) }
$hook = @'

$filesStage = Join-Path $RuntimeDirectory 'files-v2'
if (Test-Path -LiteralPath (Join-Path $filesStage 'active.json')) {
    try { & (Join-Path $filesStage 'start.ps1') -RuntimeDirectory $RuntimeDirectory }
    catch { Write-Warning 'Filesystem listener unavailable; continuing canonical origin startup' }
}
'@
$attempted = $false
try {
    $attempted = $true
    if ($Resume) {
        $running = & docker inspect $container --format '{{.State.Running}} {{.Image}}' 2>$null
        if ($running -ne ('true ' + $id)) { throw 'Staged source image is not running' }
    } else { Start-Source }
    $bundle = [Text.Encoding]::UTF8.GetString([Security.Cryptography.ProtectedData]::Unprotect([IO.File]::ReadAllBytes((Join-Path $private 'secrets/bundle.dpapi')),$null,[Security.Cryptography.DataProtectionScope]::CurrentUser)) | ConvertFrom-Json
    $files = [Text.Encoding]::UTF8.GetString([Security.Cryptography.ProtectedData]::Unprotect([IO.File]::ReadAllBytes((Join-Path $private 'secrets/media-files-01.dpapi')),$null,[Security.Cryptography.DataProtectionScope]::CurrentUser)) | ConvertFrom-Json
    $check = @{origin='https://192.168.0.25:9444'; canonical_origin='https://192.168.0.25:9443'; ca=(Join-Path $private 'ca.pem'); ca_sha256='779930e33a427f51661b68ae43223edeb05b64e8c49ba0473b5f4d17e93577d7'; object_token=$bundle.read_token; store_id=$original.store_id; files_token=$files.read_token; source_id=$sourceId; expected_minimum=74} | ConvertTo-Json -Compress
    $check | & $Python (Join-Path $stage 'verify-files-origin.py')
    if ($LASTEXITCODE -ne 0) { throw 'Source qualification failed' }
    [IO.File]::WriteAllText($startup + '.files-v2.tmp', $startupText.Replace($anchor, $anchor + $hook))
    [IO.File]::Move($startup + '.files-v2.tmp', $startup, $true)
    [IO.File]::WriteAllText($active, (@{image_id=$id; image_tag=$tag} | ConvertTo-Json -Compress))
    Write-Output 'Private filesystem listener commissioned'
} catch {
    if ($attempted) { Invoke-SourceCompose 'stop' }
    throw 'Filesystem commissioning failed; source listener stopped'
} finally {
    $check=$null; $bundle=$null; $files=$null
}
