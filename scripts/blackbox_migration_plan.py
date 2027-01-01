"""Dry-run planner for BlackBox-provided evidence. Never opens or removes media."""
import argparse
import json
import re
from collections import defaultdict

SHA = re.compile(r"[0-9a-f]{64}")


def plan(records):
    groups = defaultdict(list)
    stages = defaultdict(int)
    retained_prefix_bytes = 0
    seen_prefixes = set()
    for record in records:
        if record.get("kind") != "canonical_full":
            continue
        local_id = record.get("local_copy_id")
        size = record.get("local_full_bytes")
        if not isinstance(local_id, str) or not local_id or type(size) is not int or size <= 0:
            raise ValueError("A stable local copy ID and positive size are required")
        prefix_id, prefix_size = record.get("prefix_id"), record.get("prefix_bytes", 0)
        if prefix_id and prefix_id not in seen_prefixes:
            if type(prefix_size) is not int or prefix_size < 0:
                raise ValueError("Invalid prefix size")
            seen_prefixes.add(prefix_id)
            retained_prefix_bytes += prefix_size
        desktop = record.get("desktop") or {}
        identity = all(isinstance(record.get(k), str) and record[k]
                       for k in ("source_revision", "profile", "encoder_version"))
        digest = record.get("sha256", "")
        valid = identity and isinstance(digest, str) and SHA.fullmatch(digest) is not None
        published = (valid and record.get("local_verified") is True and desktop.get("sha256") == digest
                     and desktop.get("size") == size and bool(desktop.get("store_id"))
                     and desktop.get("mount_verified") is True and desktop.get("publication_verified") is True)
        ranged = published and desktop.get("range_qualified") is True
        committed = ranged and record.get("reference_committed") is True
        eligible = (committed and desktop.get("recovery_tested") is True
                    and record.get("retention_satisfied") is True and record.get("backup_satisfied") is True
                    and type(record.get("other_valid_derivatives")) is int
                    and record["other_valid_derivatives"] >= 1)
        stage = ("LOCAL_EVICTION_ELIGIBLE" if eligible else "REFERENCE_COMMITTED" if committed
                 else "RANGE_QUALIFIED" if ranged else "DESKTOP_VERIFIED" if published
                 else "UPLOADING" if record.get("upload_started") is True else "LOCAL_VERIFIED"
                 if valid and record.get("local_verified") is True else "UNVERIFIED")
        stages[stage] += 1
        groups[local_id].append((size, eligible))
    savings = 0
    for entries in groups.values():
        sizes = {size for size, _ in entries}
        if len(sizes) != 1:
            raise ValueError("Conflicting sizes for the same local copy")
        if all(eligible for _, eligible in entries):
            savings += sizes.pop()
    return {"dry_run": True, "records_by_stage": dict(stages), "unique_local_copies": len(groups),
            "potential_full_copy_bytes": savings, "retained_prefix_bytes": retained_prefix_bytes,
            "evidence_trust": "Caller-supplied attestations require BlackBox verification before any eviction"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("inventory", help="JSON array of BlackBox-provided evidence records")
    args = parser.parse_args()
    with open(args.inventory, encoding="utf-8") as source:
        print(json.dumps(plan(json.load(source)), indent=2))
