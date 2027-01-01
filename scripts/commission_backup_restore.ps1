param([Parameter(Mandatory=$true)][string]$PrivateDirectory)
$ErrorActionPreference = 'Stop'
$receipt = Join-Path $PrivateDirectory 'backup-intake-qualification.json'
if (Test-Path -LiteralPath $receipt) { throw 'A qualification receipt already exists' }
$configPath = Join-Path $PrivateDirectory 'backup-intake-config.json'
$config = Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json
$seal = Get-Content -LiteralPath $config.seal_path -Raw
if ($seal -notmatch '^[0-9a-f]{64}$') { throw 'A verified seal is required' }
$backup = Get-Content -LiteralPath (Join-Path $PrivateDirectory 'runtime/backup-commissioning.json') -Raw | ConvertFrom-Json
$python = (& python -c 'import sys;print(sys.executable)').Trim()
$generation = [Guid]::NewGuid().ToString('N')
$export = Join-Path $backup.root ("export-" + $generation)
$copy = Join-Path $backup.root ("backup-" + $generation)
$restore = Join-Path $backup.root ("restore-" + $generation)
function Assert-BackupIdentity {
    & (Join-Path $PrivateDirectory 'verify_commissioned_backup.ps1') -PrivateDirectory $PrivateDirectory
}
Assert-BackupIdentity
$materialized = & $python -m scripts.intelligence_transfer materialize --config $configPath --manifest-sha $seal --destination $export
if ($LASTEXITCODE -ne 0) { throw 'Export materialization failed' }
Assert-BackupIdentity
$copied = & $python -m scripts.intelligence_snapshot copy $export $copy --reserve-bytes $config.reserve_bytes
if ($LASTEXITCODE -ne 0) { throw 'Isolated backup copy failed' }
Assert-BackupIdentity
$restored = & $python -m scripts.intelligence_snapshot restore $copy $restore --reserve-bytes $config.reserve_bytes
if ($LASTEXITCODE -ne 0) { throw 'Isolated restore failed' }
Assert-BackupIdentity
$verified = & $python -m scripts.intelligence_snapshot verify $restore
if ($LASTEXITCODE -ne 0) { throw 'Restored inventory verification failed' }
$result = @{materialized=($materialized | ConvertFrom-Json); backup=($copied | ConvertFrom-Json);
    restore=($restored | ConvertFrom-Json); verified=($verified | ConvertFrom-Json);
    export_path=$export; backup_path=$copy; restore_path=$restore; generation=$generation}
[IO.File]::WriteAllText($receipt,($result | ConvertTo-Json -Depth 5))
Write-Output 'Frozen export, backup and isolated restore passed integrity and SQLite verification.'
