# MEDIA-FILES-01

## Findings

The live Companion inventory had 67,792 PhotoKit assets and zero filesystem
assets. Its source roots were empty. The existing filesystem discovery worker
only sees paths mounted in the MacBook container, and the desktop projects
volume is not mounted there. The public desktop Explorer can see that volume,
but its source registrations do not register assets with Companion.

The desktop projects root is on B: NTFS. The read-only inventory found 74
completed video originals in project `ingest/originals` directories. Generated
exports were excluded. Some existing index hashes did not match the bytes, so
the scanner requires a second unchanged observation before accepting changed
files. It never changes the index or originals. Existing matching artwork was
available for 68 recordings. The source inventory is not a second database.

## Qualification

The isolated TLS test uses a read-only mount of the actual desktop projects,
an isolated temporary Companion SQLite database, and a temporary credential
and certificate. It exercises the existing discovery worker, metadata and
geometry registration, search, authenticated range reads and one decoded
frame. The mixed preflight pairs an actual desktop recording with a synthetic
PhotoKit reference. No live PhotoKit acquisition, intelligence inference,
publication or physical client playback is performed. See
`docs/qualification/MEDIA-FILES-01.json` for counts and scope.

The integration patch for production base `de57199` is
`integrations/blackbox/desktop-files-de57199.patch`. A separate patch for the
newer active review base `45c7209` is also provided. Apply only the matching
patch in an isolated checkout, then reconcile with the MacBook workstream.
Neither patch changes a production database or authorizes a render.

## Activation and rollback

1. Verify the physical B: volume and project root against the commissioned
   identity. Confirm the existing canonical origin and its volume guard are
   healthy. Keep the currently running image and compose configuration.
2. Provision a separate read-only filesystem token through the approved
   private channel. Store only its SHA-256 in the desktop credential policy.
   Configure the MacBook with the token, source ID and pinned TLS CA. Do not
   reuse the canonical write credential or publish secrets in Handoff.
3. Use the immutable candidate image and the opt-in
   `docker/blackbox-files.compose.yaml` overlay with the existing private
   origin configuration. Set the stable source ID and verified host root.
   The overlay binds the projects root read-only. Preserve the original private
   interface, canonical mount, resource limits and public Explorer.
4. Coordinate the guarded service update with the MacBook owner. Verify TLS,
   source identity, inventory readiness, authenticated HEAD and range reads.
   Enable the matching Companion adapter. Observe discovery through its leased
   worker and compare actual registered, searchable and playback-ready counts.
5. Qualify actual mixed-source selection and composition through the signed-in
   gateway. Check playback on the intended clients. Record results in issue #68
   and the authoritative Handoff checkpoint. Verify no new PhotoKit retrieval.

If qualification fails, disable the Companion filesystem adapter and restore
the previous private-origin image and compose configuration using the existing
volume guard. Retain all files, catalog records and canonical objects. Source
unavailability is retried without deleting catalog records. Credential rotation
is an atomic replacement of the dedicated hash policy and coordinated client
update. Never expose the private origin through the public Explorer.
