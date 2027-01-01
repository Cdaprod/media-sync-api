param([Parameter(Mandatory=$true)][string]$PrivateDirectory,[switch]$InspectUnreferenced)
$ErrorActionPreference = 'Stop'
$receipt = Join-Path $PrivateDirectory 'backup-intelligence-reconciliation.json'
if ($InspectUnreferenced) { $receipt = Join-Path $PrivateDirectory 'backup-unreferenced-reconciliation.json' }
if (Test-Path -LiteralPath $receipt) { throw 'Reconciliation receipt already exists' }
& (Join-Path $PrivateDirectory 'verify_commissioned_backup.ps1') -PrivateDirectory $PrivateDirectory
$backup = Get-Content (Join-Path $PrivateDirectory 'backup-intake-qualification.json') -Raw | ConvertFrom-Json
$vector = Get-Content (Join-Path $PrivateDirectory 'backup-qdrant-qualification.json') -Raw | ConvertFrom-Json
if (-not $backup.verified.verified -or -not $vector.result.verified) { throw 'Verified restore required' }
$storage = (Join-Path $vector.state_path 'storage').Replace('\','/')
$source = $backup.export_path.Replace('\','/')
$restore = $backup.restore_path.Replace('\','/')
$repo = (Split-Path -Parent (Split-Path -Parent $PSCommandPath)).Replace('\','/')
$name = 'media-store-01-reconcile-' + [Guid]::NewGuid().ToString('N')
& docker run --rm -d --network none --name $name --mount "type=bind,source=$storage,target=/qdrant/storage" `
    --entrypoint /qdrant/qdrant $vector.image --disable-telemetry | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Isolated restored Qdrant startup failed' }
try {
    $extra = @()
    if ($InspectUnreferenced) { $extra = @('--unreferenced-only') }
    $result = & docker run --rm --network "container:$name" --entrypoint python -e PYTHONDONTWRITEBYTECODE=1 `
        --mount "type=bind,source=$repo,target=/workspace,readonly" `
        --mount "type=bind,source=$source,target=/export,readonly" `
        --mount "type=bind,source=$restore,target=/restore,readonly" -w /workspace `
        media-sync-api-blackbox:media-store-01-fbeeb95 -m scripts.reconcile_intelligence_restore `
        --source /export --restore /restore --confirm-isolated @extra
    if ($LASTEXITCODE -ne 0) { throw 'Intelligence reconciliation failed' }
    $parsed = $result | ConvertFrom-Json
    [IO.File]::WriteAllText($receipt,($parsed | ConvertTo-Json -Depth 6))
    $parsed | ConvertTo-Json -Depth 6 -Compress
} finally {
    & docker stop $name 2>$null | Out-Null
}
