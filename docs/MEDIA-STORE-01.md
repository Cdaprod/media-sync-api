# MEDIA-STORE-01 commissioning

## Ownership and status

[Issue 179](https://github.com/Cdaprod/media-sync-api/issues/179) tracks
commissioning. [PLAYBACK-01](https://github.com/Cdaprod/BlackBox-Companion/issues/68)
owns client qualification and the BlackBox catalog. The
[v1 contract](contracts/blackbox-object-v1.md) is the interface between them.
The private desktop origin is active under the owner's commissioning
authorization. The Mac workstream reported a successful bounded 1/3/all pilot
of 18 existing verified derivatives. Local copies remain intact. Desktop
verified all stored objects before and after a guarded container restart.
See the [real pilot receipt](qualification/MEDIA-STORE-01-real-pilot.json),
[desktop receipt](qualification/MEDIA-STORE-01-production-desktop.json) and
[Mac LAN TLS receipt](qualification/MEDIA-STORE-01-mac-lan-tls.json).
The [authenticated playback receipt](qualification/MEDIA-STORE-01-mac-real-playback.json)
records range delivery and decoding. The Mac workstream also reported three
Chromium presentations in the [linked browser receipt](qualification/MEDIA-STORE-01-mac-browser.json).
The [production intelligence receipt](qualification/MEDIA-STORE-01-intelligence-production.json)
records the frozen export, isolated native restoration, catalog and vector
reconciliation, and a fresh authenticated origin check. Physical iPhone and
native presentation and host reboot remain unverified. The
[intelligence workflow](MEDIA-STORE-01-intelligence-backup.md) uses a separate
backup namespace. The backup shares the desktop volume and does not provide
off-host disaster recovery.

The MacBook owns authorized acquisition, export, canonical generation,
manifests, playback orchestration and bounded caches. The desktop owns
persistent content-addressed derivative bytes and authenticated delivery.
Client authorization remains with BlackBox. No acquisition or budget changes
are part of this work.

## Desktop observation before commissioning

The following records the precommissioning state. The current deployment and
capacity are recorded in the desktop receipt linked above.

On 2026-12-31 the host reported Windows Docker Desktop, Linux containers and
an Ethernet interface. B: was a healthy NTFS volume on disk 2, a WD Green
SN350 1 TB NVMe. The host volume GUID and serial belong in the private
commissioning checkpoint. Capacity was 1,000,203,087,872 bytes with approximately
885.7 GB free at inspection. C: is on disk 1, another NVMe, with approximately
125.6 GB free. Disk 0 reported a Toshiba 500 GB device and a system partition.
The B: drive letter and volume GUID are observed mount identities. A host
reboot was not performed.

The existing `media-sync-api` container binds `B:/Video/Projects` to
`/data/projects` read/write and runs as container root. The Windows directory
owner was the current desktop account. The public API listens on port 8787
and Caddy on 80/443. The running image has no OCI revision label. Of 64
tracked Python files compared with the deployed checkout at
`973b7dcdcf96db9f938f8c86bf2a7cfe9c783506`, 62 matched byte for byte.
`app/api/live_sessions.py` and `app/api/runtime_assets.py` differed.
The exact deployed Git revision remains unverified. Container image
`sha256:e657c773bab15187ee7ec23de79302e6acc0e987ba0aba52c1dfa4a43914ce84`
is the observed runtime identity.

The proposed private directory is `B:/BlackBoxCanonical`, outside the public
project tree. It has not been provisioned. Check all registered public source
roots before approval. Do not mount the B: root or the private directory into
the public service. Docker bind paths alone do not establish the host disk
identity. Validate the Windows volume GUID and private marker on each start.
Use `scripts/verify_blackbox_volume.ps1` with the approved root, expected
volume GUID, store ID and all public roots. It is read-only and rejects
reparse points. The Linux listener also requires an exact mount point and
matching marker. The example disables automatic restart until a host guard
can validate every restart.

Windows backup services were stopped and no usable backup of the proposed
store was established. Backup, restore and host restart remain owner gates.
Existing Caddy health was reachable over HTTP. A validated TLS probe failed
because the served certificate had expired on 2026-10-15. No certificate,
firewall, listener or existing deployment was changed. The private origin
must have its own valid, trusted certificate and approved private route.

## Qualification

The [synthetic report](qualification/MEDIA-STORE-01-synthetic.json) records
isolated Docker TLS loopback and B: bind tests. These are not remote MacBook
network measurements or playback presentation measurements. The test
interrupts the service after a chunk, restarts it and verifies the resumed
object. It checks invalid TLS identities, credential scope, ranges, ETags
and concurrent reads. Run it only against a newly created empty test bind.
The script creates synthetic files and does not remove them. Test fixture
cleanup requires an explicitly verified path.

The primary runs used source `3ffe7d92ecfbf857f7a1125dc4fff819ae952b2b`
and a non-root container user. Each run transferred a 16 MiB synthetic object.
Across three runs, warm range p50 was 11.5–11.8 ms and p95 was 13.1–13.8 ms.
Sequential throughput was 129–132 MiB/s and upload throughput was
25.9–26.3 MiB/s. These measurements include Docker host-bind behavior.
The report retains per-run p99 and sample counts. The small sequential
sample and uncontrolled OS cache limit generalization. A
[supplemental run](qualification/MEDIA-STORE-01-supplemental.json) verified
20 interrupted downloads and range resumes. Read-only audits verified each
published digest. The host disk counters were coarse and affected by caching.

The [rollback qualification](qualification/MEDIA-STORE-01-rollback.json)
published a synthetic object with the current image, read it with the previous
review image and read it again with the current image. Both full SHA-256 and
range checks passed. This tests object-format compatibility in isolation.
Backup restoration and production cutover remain separate gates.
An additional isolated TLS run verified the commissioning probe and
read/write credential overlap and revocation.

Use `python -m scripts.blackbox_store_audit --root /data/blackbox --store-id
<approved-id> --verify` inside the isolated or approved private container
for a read-only full digest scan. Omit `--verify` for a layout scan. An audit
is a point-in-time observation. Stop writers before a definitive audit.
Investigate orphan sessions and quarantine under a separately approved
procedure. Do not delete published objects to resolve a failed upload.

## Prefix and continuation

The preferred design retains one full canonical object per required
representation and selectively caches its startup bytes on the MacBook.
Use fast-start MP4 metadata and a keyframe-aligned byte range where the
decoder supports it. A compatible fragmented MP4 can use its initialization
segment and timestamped fragments. The BlackBox manifest must describe
byte offsets, codec configuration, decode times and the next continuation
boundary. Arbitrary MP4 byte cuts are not independent playable files.
Start continuation before the cached window is exhausted and maintain
audio/video timestamp continuity. Seek through the same authorized object.

Compare no persistent prefix, 1, 2, 3 and 5 second prefixes, adaptive
prefixes, direct desktop ranges, cached prefix with continuation and
predictive prefetch under equal budgets. Measure actual presented frames,
transition gaps, seek, rebuffer time, bytes transferred and wasted prefetch.
Set adaptive size from measured startup and continuation delay, throughput
and playback rate with bounded headroom. Fall back to a bounded compatible
window when remuxing or direct range reuse is impossible. Do not acquire
originals for speculative preparation. No prefix duration is qualified as
optimal by the synthetic transport tests.

The [synthetic prefix report](qualification/MEDIA-STORE-01-prefix.json) used
a 12-second H.264/AAC fixture with one-second keyframes. Fast-start MP4
prefixes at 1, 2, 3 and 5 seconds used approximately 109, 214, 323 and
540 kB. Compatible fragmented prefixes used approximately 104, 209, 318
and 536 kB. Decoded video frames and audio prefixes matched their respective
full representations. Fragment continuation reassembled the original bytes.
This establishes compatibility for the fixture, including direct fast-start
prefix reads and remuxed fragments. It does not establish browser presentation
or real-media compatibility.

With a 256 KiB continuation request and 250 ms headroom, modeled RTT and
throughput scenarios selected one, three or five seconds as the smallest
tested prefix. An adverse scenario exceeded five seconds. Direct on-demand
startup avoids persistent prefix storage and pays the initial range latency.
Predictive caching can avoid that latency on a hit and spends bytes on misses.
Measure hit rate, wasted bytes and transition gaps in PLAYBACK-01 before
choosing the adaptive policy.

## Migration dry run

BlackBox supplies evidence records to `python -m scripts.blackbox_migration_plan
inventory.json`. See the [contract](contracts/blackbox-object-v1.md) and
planner tests for required fields. The planner groups local copies, excludes
startup caches and reports potential bytes without opening or deleting media.
Its input is an attestation, and BlackBox must independently verify it.
Advance through LOCAL_VERIFIED, UPLOADING, DESKTOP_VERIFIED,
RANGE_QUALIFIED, REFERENCE_COMMITTED and LOCAL_EVICTION_ELIGIBLE.
Retain the local full copy until all gates pass. Preserve another valid
derivative, originals, retention and backup. Eligibility alone does not
authorize eviction.

## Production commissioning plan

The owner authorized the bounded desktop pilot. The current receipts above
record the completed steps. Apply this procedure to future changes within
their own authorization scope.

The [production runbook](MEDIA-STORE-01-runbook.md) contains the guarded
commands and the read-only TLS probe. Its activation steps require approval.

1. Obtain explicit approval for the private listener, network binding,
   certificate and credential provisioning. Obtain separate approval for
   any later personal-media transfer or durable eviction.
2. Verify the chosen B: volume GUID and public source separation. Provision
   the private directory and marker only after approval. Grant the dedicated
   service identity access and verify read/write and reserve on the intended
   volume. Establish a tested backup and restore procedure.
3. Build and verify the immutable source image and archive. Record the
   exact commit, image ID and archive SHA-256. The prepared image and its
   isolated smoke test are recorded in the
   [current artifact receipt](qualification/MEDIA-STORE-01-artifact-fbeeb95.json).
   Validate the host guard and
   container mount identity before each start. Use the separate
   `docker/blackbox-origin.compose.example.yaml` template with approved
   private bind IP, TLS files and mounted credential policy. Do not modify
   the existing public Compose deployment.
4. Verify the trusted hostname and chain from the MacBook, scoped access,
   rotation/revocation, public route isolation and synthetic upload/ranges.
   Check capacity, restart recovery and the backup restore in isolation.
5. Coordinate the BlackBox adapter and reference contract through issue 68.
   Enable only the authorized server-side integration. Measure actual
   presented-frame latency, continuity, seeking, outage and revocation on
   web, MCP, native and physical iPhone. Keep client credentials private.
6. Use the authorized bounded pilot and progressive publication limits.
   Run the dry planner, verify references and retention, and retain all
   durable local copies. Eviction and transfers beyond the authorized scope
   require separate approval.

## Rollback

Disable the BlackBox desktop integration and retain local references and
copies. Stop only the separately commissioned private listener. Restore the
previous approved image and configuration if required. Preserve the private
volume and audit evidence. The public media-sync service remains unchanged.
If storage identity fails, keep the listener unavailable and investigate the
host volume. Never create a replacement root on the OS disk.

Synthetic qualification creates dedicated test directories on B:. The
private artifact inventory lists the test paths for supervised cleanup.
Verify ownership and the synthetic marker before any cleanup.
