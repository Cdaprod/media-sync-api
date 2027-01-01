"""Read-only reconciliation of a mounted private store. Emits aggregate counts only."""
import argparse
import hashlib
import json
from pathlib import Path

from app.api.blackbox_objects import _is_mountpoint, _usage


def audit(root: Path, identity: str, verify: bool):
    if not _is_mountpoint(root) or root.resolve(strict=True) != root:
        raise ValueError("Verified mount point required")
    marker = root / ".blackbox-storage-id"
    if marker.is_symlink() or not marker.is_file() or marker.read_text().strip() != identity:
        raise ValueError("Store identity mismatch")
    used = _usage(root)
    counts = {"objects": 0, "verified": 0, "corrupt": 0, "partial": 0,
              "orphan_sessions": 0, "quarantined": 0, "inconsistent_sessions": 0}
    objects = root / "objects"
    partials = root / ".partial"
    sessions = root / ".sessions"
    quarantine = root / ".quarantine"
    if objects.exists():
        for path in objects.iterdir():
            counts["objects"] += 1
            if verify:
                digest = hashlib.sha256()
                with path.open("rb") as source:
                    while block := source.read(1024**2):
                        digest.update(block)
                counts["verified" if digest.hexdigest() == path.stem else "corrupt"] += 1
    if partials.exists():
        counts["partial"] = sum(1 for _ in partials.iterdir())
    if sessions.exists():
        for path in sessions.iterdir():
            try:
                length = json.loads(path.read_text())["length"]
                partial = partials / (path.stem + ".part")
                final = objects / (path.stem + ".mp4")
                if type(length) is not int or length <= 0 or (partial.exists() and partial.stat().st_size > length):
                    counts["inconsistent_sessions"] += 1
                elif final.exists() or not partial.exists():
                    counts["orphan_sessions"] += 1
            except (OSError, ValueError, KeyError, TypeError):
                counts["inconsistent_sessions"] += 1
    if quarantine.exists():
        counts["quarantined"] = sum(1 for _ in quarantine.glob("*.part"))
    return {"logical_bytes": used, "full_digest_scan": verify, **counts}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--store-id", required=True)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    print(json.dumps(audit(args.root, args.store_id, args.verify), indent=2))
