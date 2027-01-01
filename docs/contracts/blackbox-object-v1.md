# BlackBox private object contract v1

The BlackBox catalog owns authorization, source revisions and representation
manifests. This origin stores immutable bytes only. It has no PhotoKit access,
source registry, user catalog or retrieval ledger. The standalone private ASGI
entry point exposes no public media routes. The public application does not
mount the private router.

## Identity

An object is identified by the lowercase hexadecimal SHA-256 of the exact
bytes and their length. Identical bytes share one object. Independent encodes
of the same source may have different hashes. A BlackBox representation
reference binds the source revision, profile, encoder version, object digest,
length and storage location. The location contains the configured store ID.
The origin does not infer source identity from a digest or create references.
Originals, canonical full-duration derivatives, startup prefixes, transient
windows, thumbnails and posters remain distinct representations.

## Transport and authentication

Use a dedicated TLS listener with a certificate valid for the configured
service hostname. Clients validate the certificate chain and hostname, reject
redirects and verify the expected store ID on every response. Do not trust
arbitrary forwarded headers. Keep credentials on trusted BlackBox server
processes and never pass them to browsers, MCP clients or device clients.
BlackBox rechecks end-user authorization before serving bytes.

All paths below are relative to `/api/blackbox/v1`. Send
`Authorization: Bearer <scoped-token>`. Read and write credentials are
distinct. A write token cannot read objects and a read token cannot upload.

| Method and path | Scope | Result |
| --- | --- | --- |
| GET /capacity | read | Store ID, logical use, estimated allocated bytes, ceiling, reserve, free, reserved and available bytes, maximum object size and pressure |
| GET /metrics | read | Process-local HTTP duration histograms, counts and body bytes with bounded route labels |
| GET /uploads/{sha256} | write | Store ID, current offset and completion state |
| PUT /uploads/{sha256} | write | Store ID, acknowledged offset and completion state |
| HEAD /objects/{sha256} | read | Size, strong ETag, store ID and range support |
| GET /objects/{sha256} | read | Complete bytes or a single requested byte range |

The default maximum object size is 256 MiB and chunks are at most 4 MiB.
Set `Upload-Offset`, `Upload-Length` and `Content-Length` on every PUT.
The server serializes writers across processes, reserves the remaining bytes
of admitted sessions and publishes only after hashing the complete file.
Retries query status and resume at the acknowledged offset. Repeating a
completed upload with the same digest and length is idempotent. Conflicting
lengths fail. An interrupted final write is verified and published on the next
status query. A failed digest is quarantined for inspection and counted against
capacity. No API deletes published objects.

Range requests use `Range: bytes=start-end` and may include a strong
`If-Range` ETag. A matching range returns 206, exact Content-Length,
Content-Range, ETag and `X-BlackBox-Store-ID`. Unsatisfiable or multiple
ranges return 416 and `Content-Range: bytes */size`. An If-Range mismatch
returns 200 with the full representation. HEAD ignores Range. The ETag is the
quoted digest. Clients must reject an unexpected 200 before consuming a range
response. Limit retries and use bounded timeouts. A broken body resumes from
the last verified byte offset.

## Errors and operations

400 indicates invalid bounds or headers. 401 indicates an invalid scoped
credential. 403 requires TLS. 404 means the object is missing or the store is
disabled. 408 indicates an interrupted or timed-out upload. 409 indicates a
conflicting offset, length or active writer. 416 indicates an invalid range.
422 indicates a digest mismatch. 429 indicates reader pressure. 503 indicates
an unavailable or invalid volume or object. 507 indicates capacity pressure.
Retry transient failures with bounded backoff and recheck status. Do not retry
authorization, identity or integrity failures without intervention.

The service requires a Linux bind mount point and matching marker. The host
must additionally verify the Windows volume GUID before startup. A marker
alone cannot prove the physical disk identity. Monitor pressure and aggregate
latency, bytes, errors and retries without recording tokens or object IDs.
The private listener disables access logs. Any approved proxy must redact paths
and authorization headers as well.

The metrics endpoint uses OpenTelemetry HTTP attribute and instrument names.
It exposes process-local aggregates, resets on restart and has no external
exporter. Route labels use templates and never contain object identifiers.
Durations include streaming time. Interrupted responses are identified
separately. BlackBox records presented-frame and playback QoE independently.

Rotate by atomically replacing the policy file in its mounted directory.
The JSON has separate `read` and `write` arrays of SHA-256 token hashes.
Each scope accepts up to four hashes during a bounded overlap. Remove the
retired hash to revoke it on subsequent requests. A missing or invalid policy
fails closed. Use high-entropy tokens and an approved secret distribution path.
Environment hash variables remain supported for isolated compatibility tests.

## Migration and recovery

The BlackBox lifecycle is LOCAL_VERIFIED, UPLOADING, DESKTOP_VERIFIED,
RANGE_QUALIFIED, REFERENCE_COMMITTED, then LOCAL_EVICTION_ELIGIBLE.
Publication and range qualification do not commit a BlackBox reference.
Eligibility also requires a tested recovery path, satisfied retention and
backup policies and another valid derivative. Retain intentionally cached
startup bytes. The planner is read-only and never deletes media. Preserve the
last valid derivative and originals.

After interruption, query upload status. After suspected corruption, stop
admission and run the read-only audit against the verified mount. Investigate
orphan sessions and quarantine without altering published objects. Restore
from a verified backup only under an approved recovery procedure. Record the
new location reference after verification and keep the local copy until all
gates pass.

Contract coordination is tracked in [MEDIA-STORE-01](https://github.com/Cdaprod/media-sync-api/issues/179)
and [PLAYBACK-01](https://github.com/Cdaprod/BlackBox-Companion/issues/68).
The current BlackBox adapter supports the default 256 MiB limit. Larger objects
require coordinated client support before raising the server limit.
