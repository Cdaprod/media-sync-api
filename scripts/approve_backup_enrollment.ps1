param(
    [Parameter(Mandatory=$true)][ValidatePattern('^[0-9a-f]{64}$')][string]$PublicKeySha256,
    [Parameter(Mandatory=$true)][string]$PrivateDirectory,
    [Parameter(Mandatory=$true)][string]$EnrollmentDirectory
)
$ErrorActionPreference = 'Stop'
$request = Join-Path $EnrollmentDirectory "requests/$PublicKeySha256.pem"
$destination = Join-Path $EnrollmentDirectory "bundles/$PublicKeySha256.bin"
if (Test-Path -LiteralPath $destination) { throw 'Enrollment already approved' }
$rsa = [Security.Cryptography.RSA]::Create()
$plain = $null
try {
    $rsa.ImportFromPem([IO.File]::ReadAllText($request))
    $actual = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($rsa.ExportSubjectPublicKeyInfo())).ToLowerInvariant()
    if ($actual -cne $PublicKeySha256 -or $rsa.KeySize -lt 3072 -or $rsa.KeySize -gt 4096) { throw 'Public key mismatch' }
    $plain = [Security.Cryptography.ProtectedData]::Unprotect(
        [IO.File]::ReadAllBytes((Join-Path $PrivateDirectory 'secrets/backup-intake.dpapi')),
        $null,[Security.Cryptography.DataProtectionScope]::CurrentUser)
    $encrypted = $rsa.Encrypt($plain,[Security.Cryptography.RSAEncryptionPadding]::OaepSHA256)
    $stream = [IO.File]::Open($destination,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
    try { $stream.Write($encrypted,0,$encrypted.Length) } finally { $stream.Dispose() }
    Write-Output 'Scoped backup credential encrypted for the verified enrollment key.'
} finally {
    if ($plain) { [Array]::Clear($plain,0,$plain.Length) }
    $rsa.Dispose()
}
