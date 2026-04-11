# -*- coding: utf-8 -*-
"""
Совместимость с anet-keygen (ZeroTworu/anet, anet-keygen/src/main.rs):
ed25519-dalek SigningKey/VerifyingKey, fingerprint = BASE64(SHA256(pub)[0:16]).
"""
from __future__ import annotations

import base64
import hashlib

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def _priv_pub_raw() -> tuple[bytes, bytes]:
    sk = Ed25519PrivateKey.generate()
    priv = sk.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    pub = sk.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return priv, pub


def fingerprint_from_verifying_key(pub32: bytes) -> str:
    h = hashlib.sha256(pub32).digest()[:16]
    return base64.b64encode(h).decode("ascii")


def b64_priv_pub(priv32: bytes, pub32: bytes) -> tuple[str, str]:
    return (
        base64.b64encode(priv32).decode("ascii"),
        base64.b64encode(pub32).decode("ascii"),
    )


def generate_client_keypair() -> tuple[str, str, str]:
    """private_key (server.toml / client), public_key, fingerprint для allowed_clients."""
    priv, pub = _priv_pub_raw()
    priv_b64, pub_b64 = b64_priv_pub(priv, pub)
    return priv_b64, pub_b64, fingerprint_from_verifying_key(pub)


def generate_server_signing_keypair() -> tuple[str, str]:
    """server_signing_key (приватный), публичный ключ для client.toml server_pub_key."""
    priv, pub = _priv_pub_raw()
    return b64_priv_pub(priv, pub)
