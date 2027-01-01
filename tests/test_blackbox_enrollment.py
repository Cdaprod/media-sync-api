import base64
import hashlib
from types import SimpleNamespace

import pytest

from scripts.blackbox_enrollment import client, fingerprint, serve


def test_fingerprint_uses_der_and_rejects_extra_pem():
    der = b"synthetic public key"
    pem = b"-----BEGIN PUBLIC KEY-----\n" + base64.b64encode(der) + b"\n-----END PUBLIC KEY-----\n"
    assert fingerprint(pem, "PUBLIC KEY") == hashlib.sha256(der).hexdigest()
    with pytest.raises(ValueError):
        fingerprint(pem + pem, "PUBLIC KEY")
    with pytest.raises(ValueError):
        fingerprint(pem, "CERTIFICATE")


def test_client_rejects_untrusted_ca_before_writing_state(monkeypatch, tmp_path):
    ca = b"-----BEGIN CERTIFICATE-----\nYWJj\n-----END CERTIFICATE-----\n"
    monkeypatch.setattr("scripts.blackbox_enrollment.fetch", lambda *args: ca)
    target = tmp_path / "private"
    args = SimpleNamespace(origin="https://192.168.0.25:9444", ca_sha256="0" * 64,
                           directory=str(target), action="request")
    with pytest.raises(ValueError, match="CA fingerprint mismatch"):
        client(args)
    assert not target.exists()


@pytest.mark.parametrize("address", ["0.0.0.0", "127.0.0.1", "8.8.8.8"])
def test_server_rejects_non_private_interface(address):
    with pytest.raises(ValueError, match="Private interface"):
        serve(SimpleNamespace(bind=address))
