param([Parameter(Mandatory=$true)][string]$RuntimeDirectory)
$ErrorActionPreference = 'Stop'
# All deployment-specific values live in the protected runtime directory.
$config = Get-Content -LiteralPath (Join-Path $RuntimeDirectory 'commissioning.json') -Raw | ConvertFrom-Json
$envFile = Join-Path $RuntimeDirectory 'compose.env'
$compose = Join-Path $RuntimeDirectory 'blackbox-origin.compose.yaml'
$guard = Join-Path $RuntimeDirectory 'verify_blackbox_volume.ps1'
$guardArgs = @{Root=$config.root; ExpectedVolumeId=$config.volume_id; ExpectedStoreId=$config.store_id; PublicRoots=@($config.public_roots)}
$verified = & $guard @guardArgs | ConvertFrom-Json
if (-not $verified.verified) { throw 'Volume identity verification failed' }
$image = (& docker image inspect $config.image_tag --format '{{.Id}}' 2>$null)
if ($LASTEXITCODE -ne 0 -or $image -ne $config.image_id) { throw 'Image identity mismatch' }
$running = (& docker inspect blackbox-origin-blackbox-origin-1 --format '{{.State.Running}} {{.Image}}' 2>$null)
if ($LASTEXITCODE -eq 0 -and $running -eq ("true " + $config.image_id)) { return }
if ($LASTEXITCODE -eq 0 -and $running -like 'true *') { throw 'Unexpected running image' }
& docker compose --env-file $envFile -p blackbox-origin -f $compose up -d --pull never --no-build
if ($LASTEXITCODE -ne 0) { throw 'Private origin start failed' }
