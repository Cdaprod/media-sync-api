param(
    [Parameter(Mandatory=$true)][string]$PrivateDirectory,
    [Parameter(Mandatory=$true)][string]$CandidateDirectory,
    [Parameter(Mandatory=$true)][string]$PrivateIp
)
$ErrorActionPreference = 'Stop'
if (Test-Path -LiteralPath $CandidateDirectory) { throw 'Candidate directory already exists' }
$plain = [Security.Cryptography.ProtectedData]::Unprotect(
    [IO.File]::ReadAllBytes((Join-Path $PrivateDirectory 'secrets/bundle.dpapi')),
    $null,[Security.Cryptography.DataProtectionScope]::CurrentUser)
$caKey = [Security.Cryptography.RSA]::Create()
$key = [Security.Cryptography.RSA]::Create(3072)
try {
    $bundle = [Text.Encoding]::UTF8.GetString($plain) | ConvertFrom-Json
    $caKey.ImportFromPem($bundle.ca_private_key)
    $publicCA = [Security.Cryptography.X509Certificates.X509Certificate2]::CreateFromPem(
        [IO.File]::ReadAllText((Join-Path $PrivateDirectory 'ca.pem')))
    $ca = [Security.Cryptography.X509Certificates.RSACertificateExtensions]::CopyWithPrivateKey($publicCA,$caKey)
    $req = [Security.Cryptography.X509Certificates.CertificateRequest]::new(
        'CN=cda-desktop',$key,[Security.Cryptography.HashAlgorithmName]::SHA256,
        [Security.Cryptography.RSASignaturePadding]::Pkcs1)
    $san = [Security.Cryptography.X509Certificates.SubjectAlternativeNameBuilder]::new()
    $san.AddIpAddress([Net.IPAddress]::Parse($PrivateIp))
    $san.AddDnsName('cda-desktop')
    $san.AddDnsName('cda-desktop.local')
    $req.CertificateExtensions.Add($san.Build())
    $req.CertificateExtensions.Add([Security.Cryptography.X509Certificates.X509BasicConstraintsExtension]::new($false,$false,0,$true))
    $req.CertificateExtensions.Add([Security.Cryptography.X509Certificates.X509KeyUsageExtension]::new(
        [Security.Cryptography.X509Certificates.X509KeyUsageFlags]::DigitalSignature -bor
        [Security.Cryptography.X509Certificates.X509KeyUsageFlags]::KeyEncipherment,$true))
    $oids = [Security.Cryptography.OidCollection]::new()
    [void]$oids.Add([Security.Cryptography.Oid]::new('1.3.6.1.5.5.7.3.1'))
    $req.CertificateExtensions.Add([Security.Cryptography.X509Certificates.X509EnhancedKeyUsageExtension]::new($oids,$true))
    $req.CertificateExtensions.Add([Security.Cryptography.X509Certificates.X509SubjectKeyIdentifierExtension]::new($req.PublicKey,$false))
    $req.CertificateExtensions.Add([Security.Cryptography.X509Certificates.X509AuthorityKeyIdentifierExtension]::CreateFromCertificate($ca,$true,$false))
    $serial = [Security.Cryptography.RandomNumberGenerator]::GetBytes(16)
    $serial[0] = $serial[0] -band 0x7f
    $leaf = $req.Create($ca,[DateTimeOffset]::UtcNow.AddMinutes(-3),[DateTimeOffset]::UtcNow.AddYears(1),$serial)
    [void][IO.Directory]::CreateDirectory($CandidateDirectory)
    [IO.File]::WriteAllText((Join-Path $CandidateDirectory 'cert.pem'),$leaf.ExportCertificatePem())
    [IO.File]::WriteAllText((Join-Path $CandidateDirectory 'key.pem'),$key.ExportPkcs8PrivateKeyPem())
    $leaf.Dispose()
    $ca.Dispose()
    $publicCA.Dispose()
    Write-Output 'Candidate TLS certificate created with authority and subject key identifiers.'
} finally {
    [Array]::Clear($plain,0,$plain.Length)
    $bundle = $null
    $caKey.Dispose()
    $key.Dispose()
}
