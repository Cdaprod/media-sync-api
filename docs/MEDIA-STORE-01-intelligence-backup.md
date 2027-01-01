# Intelligence snapshot preservation

The separate backup namespace is for copies of exports. It never becomes an
authoritative database or a second indexing system. The MacBook owner must
produce a coordinated frozen export of the database, vector indexes, evidence
stores and manifests under a single generation. A database-only backup or
independent snapshots do not establish cross-store consistency.

The export contains a private `manifest.json` with schema 1, a generation,
`consistency_method` set to `coordinated-frozen-export`, and a `files` array.
Each entry contains a relative POSIX path, role, byte length and SHA-256.
Required roles are `sqlite`, `vector`, `evidence` and `manifest`. SQLite files
must be standalone frozen exports without WAL or journal sidecars. The source
owner must attest to the actual freeze and generation alignment.

After verifying the physical backup volume and private marker with
`verify_blackbox_backup_volume.ps1`, securely transfer the frozen export to a
protected staging directory. Copy into a new backup directory and restore
into a different, new isolated directory with `intelligence_snapshot.py`.
The tool verifies the inventory, file hashes and SQLite integrity, fsyncs
copies, and writes a completion receipt last. Existing destinations are never
overwritten. An interrupted directory without a receipt is not a valid backup.

```sh
python -m scripts.intelligence_snapshot copy "$FROZEN_EXPORT" "$NEW_BACKUP" --reserve-bytes 107374182400
python -m scripts.intelligence_snapshot restore "$NEW_BACKUP" "$NEW_RESTORE" --reserve-bytes 107374182400
python -m scripts.intelligence_snapshot verify "$NEW_RESTORE"
```

Validate the restored vector indexes with their native engine and compare
generation-aware evidence queries in an isolated environment. Hashes and
SQLite integrity do not prove vector engine recovery or source consistency.
The synthetic qualification uses an opaque vector fixture and a real SQLite
query. It does not qualify a production intelligence backup.

## Private intake

The temporary intake is separate from the media origin and public routes.
`scripts/start_backup_intake.ps1` verifies the commissioned backup volume,
creates a new protected staging directory, and starts a private TLS write-only
listener and pinned enrollment listener for at most two hours. The limit is
50 GiB with a 100 GiB free-space reserve. The volume guard runs on each request.
The server shuts down after sealing or expiry. Stop the enrollment listener
after credential installation using its recorded process identity. Credentials
remain in protected local storage. Never put them in issues or checkpoints.

The Mac owner uses the standalone `scripts/intelligence_transfer_client.py`
from the reviewed revision in a private directory. Request enrollment on the
private enrollment listener using the fingerprint of the previously trusted
desktop CA. Independently verify the returned public-key fingerprint through
the linked checkpoint before running `scripts/approve_backup_enrollment.ps1`.
The client then receives the encrypted credential and stores it with owner-only
permissions. Use `send` against the private intake origin only after the owner
attests that the export was frozen as one generation. A repeated send checks
existing verified blobs and retries missing files. It seals the complete
manifest, and emits only aggregate counts.

On the desktop, read the seal from protected local state, then use
`python -m scripts.intelligence_transfer materialize` with the protected intake
configuration, sealed manifest digest and a new destination under the backup
namespace. Do not put the digest or paths in shared records. Run the copy and
restore commands above into separate new directories, then validate native
vector restoration and generation-aware queries with the Mac owner. Preserve
staging and all existing backups until a separate retention decision. The
intake does not establish cross-store consistency by itself.

The intake uses a distinct credential with no media access. To revoke it,
stop the identified intake and enrollment processes. A fresh intake requires
new protected configuration and a new enrollment. Do not reuse or overwrite
an existing intake directory.
