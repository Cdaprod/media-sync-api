import json
import hashlib
import multiprocessing
import socket
import ssl
import sys
import time
import urllib.error
import urllib.request

import pytest

from scripts import intelligence_transfer as transfer
from scripts import intelligence_transfer_client as client
from scripts import intelligence_send_frozen as sender
from scripts.intelligence_snapshot import digest
from scripts.qualify_intelligence_snapshot import make_fixture


def test_materialize_verified_blobs_without_overwrite(tmp_path, monkeypatch):
    export = tmp_path / "export"
    make_fixture(export)
    manifest = json.loads((export / "manifest.json").read_text())
    staging = tmp_path / "intake"
    staging.mkdir()
    for path in [export / e["path"] for e in manifest["files"]] + [export / "manifest.json"]:
        (staging / digest(path)).write_bytes(path.read_bytes())
    config = {"max_bytes": 1024**2, "reserve_bytes": 0}
    monkeypatch.setattr(transfer, "guard", lambda _: staging)
    destination = tmp_path / "restored-export"
    result = transfer.materialize(config, digest(export / "manifest.json"), destination)
    assert result["verified"] and result["files"] == 4
    with pytest.raises(FileExistsError):
        transfer.materialize(config, digest(export / "manifest.json"), destination)
    (staging / manifest["files"][0]["sha256"]).write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="Blob mismatch"):
        transfer.materialize(config, digest(export / "manifest.json"), tmp_path / "bad")
    assert not (tmp_path / "bad").exists()


@pytest.mark.parametrize("name", ["../escape", "/absolute", "x\\y", "C:stream", "CON", "a/../b", "x.", "manifest.json"])
def test_reject_unsafe_inventory_paths(tmp_path, name):
    make_fixture(tmp_path / "export")
    manifest = json.loads((tmp_path / "export" / "manifest.json").read_text())
    manifest["files"][0]["path"] = name
    with pytest.raises(ValueError):
        transfer.validate_manifest(manifest)


def test_reject_uncoordinated_or_duplicate_inventory(tmp_path):
    make_fixture(tmp_path / "export")
    manifest = json.loads((tmp_path / "export" / "manifest.json").read_text())
    manifest["files"].append({**manifest["files"][0], "path": manifest["files"][0]["path"].upper()})
    with pytest.raises(ValueError):
        transfer.validate_manifest(manifest)
    manifest["consistency_method"] = "independent"
    with pytest.raises(ValueError, match="Coordinated"):
        transfer.validate_manifest(manifest)


def test_discovery_requires_unique_declared_export(tmp_path, monkeypatch):
    monkeypatch.setattr(client.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(client.tempfile, "gettempdir", lambda: str(tmp_path / "temp"))
    root = tmp_path / ".local/share/BlackBox-export"
    root.parent.mkdir(parents=True)
    make_fixture(root)
    manifest_path = root / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["files"][0]["bytes"] = 2 * 1024**2
    manifest_path.write_text(json.dumps(manifest))
    assert client.discover_frozen() == root
    other = root.parent / "BlackBox-other"
    other.mkdir()
    (other / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="unique"):
        client.discover_frozen()


@pytest.mark.parametrize("send", [client.send, sender.send])
def test_private_tls_intake_round_trip(tmp_path, send):
    pytest.importorskip("cryptography")
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    from datetime import datetime, timedelta, timezone
    import ipaddress

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "synthetic-localhost")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), False)
            .sign(key, hashes.SHA256()))
    cert_path, key_path = tmp_path / "ca.pem", tmp_path / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))
    staging = tmp_path / "staging"
    staging.mkdir()
    state = tmp_path / "client"
    state.mkdir()
    (state / "ca.pem").write_bytes(cert_path.read_bytes())
    (state / "backup-token").write_text("synthetic-token")
    export = tmp_path / "export"
    make_fixture(export)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    config = {"bind": "127.0.0.1", "port": port, "staging": str(staging),
              "seal_path": str(tmp_path / "seal"), "token_sha256": hashlib.sha256(b"synthetic-token").hexdigest(),
              "max_bytes": 1024**2, "reserve_bytes": 0, "expires_unix": time.time() + 60,
              "cert": str(cert_path), "key": str(key_path), "guard_argv": [sys.executable, "-c", "pass"]}
    process = multiprocessing.get_context("spawn").Process(target=transfer.serve, args=(config, True))
    process.start()
    try:
        for _ in range(100):
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=.1):
                    break
            except OSError:
                time.sleep(.1)
        else:
            pytest.fail("Synthetic TLS intake did not start")
        origin = f"https://127.0.0.1:{port}"
        req = urllib.request.Request(origin + "/v1/blobs/" + "0" * 64, data=b"bad", method="PUT")
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(req, context=ssl.create_default_context(cafile=str(cert_path)))
        assert error.value.code == 401
        result = send(export, origin, state)
        assert result["sealed"] and result["files"] == 4
        process.join(10)
        assert not process.is_alive() and process.exitcode == 0
        sha = (tmp_path / "seal").read_text()
        # In production the staging and materialized export share the protected backup root.
        config["guard_argv"] = [sys.executable, "-c", "pass"]
        assert transfer.materialize(config, sha, tmp_path / "materialized")["verified"]
    finally:
        if process.is_alive():
            process.terminate()
        process.join()
