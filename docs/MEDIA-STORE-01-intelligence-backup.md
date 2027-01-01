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
