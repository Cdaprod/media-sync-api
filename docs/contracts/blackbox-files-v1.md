# BlackBox desktop filesystem source v1

The private desktop origin exposes existing recording files in place. BlackBox
owns the catalog, authorization, intelligence and composition records. This API
does not copy originals, generate derivatives or access PhotoKit. Canonical
derivatives remain in the separate [object namespace](blackbox-object-v1.md).

## Identity and inventory

Configure a stable, installation-specific `BLACKBOX_FILES_SOURCE_ID` and bind
the verified projects root read-only at `/data/desktop-files`. The source must
be a mount point. Verify the host volume identity before activation. The ID
must not be reused for a different volume or root. Asset IDs are SHA-256 of the
source ID, a NUL separator and the root-relative path, encoded as UTF-8.
Renaming a file creates a new identity. Revisions are SHA-256 of file bytes.

The scanner considers video files under each project's `ingest/originals`.
Generated exports, proxies, caches, hidden files and symlinks are excluded.
It checks existing index checksums and waits for an unchanged observation of
new or changed unconfirmed files for at least 30 seconds. Video streams and
duration must pass ffprobe. Inventory is an in-memory projection of the files,
not another authoritative catalog. Artwork is an existing revision-matched
thumbnail when available. No file is modified. The periodic scan discovers
subsequent completed files. A disconnected source does not delete catalog
records. A rename or removal requires a separate catalog reconciliation policy.

## Transport

All endpoints are under `/api/blackbox-files/v1` on the private TLS listener.
The public application does not register these routes. Use a dedicated bearer
credential whose SHA-256 is read from `BLACKBOX_FILES_CREDENTIAL_FILE` on each
request. Replace that hash atomically to revoke the previous token. Do not use
object write credentials. Pin the service CA fingerprint and verify the TLS
hostname. Keep credentials in the gateway and out of client URLs and logs.

| Method and path | Result |
| --- | --- |
| `GET /assets?offset=0&limit=50&query=` | Source ID, sorted assets, total and next offset. Limit 1–100. |
| `GET /assets/{id}?revision={sha256}` | Current revision metadata, including duration, geometry and artwork availability. |
| `HEAD /assets/{id}/content?revision={sha256}` | Length, strong ETag, media type and range support. |
| `GET /assets/{id}/content?revision={sha256}` | Original bytes, with single HTTP byte-range and If-Range support. |
| `GET /assets/{id}/artwork?revision={sha256}` | Existing JPEG artwork, when available. |

Responses identify the source with `X-BlackBox-Files-Source-ID` on byte and
artwork responses. Range responses use 206, exact `Content-Range` and
`Content-Length`. Invalid ranges return 416 with `bytes */length`. A mismatched
If-Range returns the full representation. Stale revisions return 409. Missing
credentials return 401, cleartext is rejected with 403, saturation returns 429,
and an unavailable mount or preparing inventory returns 503. Requests are
bounded to 16 concurrent streams. Clients should retry transient failures with
backoff and resume using the same revision. They must validate the source ID,
ETag, length and range before using bytes.

## Companion integration

The review patches in `integrations/blackbox` add a scoped source adapter to
the existing BlackBox filesystem discovery worker. The gateway registers
metadata in its existing catalog and retrieval tables. Playback and bounded
analysis use authenticated ranges via a local gateway. Existing PhotoKit
acquisition and its budgets remain unchanged. The original is distinct from a
canonical playback derivative. Mixed-source preflight accepts verified
filesystem video metadata alongside current authorized PhotoKit references.
The saved mixed draft uses the existing virtual-clip and composition APIs.
Rendering and continuous native playback require additional source-aware grants
and execution qualification. The adapter grants no rendering or publishing
authority. Desktop unavailability retains
catalog records and does not disable PhotoKit browsing.

The adapter is opt-in using `BLACKBOX_FILES_ORIGIN`,
`BLACKBOX_FILES_SOURCE_ID`, `BLACKBOX_FILES_READ_TOKEN`,
`BLACKBOX_FILES_CA_FILE` and `BLACKBOX_FILES_CA_SHA256`. Use the same source ID
and a securely exchanged read-only token. Coordinate activation and live
qualification with the BlackBox owner through issue #68 and Handoff.
