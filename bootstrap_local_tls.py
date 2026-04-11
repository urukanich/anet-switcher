# -*- coding: utf-8 -*-
"""
Self-signed TLS для QUIC на машине свитчера (cryptography), без openssl на удалённых нодах.
Формат PEM как в https://github.com/ZeroTworu/anet/blob/master/contrib/docs/anet.ru.md
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.x509.oid import NameOID

log = logging.getLogger("anet-switcher.bootstrap-tls")


def local_generate_quic_tls_pems() -> tuple[str, str]:
    """Self-signed TLS (CN=alco, SAN DNS:alco) для встраивания в server.toml."""
    private_key = ed25519.Ed25519PrivateKey.generate()
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "alco")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(timezone.utc) - timedelta(minutes=1))
        .not_valid_after(datetime.now(timezone.utc) + timedelta(days=3650))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("alco")]),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(private_key, None)
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode("ascii")
    key_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    return cert_pem.strip() + "\n", key_pem.strip() + "\n"
