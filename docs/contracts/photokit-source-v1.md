# MEDIA-SOURCE-01 PhotoKit source contract

The optional adapter reads the BlackBox gateway on CDA-MACBOOK. BlackBox owns
the source catalog, revision and authorization. CDA-DESKTOP owns canonical
object bytes. Explorer never receives a desktop credential or a direct object
URL. The adapter does not acquire originals, schedule exports, change budgets,
copy media, or maintain another catalog.

## Proposed gateway interface

The publication listing and lookup below require MacBook implementation and
qualification. They are not claimed to exist in the current Mac deployment.
Coordinate changes through [BlackBox issue 68](https://github.com/Cdaprod/BlackBox-Companion/issues/68)
and the linked Handoff checkpoint.

All requests use a dedicated, read-only BlackBox service identity over
validated TLS. BlackBox must enforce its granted catalog scope on listing,
lookup, artwork and every video request. The service identity must not grant
acquisition, mutation or access to unrelated assets.

| Method | Route | Behavior |
| --- | --- | --- |
| GET | /api/media/durable/publications | Current authorized Apple Photos canonical publications, newest publication first |
| GET | /api/media/durable/publications/{asset_id}?revision=... | Exact current authorized publication or 404 |
| HEAD, GET | /api/media/durable/{asset_id}/video?revision=... | Authorized canonical bytes, with range and validator semantics |
| GET | /api/media/durable/{asset_id}/artwork?revision=... | Optional cached-only JPEG, advertised only when available |

The list accepts `limit` from 1 to 100, `cursor` as an opaque continuation
and `query` for source-specific title filtering. Return
`{"items": [...], "next_cursor": null}` at the end. Cursors must remain
bounded and scoped to the query and authorized identity. New publications
appear on subsequent first-page reads without restarting either service.
Each item has this shape, with values supplied by BlackBox.

```json
{
  "asset_id": "0123456789abcdef0123456789abcdef",
  "revision": "revision-1",
  "source": "apple_photos",
  "title": "Example",
  "duration_seconds": 12.5,
  "representation": {
    "kind": "canonical",
    "profile": "standard",
    "encoder": "native-640x480-v1",
    "digest": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
    "size": 12345,
    "store_id": "example_store_identity"
  },
  "artwork_available": false
}
```

Only verified desktop references for the current source revision qualify.
Browsing must not trigger PhotoKit access, export, publication, cleanup,
reaping or retrieval accounting changes. The video endpoint must reauthorize
the exact revision, return the quoted SHA-256 as a strong ETag, and support
HEAD, GET, 206 with exact Content-Range and Content-Length, 416 with
`bytes */size`, and full 200 on If-Range mismatch. Artwork must be served
from already available bytes and must never trigger PhotoKit. A disconnected
source returns 503 without affecting filesystem sources. Original media,
prefixes and transient windows are never presented as canonical derivatives.

## Explorer configuration

The adapter is disabled by default. Configure these variables only after the
Mac contract and scoped grants are qualified.

| Variable | Value |
| --- | --- |
| MEDIA_SYNC_PHOTOKIT_ORIGIN | HTTPS BlackBox gateway origin |
| MEDIA_SYNC_PHOTOKIT_STORE_ID | Expected commissioned store identity |
| MEDIA_SYNC_PHOTOKIT_TOKEN_FILE | Protected file containing the scoped BlackBox read token |
| MEDIA_SYNC_PHOTOKIT_ACCESS_HASH_FILE | Protected file containing the SHA-256 of a separate Explorer read token |
| MEDIA_SYNC_PHOTOKIT_CA_FILE | Optional PEM CA bundle for the gateway |

The gateway token stays on the server. An authorized Explorer operator uses
the separate read token over HTTPS or as a bearer credential for API calls.
Browser sessions use Secure, HttpOnly, SameSite=Strict cookies and expire after
one hour or process restart. Rotating the access hash invalidates existing
sessions. Use HTTPS at the trusted ingress and configure proxy forwarding
correctly. The configured BlackBox service grant defines the maximum catalog
scope available to every holder of the Explorer read token.

The existing `/api/projects`, `/api/sources`, `/api/library` and Explorer
views include the read-only Apple Photos source only for authorized requests.
The paginated `/api/source-media/apple_photos` endpoint accepts `cursor`,
`limit` and `query`. Video and optional artwork are proxied through
`/api/source-media/apple_photos/{asset_id}/video` and `/artwork` with the
exact `revision` query. No filesystem registration or media copying is needed.
Local filesystem operations remain unchanged.

## Qualification

Synthetic adapter tests cover 18 publications, new publication discovery,
pagination, filtering, authenticated ranges, revision and store checks,
session rotation and independent source failure. Real-media Explorer playback
requires the Mac gateway contract, scoped credentials and an authorized
commissioning run. Existing desktop pilot results do not establish that
Explorer has played those assets. No production activation is included.

The [synthetic receipt](../qualification/MEDIA-SOURCE-01-synthetic.json) also
records actual Chrome presentation of a synthetic PhotoKit-source video and a
local file. Run `node scripts/qualify_photokit_browser.mjs` with `CHROME` and
`PYTHON` set to the executable paths. The optional test requires Node 22 or
later, Python with cryptography and the application dependencies, and ffmpeg
with libx264. It creates an isolated temporary HTTPS server and Chrome profile.
