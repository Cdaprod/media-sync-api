param([Parameter(Mandatory=$true)][string]$PrivateDirectory)
$ErrorActionPreference = 'Stop'
$repository = Split-Path -Parent (Split-Path -Parent $PSCommandPath)
$tools = Join-Path $PrivateDirectory 'backup-intake-tools'
$configuration = Join-Path $PrivateDirectory 'backup-intake-config.json'
$secret = Join-Path $PrivateDirectory 'secrets/backup-intake.dpapi'
if ((Test-Path -LiteralPath $tools) -or (Test-Path -LiteralPath $configuration) -or (Test-Path -LiteralPath $secret)) {
    throw 'An intake already exists. Inspect it before commissioning another.'
}
foreach ($name in @('verify_blackbox_backup_volume.ps1','verify_commissioned_backup.ps1','backup-intake-seal','backup-intake-enrollment')) {
    if (Test-Path -LiteralPath (Join-Path $PrivateDirectory $name)) { throw 'Protected intake path already exists' }
}
if (Get-NetTCPConnection -State Listen -LocalPort 9444,9445 -ErrorAction SilentlyContinue) { throw 'Intake ports already in use' }
$backup = Get-Content -LiteralPath (Join-Path $PrivateDirectory 'runtime/backup-commissioning.json') -Raw | ConvertFrom-Json
$guard = Join-Path $repository 'scripts/verify_blackbox_backup_volume.ps1'
$guardArgs = @{Root=$backup.root;ExpectedVolumeId=$backup.volume_id;ExpectedBackupId=$backup.backup_id;ExcludedRoots=@($backup.excluded_roots)}
$verified = & $guard @guardArgs | ConvertFrom-Json
if (-not $verified.verified -or $verified.free_bytes -lt 300GB) { throw 'Backup volume or capacity verification failed' }
$token = [Convert]::ToBase64String([Security.Cryptography.RandomNumberGenerator]::GetBytes(32)).TrimEnd('=').Replace('+','-').Replace('/','_')
$plain = [Text.Encoding]::UTF8.GetBytes((@{backup_write_token=$token} | ConvertTo-Json -Compress))
try {
    $protected = [Security.Cryptography.ProtectedData]::Protect($plain,$null,[Security.Cryptography.DataProtectionScope]::CurrentUser)
    [IO.File]::WriteAllBytes($secret,$protected)
    $hash = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData([Text.Encoding]::ASCII.GetBytes($token))).ToLowerInvariant()
} finally { [Array]::Clear($plain,0,$plain.Length); $token = $null }
[void][IO.Directory]::CreateDirectory((Join-Path $tools 'scripts'))
foreach ($name in @('intelligence_transfer.py','intelligence_snapshot.py','blackbox_enrollment.py')) {
    Copy-Item -LiteralPath (Join-Path $repository "scripts/$name") -Destination (Join-Path $tools "scripts/$name")
}
foreach ($name in @('verify_blackbox_backup_volume.ps1','verify_commissioned_backup.ps1')) {
    Copy-Item -LiteralPath (Join-Path $repository "scripts/$name") -Destination (Join-Path $PrivateDirectory $name)
}
$staging = Join-Path $backup.root ('intake-' + [Guid]::NewGuid().ToString('N'))
[void][IO.Directory]::CreateDirectory($staging)
$envLines = Get-Content -LiteralPath (Join-Path $PrivateDirectory 'runtime/compose.env')
$tlsLine = $envLines | Where-Object {$_ -like 'BLACKBOX_TLS_DIRECTORY=*'}
if (@($tlsLine).Count -ne 1) { throw 'TLS configuration unavailable' }
$tls = $tlsLine.Substring('BLACKBOX_TLS_DIRECTORY='.Length)
$pwsh = (Get-Command pwsh.exe).Source
$python = (& python -c 'import sys; print(sys.executable)').Trim()
$config = @{
    bind='192.168.0.25'; port=9445; staging=$staging; seal_path=(Join-Path $PrivateDirectory 'backup-intake-seal');
    token_sha256=$hash; max_bytes=50GB; reserve_bytes=100GB;
    expires_unix=[DateTimeOffset]::UtcNow.AddMinutes(120).ToUnixTimeSeconds();
    cert=(Join-Path $tls 'cert.pem'); key=(Join-Path $tls 'key.pem');
    guard_argv=@($pwsh,'-NoProfile','-File',(Join-Path $PrivateDirectory 'verify_commissioned_backup.ps1'),'-PrivateDirectory',$PrivateDirectory)
}
[IO.File]::WriteAllText($configuration,($config | ConvertTo-Json -Depth 5))
$enrollment = Join-Path $PrivateDirectory 'backup-intake-enrollment'
[void][IO.Directory]::CreateDirectory($enrollment)
$server = Start-Process -FilePath $python -ArgumentList @('-m','scripts.intelligence_transfer','serve','--config',('"' + $configuration + '"')) -WorkingDirectory $tools -WindowStyle Hidden -PassThru
$enroller = Start-Process -FilePath $python -ArgumentList @('-m','scripts.blackbox_enrollment','serve','--bind','192.168.0.25','--port','9444','--seconds','7200',
    '--directory',('"' + $enrollment + '"'),'--ca',('"' + (Join-Path $PrivateDirectory 'ca.pem') + '"'),
    '--cert',('"' + (Join-Path $tls 'cert.pem') + '"'),'--key',('"' + (Join-Path $tls 'key.pem') + '"')) -WorkingDirectory $tools -WindowStyle Hidden -PassThru
[IO.File]::WriteAllText((Join-Path $PrivateDirectory 'backup-intake-processes.json'),(@{server=$server.Id;enroller=$enroller.Id} | ConvertTo-Json))
Write-Output 'Private backup intake and pinned enrollment started for up to two hours.'
