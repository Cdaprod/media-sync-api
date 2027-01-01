param(
    [Parameter(Mandatory=$true)][ValidatePattern('^[0-9a-f]{64}$')][string]$PublicKeySha256,
    [Parameter(Mandatory=$true)][string]$PrivateDirectory
)
$ErrorActionPreference = 'Stop'
# Supply the fingerprint verified independently with the MacBook workstream.
$request = Join-Path $PrivateDirectory "enrollment/requests/$PublicKeySha256.pem"
$destination = Join-Path $PrivateDirectory "enrollment/bundles/$PublicKeySha256.bin"
if (Test-Path -LiteralPath $destination) { throw 'Enrollment was already approved' }
$rsa = [Security.Cryptography.RSA]::Create()
$plain = $null
$bundle = $null
try {
    $pem = [IO.File]::ReadAllText($request)
    if ($pem -notmatch '^\s*-----BEGIN PUBLIC KEY-----') { throw 'Public key required' }
    $rsa.ImportFromPem($pem)
    $actual = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($rsa.ExportSubjectPublicKeyInfo())).ToLowerInvariant()
    if ($actual -cne $PublicKeySha256 -or $rsa.KeySize -lt 3072 -or $rsa.KeySize -gt 4096) {
        throw 'Public key identity or size mismatch'
    }
    $protected = [IO.File]::ReadAllBytes((Join-Path $PrivateDirectory 'secrets/bundle.dpapi'))
    $plain = [Security.Cryptography.ProtectedData]::Unprotect($protected,$null,[Security.Cryptography.DataProtectionScope]::CurrentUser)
    $bundle = [Text.Encoding]::UTF8.GetString($plain) | ConvertFrom-Json
    $payload = @{store_id=$bundle.store_id;read_token=$bundle.read_token;write_token=$bundle.write_token} | ConvertTo-Json -Compress
    $bytes = [Text.Encoding]::UTF8.GetBytes($payload)
    try {
        $encrypted = $rsa.Encrypt($bytes,[Security.Cryptography.RSAEncryptionPadding]::OaepSHA256)
        $stream = [IO.File]::Open($destination,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
        try { $stream.Write($encrypted,0,$encrypted.Length) } finally { $stream.Dispose() }
    } finally { [Array]::Clear($bytes,0,$bytes.Length); $payload = $null }
    Write-Output 'Encrypted enrollment bundle approved for the verified public key.'
} finally {
    if ($plain) { [Array]::Clear($plain,0,$plain.Length) }
    $bundle = $null
    $rsa.Dispose()
}
