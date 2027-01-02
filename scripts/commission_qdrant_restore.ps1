param([Parameter(Mandatory=$true)][string]$PrivateDirectory)
$ErrorActionPreference = 'Stop'
$qualification = Join-Path $PrivateDirectory 'backup-intake-qualification.json'
$receipt = Join-Path $PrivateDirectory 'backup-qdrant-qualification.json'
if (Test-Path -LiteralPath $receipt) { throw 'Vector qualification receipt already exists' }
$record = Get-Content -LiteralPath $qualification -Raw | ConvertFrom-Json
if (-not $record.verified.verified) { throw 'Verified isolated restore required' }
& (Join-Path $PrivateDirectory 'verify_commissioned_backup.ps1') -PrivateDirectory $PrivateDirectory
$backup = Get-Content -LiteralPath (Join-Path $PrivateDirectory 'runtime/backup-commissioning.json') -Raw | ConvertFrom-Json
$manifest = Get-Content -LiteralPath (Join-Path $record.restore_path 'manifest.json') -Raw | ConvertFrom-Json
$vectors = @($manifest.files | Where-Object role -eq 'vector')
if ($vectors.Count -lt 1 -or $vectors.Count -gt 100) { throw 'Invalid vector inventory' }
$volume = Get-Volume -DriveLetter B
$vectorBytes = ($vectors | Measure-Object bytes -Sum).Sum
if ($volume.SizeRemaining -lt (100GB + 5 * $vectorBytes)) { throw 'Insufficient isolated restore reserve' }
$generation = [Guid]::NewGuid().ToString('N')
$work = Join-Path $backup.root ("qdrant-restore-" + $generation)
[void][IO.Directory]::CreateDirectory($work)
$storage = Join-Path $work 'storage'
$control = Join-Path $work 'control'
[void][IO.Directory]::CreateDirectory($storage)
[void][IO.Directory]::CreateDirectory($control)
$entries = @($vectors | ForEach-Object { @{snapshot=$_.path;sha256=$_.sha256} })
[IO.File]::WriteAllText((Join-Path $control 'inventory.json'),(@{schema=1;collections=$entries} | ConvertTo-Json -Depth 5))
$name = 'media-store-01-qdrant-restore-' + $generation
$image = 'qdrant/qdrant@sha256:688a2aad51c5d5321b475f797ba54d706c712988b80a20d4a56bc70b321f3649'
$repo = (Split-Path -Parent (Split-Path -Parent $PSCommandPath)).Replace('\','/')
$restore = $record.restore_path.Replace('\','/')
$storage = $storage.Replace('\','/')
$control = $control.Replace('\','/')
if ($vectors.Count -ne 1) { throw 'This commissioning run expects one full-storage snapshot' }
$snapshotArgs = @('--storage-snapshot', ("/snapshot/" + $vectors[0].path))
& docker run -d --network none --name $name --mount "type=bind,source=$storage,target=/qdrant/storage" `
    --mount "type=bind,source=$restore,target=/snapshot,readonly" --entrypoint /qdrant/qdrant `
    $image --disable-telemetry @snapshotArgs | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Isolated Qdrant startup failed' }
try {
    $mode = (& docker inspect $name --format '{{.HostConfig.NetworkMode}}').Trim()
    if ($mode -ne 'none') { throw 'Qdrant network isolation failed' }
    Start-Sleep -Seconds 8
    $running = (& docker inspect $name --format '{{.State.Running}}').Trim()
    if ($running -ne 'true') {
        $diagnostic = Join-Path $PrivateDirectory ("backup-qdrant-startup-" + $generation + '.log')
        $logs = (& docker logs $name 2>&1 | Out-String)
        [IO.File]::WriteAllText($diagnostic,$logs)
        throw 'Isolated Qdrant startup failed. Protected diagnostics retained.'
    }
    $result = & docker run --rm --network "container:$name" --entrypoint python -e PYTHONDONTWRITEBYTECODE=1 `
        --mount "type=bind,source=$repo,target=/workspace,readonly" `
        --mount "type=bind,source=$restore,target=/snapshot,readonly" `
        --mount "type=bind,source=$control,target=/control,readonly" -w /workspace `
        media-sync-api-blackbox:media-store-01-fbeeb95 -m scripts.qualify_qdrant_restore `
        --root /snapshot --inventory /control/inventory.json --confirm-isolated-empty --full-storage
    if ($LASTEXITCODE -ne 0) { throw 'Native isolated vector recovery failed' }
    $parsed = $result | ConvertFrom-Json
    [IO.File]::WriteAllText($receipt,(@{result=$parsed;state_path=$work;image=$image} | ConvertTo-Json -Depth 5))
    $parsed | ConvertTo-Json -Compress
} finally {
    $exists = (& docker inspect $name --format '{{.Id}}' 2>$null)
    if ($LASTEXITCODE -eq 0 -and $exists) {
        & docker stop $name 2>$null | Out-Null
        & docker rm $name | Out-Null
    }
}
