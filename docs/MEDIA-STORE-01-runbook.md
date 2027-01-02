# Production commissioning runbook

This procedure is a prepared plan. Execute production steps only after the
owner separately approves the listener, private network binding, credentials,
TLS, storage provisioning and backup policy. Private-media migration and
durable eviction require separate approvals.

## Preflight

1. Confirm the approved private directory is on the intended B: volume.
   Obtain the expected volume GUID and store ID from the private checkpoint.
   Verify every registered public source root is disjoint. The current public
   bind is `B:/Video/Projects`. Do not mount the B: root into the public service.
2. Provision the directory, marker, ACLs, credential policy and certificate
   through the approved owner-controlled process. Grant the container service
   identity read/write access to the private directory and read-only access
   to the policy and TLS material. Use a certificate with the approved
   private service hostname in its SAN. Do not record tokens or keys in Git.
3. Establish backup and a tested isolated restore. Set the approved ceiling
   and reserve. The v1 defaults support a 20 GiB ceiling and 5 GiB reserve.
   Confirm the private IP is assigned to the approved interface and firewall
   policy permits only the authorized BlackBox server. Do not use a wildcard
   bind or the public Caddy listener.

The commands below assume the approved environment variables have been
provided securely. `BLACKBOX_PUBLIC_ROOTS` is the complete semicolon-separated
list of host paths corresponding to public source roots. Store IDs and tokens
must not be copied into shell history or logs.

## Verify and start

Run from the reviewed repository checkout. The image receipt is
[recorded here](qualification/MEDIA-STORE-01-artifact-fbeeb95.json).

```powershell
$ErrorActionPreference = 'Stop'
$expectedArchive = '613ad40751b5ca909e84f90c9e7bc342c71d46ce42a0163d8e8a496cd0d0789a'
$expectedImage = 'sha256:73ae979bd8928baf21c3c100783403b87929a34e51c3b1a2164bde4469fec996'
$archive = Join-Path $env:BLACKBOX_ARTIFACT_DIR 'blackbox-origin-image.tar'
if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant() -ne $expectedArchive) {
    throw 'Archive identity mismatch'
}
& ./scripts/verify_blackbox_volume.ps1 -Root $env:BLACKBOX_HOST_ROOT `
    -ExpectedVolumeId $env:BLACKBOX_VOLUME_ID -ExpectedStoreId $env:BLACKBOX_STORE_ID `
    -PublicRoots ($env:BLACKBOX_PUBLIC_ROOTS.Split(';'))
```

Use the image tag `media-sync-api-blackbox:media-store-01-fbeeb95` for
`BLACKBOX_ORIGIN_IMAGE`. Verify its immutable ID before starting. The
following activation commands require the production authorization above.

```powershell
docker image load --input $archive
if ($LASTEXITCODE -ne 0) { throw 'Image load failed' }
$actualImage = docker image inspect $env:BLACKBOX_ORIGIN_IMAGE --format '{{.Id}}'
if ($LASTEXITCODE -ne 0 -or $actualImage -ne $expectedImage) { throw 'Image identity mismatch' }
docker compose -p blackbox-origin -f docker/blackbox-origin.compose.example.yaml config --quiet
if ($LASTEXITCODE -ne 0) { throw 'Compose validation failed' }
docker compose -p blackbox-origin -f docker/blackbox-origin.compose.example.yaml up -d --pull never --no-build
if ($LASTEXITCODE -ne 0) { throw 'Private origin startup failed' }
```

The Compose example disables automatic restart. Re-run the host volume guard
before each start until an approved host supervisor implements that guard.
The listener independently checks its mount point and marker on every request.
Keep the existing public media-sync deployment unchanged.

## Qualify

From the authorized BlackBox server, securely configure
`BLACKBOX_DESKTOP_ORIGIN`, `BLACKBOX_DESKTOP_STORE_ID` and
`BLACKBOX_DESKTOP_READ_TOKEN`. Set `BLACKBOX_DESKTOP_CA_FILE` only when the
approved CA is outside the system trust store. Use the actual service hostname.
The read-only probe validates TLS, hostname and store identity.

```powershell
python -m scripts.verify_blackbox_origin
```

After approval for synthetic publication, configure the distinct
`BLACKBOX_DESKTOP_WRITE_TOKEN` through the secret manager and run
`python -m scripts.verify_blackbox_origin --publish-synthetic`. This writes
a persistent 64 KiB synthetic object and verifies a range. Measure latency
and throughput from the MacBook on the approved private route. Test credential
rotation and revocation using the mounted policy directory. Revoke the old
hash after the bounded overlap. Verify public routes cannot access the store.

Coordinate with PLAYBACK-01 before enabling the server-side adapter. Qualify
actual web, MCP, native and iPhone presentation, continuation, seeks,
outage, restart and revocation. Keep source acquisition and budgets unchanged.
Obtain separate approval before any personal-media transfer. Run the migration
planner in dry-run mode and retain all durable copies until every gate passes.

## Roll back

Disable the BlackBox desktop adapter and retain local references and copies.
Stop only the private service using the command below. Preserve the private
volume and logs. If an approved previous private image is needed, verify its
archive and image identity, repeat the volume guard and restart with that
image. The public service remains untouched.

```powershell
docker compose -p blackbox-origin -f docker/blackbox-origin.compose.example.yaml stop
if ($LASTEXITCODE -ne 0) { throw 'Private origin stop failed' }
```

The [isolated rollback test](qualification/MEDIA-STORE-01-rollback.json)
verified cross-image object and range compatibility. A production cutover,
host reboot and backup restore still require owner-controlled qualification.

## Guarded desktop recovery

The desktop commissioning uses a limited-user scheduled task named
`BlackBox-MEDIA-STORE-01-Origin` at logon and every five minutes. It runs
`start_blackbox_origin.ps1` from the protected runtime directory. The script
checks the physical volume, marker, public-root separation and immutable image
before starting the private container. Docker Desktop must be available in
the logged-in user's session. A successful task run does not prove host
reboot recovery. The container itself has automatic restart disabled.

For rollback, disable the guarded task before stopping the private service.
Keep the canonical volume and all local copies. The existing public service
remains untouched. Record any recovery test in the linked checkpoint.

The [desktop commissioning receipt](qualification/MEDIA-STORE-01-production-desktop.json)
contains synthetic measurements and explicit limits on their interpretation.
The [enrollment procedure](MEDIA-STORE-01-enrollment.md) describes the temporary
pinned TLS exchange. MacBook playback and real-media migration require separate
evidence from the BlackBox workstream.
