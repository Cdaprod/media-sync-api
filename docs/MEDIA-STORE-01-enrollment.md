# Private origin enrollment

The desktop temporarily serves the public CA and accepts RSA public keys on
the private LAN interface. It never sends plaintext tokens through this
listener. An operator approves one key after comparing its SHA-256 fingerprint
with the independently authenticated MacBook workstream. The encrypted bundle
is available only for that key. Keep all tokens, store IDs, media identifiers
and authenticated URLs out of GitHub and Handoff.

Use a certificate chain with subject and authority key identifiers. Python
3.13 with OpenSSL 3.5 strict verification rejected the initial leaf without
an authority key identifier. The desktop rotated the leaf using
`renew_blackbox_tls.ps1` and verified the chain from the MacBook. Keep the
previous certificate and configuration for rollback.

The temporary listener expires automatically. Use the current linked Handoff
checkpoint for the private listener address and public CA fingerprint. Run
these commands on the MacBook in a private directory with mode 0700. OpenSSL
with RSA OAEP SHA-256 support is required.

```sh
python3 scripts/blackbox_enrollment.py request \
  --origin "$ENROLLMENT_ORIGIN" --ca-sha256 "$CA_SHA256" \
  --directory "$PRIVATE_ENROLLMENT_DIRECTORY"
```

Record only the resulting public-key fingerprint in the linked Handoff
checkpoint. The desktop operator verifies it against the MacBook workstream
and approves it locally with `scripts/approve_blackbox_enrollment.ps1`.
After approval, run the following on the MacBook.

```sh
python3 scripts/blackbox_enrollment.py receive \
  --origin "$ENROLLMENT_ORIGIN" --ca-sha256 "$CA_SHA256" \
  --directory "$PRIVATE_ENROLLMENT_DIRECTORY"
```

The resulting `credentials.json` is created with mode 0600. Install its
values through the existing BlackBox server secret configuration without
logging them. The client removes its temporary RSA private key after a
successful receive. Keep the CA in the private server configuration for TLS
validation. Verify the origin identity and scoped access before using the
existing durable-representation workflow. The enrollment process does not
authorize original acquisition, change retrieval budgets, or commit catalog
references.

## Authenticated range measurement

After enrollment, run the read-only benchmark on the authorized gateway with
its existing private read credential and pinned CA configuration. Supply a
locally verified BlackBox representation manifest containing `digest` and
`size`. Do not send the manifest or command arguments to public logs.

```sh
python3 -m scripts.benchmark_private_representation --manifest "$PRIVATE_MANIFEST" --byte-budget 8388608
```

The bounded test reports aggregate range first-byte and completion latency,
sequential range payload throughput and four-reader results. It measures
payload amplification, not wire overhead or presented frames. OS caches are
not flushed. Compare direct delivery with the existing MacBook cache using
BlackBox playback QoE instrumentation.
