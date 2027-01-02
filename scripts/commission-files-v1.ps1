param(
    [switch]$Activate, [switch]$Rollback,
    [string]$RuntimeDirectory = (Join-Path $env:LOCALAPPDATA 'BlackBox/MediaStore01/runtime'),
    [string]$Repository, [string]$Python
)
$ErrorActionPreference = 'Stop'
$private = Split-Path $RuntimeDirectory -Parent
$stage = Join-Path $RuntimeDirectory 'files-v1'
$active = Join-Path $stage 'active.json'
$original = Get-Content (Join-Path $RuntimeDirectory 'commissioning.json') -Raw | ConvertFrom-Json
$baseCompose = Join-Path $RuntimeDirectory 'blackbox-origin.compose.yaml'
$oldEnv = Join-Path $RuntimeDirectory 'compose.env'
$candidateTag = 'media-sync-api-blackbox:files-v1-candidate'
$candidateId = 'sha256:5ce2f041be807c120a197b81a6e578bc3f2889b18923737abeb247bd1522f3f9'
$guardArgs = @{Root=$original.root; ExpectedVolumeId=$original.volume_id; ExpectedStoreId=$original.store_id; PublicRoots=@($original.public_roots)}
$verified = & (Join-Path $RuntimeDirectory 'verify_blackbox_volume.ps1') @guardArgs | ConvertFrom-Json
if (-not $verified.verified) { throw 'Canonical volume verification failed' }
$sourceRoot = [IO.Path]::GetFullPath('B:\Video\Projects')
if ((Get-Partition -DriveLetter B).AccessPaths -notcontains $original.volume_id) { throw 'Source volume identity mismatch' }
$item = Get-Item -LiteralPath $sourceRoot
while ($item.FullName -ne 'B:\') {
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Source reparse point rejected' }
    $item = $item.Parent
    if (-not $item) { throw 'Source ancestry unavailable' }
}
$image = & docker image inspect $candidateTag --format '{{.Id}}' 2>$null
if ($LASTEXITCODE -ne 0 -or $image -ne $candidateId) { throw 'Candidate image identity mismatch' }
$container = 'blackbox-origin-blackbox-origin-1'
$running = & docker inspect $container --format '{{.State.Running}} {{.Image}}' 2>$null
$oldRunning = 'true ' + $original.image_id
$newRunning = 'true ' + $candidateId
function Start-Original {
    & docker compose --env-file $oldEnv -p blackbox-origin -f $baseCompose up -d --pull never --no-build --no-deps blackbox-origin
    if ($LASTEXITCODE -ne 0) { throw 'Original service rollback failed' }
}
function Start-Candidate {
    & docker compose --env-file (Join-Path $stage 'compose.env') -p blackbox-origin -f $baseCompose -f (Join-Path $stage 'files.compose.yaml') up -d --pull never --no-build --no-deps blackbox-origin
    if ($LASTEXITCODE -ne 0) { throw 'Candidate service start failed' }
}
if ($Rollback) {
    if (-not (Test-Path -LiteralPath $active) -or $running -ne $newRunning) { throw 'Unexpected rollback state' }
    Start-Original
    Move-Item -LiteralPath $active -Destination (Join-Path $stage 'rolled-back.json')
    Write-Output 'Previous canonical origin restored'
    return
}
if (-not $Activate) {
    if (-not (Test-Path -LiteralPath $active)) { throw 'Filesystem release is not active' }
    if ($running -eq $newRunning) { return }
    if ($LASTEXITCODE -eq 0 -and $running -like 'true *') { throw 'Unexpected running image' }
    Start-Candidate
    return
}
if (-not $Repository -or -not $Python -or $running -ne $oldRunning) { throw 'Unexpected production state' }
if (Test-Path -LiteralPath $stage) { throw 'Filesystem release staging directory already exists' }
[void][IO.Directory]::CreateDirectory($stage)
Copy-Item -LiteralPath (Join-Path $Repository 'docker/blackbox-files.compose.yaml') -Destination (Join-Path $stage 'files.compose.yaml')
Copy-Item -LiteralPath $PSCommandPath -Destination (Join-Path $stage 'start.ps1')
Copy-Item -LiteralPath (Join-Path $Repository 'scripts/verify-files-origin.py') -Destination (Join-Path $stage 'verify-files-origin.py')
$sourceId = (Get-Content (Join-Path $RuntimeDirectory 'files-source-id.txt') -Raw).Trim()
if ($sourceId -notmatch '^desktop-files-[a-f0-9]{32}$') { throw 'Invalid source identity' }
$lines = Get-Content -LiteralPath $oldEnv | ForEach-Object {
    if ($_ -match '^BLACKBOX_ORIGIN_IMAGE=') { 'BLACKBOX_ORIGIN_IMAGE=' + $candidateTag } else { $_ }
}
$lines += 'BLACKBOX_FILES_SOURCE_ID=' + $sourceId
$lines += 'BLACKBOX_FILES_HOST_ROOT=B:/Video/Projects'
[IO.File]::WriteAllLines((Join-Path $stage 'compose.env'), [string[]]$lines, [Text.UTF8Encoding]::new($false))
& docker compose --env-file (Join-Path $stage 'compose.env') -p blackbox-origin -f $baseCompose -f (Join-Path $stage 'files.compose.yaml') config --quiet
if ($LASTEXITCODE -ne 0) { throw 'Compose validation failed' }
$startup = Join-Path $RuntimeDirectory 'start_blackbox_origin.ps1'
$backup = Join-Path $RuntimeDirectory 'start_blackbox_origin.ps1.before-files-v1'
$startupText = [IO.File]::ReadAllText($startup)
$anchor = '$ErrorActionPreference = ''Stop'''
if (([regex]::Matches($startupText,[regex]::Escape($anchor)).Count -ne 1) -or (Test-Path -LiteralPath $backup)) { throw 'Startup guard changed or backup exists' }
[IO.File]::Copy($startup, $backup, $false)
$hook = @'

