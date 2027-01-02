param(
    [Parameter(Mandatory=$true)][string]$Root,
    [Parameter(Mandatory=$true)][string]$ExpectedVolumeId,
    [Parameter(Mandatory=$true)][string]$ExpectedStoreId,
    [Parameter(Mandatory=$true)][string[]]$PublicRoots
)
$ErrorActionPreference = 'Stop'
$full = [IO.Path]::GetFullPath($Root).TrimEnd('\')
$drive = [IO.Path]::GetPathRoot($full)
if ($drive -notmatch '^[A-Za-z]:\\$' -or $full -eq $drive.TrimEnd('\')) {
    throw 'A private directory on a drive-letter volume is required'
}
$partition = Get-Partition -DriveLetter $drive.Substring(0,1)
if ($partition.AccessPaths -notcontains $ExpectedVolumeId) { throw 'Volume identity mismatch' }
$volume = Get-Volume -DriveLetter $drive.Substring(0,1)
if ($volume.HealthStatus -ne 'Healthy' -or $volume.FileSystem -ne 'NTFS') {
    throw 'Expected a healthy NTFS volume'
}
$item = Get-Item -LiteralPath $full
while ($item.FullName -ne $drive) {
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Reparse points are not allowed' }
    $item = $item.Parent
    if (-not $item) { throw 'Cannot verify directory ancestry' }
}
foreach ($public in $PublicRoots) {
    $other = [IO.Path]::GetFullPath($public).TrimEnd('\')
    if ($full.Equals($other, [StringComparison]::OrdinalIgnoreCase) -or
        $full.StartsWith($other + '\', [StringComparison]::OrdinalIgnoreCase) -or
        $other.StartsWith($full + '\', [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Private and public roots overlap'
    }
}
$marker = Join-Path $full '.blackbox-storage-id'
$markerItem = Get-Item -LiteralPath $marker
if (($markerItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
    (Get-Content -LiteralPath $marker -Raw).Trim() -cne $ExpectedStoreId) {
    throw 'Store marker mismatch'
}
[pscustomobject]@{
    volume_id = $ExpectedVolumeId
    filesystem = $volume.FileSystem
    total_bytes = $volume.Size
    free_bytes = $volume.SizeRemaining
    root_owner = (Get-Acl -LiteralPath $full).Owner
    current_identity = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    verified = $true
} | ConvertTo-Json
