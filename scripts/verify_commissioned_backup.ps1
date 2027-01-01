param([Parameter(Mandatory=$true)][string]$PrivateDirectory)
$ErrorActionPreference = 'Stop'
$config = Get-Content -LiteralPath (Join-Path $PrivateDirectory 'runtime/backup-commissioning.json') -Raw | ConvertFrom-Json
$guard = Join-Path $PrivateDirectory 'verify_blackbox_backup_volume.ps1'
$arguments = @{
    Root=$config.root
    ExpectedVolumeId=$config.volume_id
    ExpectedBackupId=$config.backup_id
    ExcludedRoots=@($config.excluded_roots)
}
$result = & $guard @arguments | ConvertFrom-Json
if (-not $result.verified) { throw 'Backup identity verification failed' }