$filesStage = Join-Path $RuntimeDirectory 'files-v1'
if (Test-Path -LiteralPath (Join-Path $filesStage 'active.json')) {
    & (Join-Path $filesStage 'start.ps1') -RuntimeDirectory $RuntimeDirectory
    return
}
'@
$attempted = $false
try {
    $attempted = $true
    Start-Candidate
    $bundleBytes = [Security.Cryptography.ProtectedData]::Unprotect([IO.File]::ReadAllBytes((Join-Path $private 'secrets/bundle.dpapi')),$null,[Security.Cryptography.DataProtectionScope]::CurrentUser)
    $bundle = [Text.Encoding]::UTF8.GetString($bundleBytes) | ConvertFrom-Json
    $filesBytes = [Security.Cryptography.ProtectedData]::Unprotect([IO.File]::ReadAllBytes((Join-Path $private 'secrets/media-files-01.dpapi')),$null,[Security.Cryptography.DataProtectionScope]::CurrentUser)
    $files = [Text.Encoding]::UTF8.GetString($filesBytes) | ConvertFrom-Json
    $check = @{origin='https://192.168.0.25:9443'; ca=(Join-Path $private 'ca.pem'); ca_sha256='779930e33a427f51661b68ae43223edeb05b64e8c49ba0473b5f4d17e93577d7'; object_token=$bundle.read_token; store_id=$original.store_id; files_token=$files.read_token; source_id=$sourceId; expected_minimum=74} | ConvertTo-Json -Compress
    $check | & $Python (Join-Path $stage 'verify-files-origin.py')
    if ($LASTEXITCODE -ne 0) { throw 'Origin qualification failed' }
    [IO.File]::WriteAllText($startup + '.files-v1.tmp', $startupText.Replace($anchor, $anchor + $hook))
    [IO.File]::Move($startup + '.files-v1.tmp', $startup, $true)
    [IO.File]::WriteAllText($active, (@{image_id=$candidateId; image_tag=$candidateTag} | ConvertTo-Json -Compress))
    Write-Output 'Filesystem origin commissioned with rollback retained'
} catch {
    if ($attempted) { Start-Original }
    throw 'Filesystem commissioning failed; original service restoration attempted'
} finally {
    $check = $null; $bundle = $null; $files = $null; $bundleBytes = $null; $filesBytes = $null
}
