param(
    [Parameter(Mandatory=$true)][string]$Root,
    [Parameter(Mandatory=$true)][string]$ExpectedVolumeId,
    [Parameter(Mandatory=$true)][string]$ExpectedBackupId,
    [Parameter(Mandatory=$true)][string[]]$ExcludedRoots
)
$ErrorActionPreference = 'Stop'
$full = [IO.Path]::GetFullPath($Root).TrimEnd('\')
$drive = [IO.Path]::GetPathRoot($full)
if ($drive -notmatch '^[A-Za-z]:\\$' -or $full -eq $drive.TrimEnd('\')) { throw 'Private directory required' }
$partition = Get-Partition -DriveLetter $drive.Substring(0,1)
$volume = Get-Volume -DriveLetter $drive.Substring(0,1)
if ($partition.AccessPaths -notcontains $ExpectedVolumeId -or $volume.HealthStatus -ne 'Healthy' -or $volume.FileSystem -ne 'NTFS') {
    throw 'Backup volume identity mismatch'
}
$item = Get-Item -LiteralPath $full
while ($item.FullName -ne $drive) {
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Reparse point rejected' }
    $item = $item.Parent
    if (-not $item) { throw 'Cannot verify directory ancestry' }
}
foreach ($excluded in $ExcludedRoots) {
    $other = [IO.Path]::GetFullPath($excluded).TrimEnd('\')
    if ($full.Equals($other, [StringComparison]::OrdinalIgnoreCase) -or
        $full.StartsWith($other + '\', [StringComparison]::OrdinalIgnoreCase) -or
        $other.StartsWith($full + '\', [StringComparison]::OrdinalIgnoreCase)) { throw 'Backup namespace overlaps another root' }
}
$marker = Get-Item -LiteralPath (Join-Path $full '.blackbox-backup-id')
if (($marker.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
    (Get-Content -LiteralPath $marker.FullName -Raw).Trim() -cne $ExpectedBackupId) { throw 'Backup identity mismatch' }
[pscustomobject]@{verified=$true;free_bytes=$volume.SizeRemaining;total_bytes=$volume.Size} | ConvertTo-Json
