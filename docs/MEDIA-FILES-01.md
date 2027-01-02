# MEDIA-FILES-01

## Findings and ownership

The live Companion had 67,792 PhotoKit assets and zero filesystem assets. Its
filesystem discovery worker only sees paths mounted in the MacBook container.
The desktop Explorer could see the projects volume, but its registrations did
not register assets with Companion. The existing desktop files remain in place.

The read-only inventory found 74 completed videos under project
`ingest/originals` directories on the verified B: NTFS volume. Generated
exports are excluded. Existing matching artwork was available for 68 recordings.
Some index hashes differed from the current bytes. The scanner requires a
second unchanged observation for unconfirmed files. It does not change indexes
or originals. BlackBox owns the catalog, intelligence and authorization.

## Deployment

The original canonical object service stays on its commissioned private port.
The filesystem listener is a separate private TLS endpoint with only the
filesystem routes. Its B: project bind is read-only, its root filesystem is
read-only, all Linux capabilities are dropped, and it has no canonical volume
or public application routes. Some existing NTFS files map to UID 0 and mode
0600 inside Docker. The listener uses UID 0 with these restrictions so those
files can be read without altering permissions.

1. Verify the physical B: volume with the existing volume guard and confirm the
   canonical service is healthy. Provision a separate read-only filesystem token
   through the approved private channel. Store only its SHA-256 on the desktop.
2. Build and retain the immutable source image. Use
   `scripts/commission-files-v2.ps1 -Activate` with the repository and Python
   paths. The script checks volume and image identity, verifies TLS and both
   services, and installs a guarded startup hook only after range qualification.
   `-Resume` qualifies an already staged, running release without restarting it.
3. Coordinate the matching Companion patch with its owner through the existing
   Handoff runtime. Configure the origin, stable source ID, read token and pinned
   CA using the protected deployment environment. Keep the token out of logs and
   client URLs. The existing discovery worker registers the source in the current
   catalog and retrieval tables.
4. Verify authenticated playback, search and metadata counts. Mixed-source
   preflight does not authorize rendering. Actual rendering requires the existing
   exact source and execution grants. No PhotoKit acquisition is required.

The matching Companion patches are in `integrations/blackbox` for `de57199`,
`45c7209` and `79838d2`. Apply only the matching patch in an isolated checkout
and reconcile it with the MacBook workstream. See the
[source contract](contracts/blackbox-files-v1.md) and
`docs/qualification/MEDIA-FILES-01.json` for evidence and limitations.

## Production qualification

The commissioned desktop listener serves the verified B: files over private TLS.
The live Companion runs the `de57199` integration with the clip and artwork
compatibility fixes. All 74 recordings registered, appeared in search, had
current intelligence metadata, passed authenticated range checks and decoded a
first frame. The configured local model was reachable and installed. No semantic
inference was run. All 68 existing revision-matched artworks resolved through
the authenticated thumbnail lane.

A two-segment PhotoKit/filesystem draft was saved through the authenticated API.
Its metadata preflight passed and its playback manifest remained `manifest_only`.
Continuous mixed playback, an actual render and physical-client presentation
remain unverified. No PhotoKit acquisition was requested. The decoder timings
in the receipt measure ffmpeg process startup and first decoded frame with two
concurrent readers. They do not measure client presentation latency.

The live image is identified in the receipt. The `de57199` image was built from
the matching integration patch, then the `Dockerfile.mixed-clip` and
`Dockerfile.artwork` fixes were applied in order. Each guarded upgrade checked
the prior image, active work, compose differences and bridge health. The
protected release overlay and rollback state remain on CDA-MACBOOK. Preserve
that overlay when recreating the bridge. Docker restarts use `unless-stopped`.

The verification scripts in `integrations/blackbox` print aggregate results.
`qualify-mixed-draft.py --save-draft` creates metadata drafts through the API.
`verify-live-decoders.py` reads bounded frames through a credential-free loopback
relay. `verify-live-artwork.py` waits for the asynchronous thumbnail lane.
Use `verify-live-state.py` to check metadata and local model availability.

## Rollback

Disable the Companion filesystem adapter and restore the prior bridge image and
configuration using its retained release state. Run the desktop script with
`-Rollback` to stop only the filesystem listener. The original canonical service,
public Explorer, catalog records, canonical objects and personal files remain
intact. The startup hook ignores an inactive release. A disconnected source is
retried without deleting catalog records. Rotate the dedicated token by replacing
its hash policy and coordinating the client update.
