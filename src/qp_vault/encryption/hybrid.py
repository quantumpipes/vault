# Copyright 2026 Quantum Pipes Technologies, LLC
# SPDX-License-Identifier: Apache-2.0

"""Hybrid encryption: X25519 + ML-KEM-768 key exchange + AES-256-GCM data encryption.

Combines classical elliptic-curve key agreement (X25519) with post-quantum
key encapsulation (FIPS 203 ML-KEM-768) and symmetric encryption (FIPS 197
AES-256-GCM) for defense-in-depth:

1. X25519 ephemeral ECDH derives a 32-byte classical shared secret.
2. ML-KEM-768 encapsulates a 32-byte post-quantum shared secret.
3. Both shared secrets are combined via HKDF-SHA3-256 to derive the AES-256-GCM key.
4. Data is encrypted with AES-256-GCM, with both the KEM ciphertext and the
   ephemeral X25519 public key bound as AAD.

Key formats:
    public_key:  x25519_pub (32) || ml_kem_768_pub (1184) = 1216 bytes
    secret_key:  x25519_sec (32) || ml_kem_768_sec (2400) = 2432 bytes

Ciphertext format:
    kem_ct_len (4) || kem_ct (1088) || eph_x25519_pub (32) || aes_nonce (12) || aes_ct || aes_tag (16)

Requires: pip install qp-vault[pq,encryption]
"""

from __future__ import annotations

import hashlib
import hmac
import struct

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey

from qp_vault.encryption.aes_gcm import AESGCMEncryptor
from qp_vault.encryption.ml_kem import MLKEMKeyManager

# ML-KEM-768 exact FIPS 203 sizes. Enforced on encrypt/decrypt so malformed or
# attacker-controlled length prefixes cannot drive slicing or downgrade keys.
_ML_KEM_768_PUBLIC_KEY_LEN = 1184
_ML_KEM_768_SECRET_KEY_LEN = 2400
_ML_KEM_768_CIPHERTEXT_LEN = 1088

# X25519 raw key size.
_X25519_KEY_LEN = 32

# Combined hybrid key sizes.
_HYBRID_PUBLIC_KEY_LEN = _X25519_KEY_LEN + _ML_KEM_768_PUBLIC_KEY_LEN
_HYBRID_SECRET_KEY_LEN = _X25519_KEY_LEN + _ML_KEM_768_SECRET_KEY_LEN

# AES-256-GCM overhead: 12-byte nonce + 16-byte tag.
_AES_GCM_OVERHEAD = 12 + 16

# Domain-separation labels for HKDF key derivation and AES-GCM AAD.
_KDF_INFO = b"qp-vault/hybrid/ml-kem-768+aes-256-gcm/v1"
_HYBRID_KDF_INFO = b"qp-vault/hybrid/x25519+ml-kem-768+aes-256-gcm/v2"
_AAD_CONTEXT = b"qp-vault/hybrid/v2"


def _derive_aes_key(shared_secret: bytes, classical_secret: bytes = b"") -> bytes:
    """Derive a 32-byte AES-256 key via HKDF-SHA3-256.

    Combines the ML-KEM-768 shared secret and (in hybrid mode) the X25519
    shared secret with domain-separated ``info`` labels so neither secret is
    used raw as the symmetric key. Implemented with stdlib HMAC-SHA3-256.
    """
    combined = shared_secret + classical_secret
    info = _HYBRID_KDF_INFO if classical_secret else _KDF_INFO
    # Extract: salt of zeros (input secrets are uniform 32-byte values).
    prk = hmac.new(b"\x00" * 32, combined, hashlib.sha3_256).digest()
    # Expand: a single 32-byte block (T(1) = HMAC(PRK, info || 0x01)).
    okm = hmac.new(prk, info + b"\x01", hashlib.sha3_256).digest()
    return okm[:32]


class HybridEncryptor:
    """X25519 + ML-KEM-768 + AES-256-GCM hybrid encryption.

    Provides defense-in-depth encryption combining classical X25519 key
    agreement with post-quantum ML-KEM-768 key encapsulation.

    Usage:
        enc = HybridEncryptor()
        pub, sec = enc.generate_keypair()
        ciphertext = enc.encrypt(b"secret data", pub)
        plaintext = enc.decrypt(ciphertext, sec)
    """

    def __init__(self) -> None:
        self._kem = MLKEMKeyManager()

    def generate_keypair(self) -> tuple[bytes, bytes]:
        """Generate a hybrid X25519 + ML-KEM-768 keypair.

        Returns:
            (public_key, secret_key) where public_key is 1216 bytes and
            secret_key is 2432 bytes.
        """
        x25519_priv = X25519PrivateKey.generate()
        x25519_pub_bytes = x25519_priv.public_key().public_bytes(
            serialization.Encoding.Raw,
            serialization.PublicFormat.Raw,
        )
        x25519_sec_bytes = x25519_priv.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )
        kem_pub, kem_sec = self._kem.generate_keypair()
        return x25519_pub_bytes + kem_pub, x25519_sec_bytes + kem_sec

    def encrypt(self, plaintext: bytes, public_key: bytes) -> bytes:
        """Encrypt data with hybrid X25519 + ML-KEM-768 + AES-256-GCM.

        Args:
            plaintext: Data to encrypt.
            public_key: Combined X25519 (32B) || ML-KEM-768 (1184B) public key.

        Returns:
            Hybrid ciphertext: kem_ct_len(4) || kem_ct(1088) || eph_x25519_pub(32) || aes_encrypted.

        Raises:
            ValueError: If public_key does not match the hybrid key length.
        """
        if len(public_key) != _HYBRID_PUBLIC_KEY_LEN:
            raise ValueError(
                f"Invalid hybrid public key length: expected {_HYBRID_PUBLIC_KEY_LEN}, "
                f"got {len(public_key)}"
            )
        x25519_pub_bytes = public_key[:_X25519_KEY_LEN]
        kem_pub = public_key[_X25519_KEY_LEN:]

        # Step 1: Ephemeral X25519 key agreement -> classical shared secret (32 bytes)
        eph_priv = X25519PrivateKey.generate()
        eph_pub_bytes = eph_priv.public_key().public_bytes(
            serialization.Encoding.Raw,
            serialization.PublicFormat.Raw,
        )
        recipient_x25519_pub = X25519PublicKey.from_public_bytes(x25519_pub_bytes)
        x25519_shared = eph_priv.exchange(recipient_x25519_pub)

        # Step 2: ML-KEM-768 key encapsulation -> PQ shared secret (32 bytes)
        kem_ciphertext, kem_shared = self._kem.encapsulate(kem_pub)

        # Step 3: Derive the AES key from both shared secrets via HKDF-SHA3-256,
        # and bind both the KEM ciphertext and ephemeral X25519 public key into AAD.
        aes = AESGCMEncryptor(key=_derive_aes_key(kem_shared, x25519_shared))
        aad = _AAD_CONTEXT + kem_ciphertext + eph_pub_bytes
        aes_encrypted = aes.encrypt(plaintext, associated_data=aad)

        # Step 4: Pack: kem_ct_len || kem_ct || eph_x25519_pub || aes_encrypted
        return (
            struct.pack(">I", len(kem_ciphertext))
            + kem_ciphertext
            + eph_pub_bytes
            + aes_encrypted
        )

    def decrypt(self, data: bytes, secret_key: bytes) -> bytes:
        """Decrypt hybrid X25519 + ML-KEM-768 + AES-256-GCM ciphertext.

        Args:
            data: Hybrid ciphertext from encrypt().
            secret_key: Combined X25519 (32B) || ML-KEM-768 (2400B) secret key.

        Returns:
            Decrypted plaintext.

        Raises:
            ValueError: If key length, ciphertext framing, or authentication fails.
        """
        if len(secret_key) != _HYBRID_SECRET_KEY_LEN:
            raise ValueError(
                f"Invalid hybrid secret key length: expected {_HYBRID_SECRET_KEY_LEN}, "
                f"got {len(secret_key)}"
            )

        # Step 1: Unpack kem_ct_len and validate framing before any slicing.
        if len(data) < 4:
            raise ValueError("Hybrid ciphertext too short")
        kem_ct_len = struct.unpack(">I", data[:4])[0]

        # Never trust the attacker-controlled length prefix because an oversized
        # or short value could drive slicing or downgrade decapsulation.
        if kem_ct_len != _ML_KEM_768_CIPHERTEXT_LEN:
            raise ValueError("Invalid KEM ciphertext length")
        min_len = 4 + kem_ct_len + _X25519_KEY_LEN + _AES_GCM_OVERHEAD
        if len(data) < min_len:
            raise ValueError("Hybrid ciphertext truncated")

        # Step 2: Extract KEM ciphertext, ephemeral X25519 public key, and AES body.
        kem_end = 4 + kem_ct_len
        eph_end = kem_end + _X25519_KEY_LEN
        kem_ciphertext = data[4:kem_end]
        eph_pub_bytes = data[kem_end:eph_end]
        aes_encrypted = data[eph_end:]

        # Step 3: Recover both shared secrets (classical X25519 + PQ ML-KEM-768).
        x25519_sec_bytes = secret_key[:_X25519_KEY_LEN]
        kem_sec = secret_key[_X25519_KEY_LEN:]
        x25519_priv = X25519PrivateKey.from_private_bytes(x25519_sec_bytes)
        x25519_shared = x25519_priv.exchange(X25519PublicKey.from_public_bytes(eph_pub_bytes))
        kem_shared = self._kem.decapsulate(kem_ciphertext, kem_sec)

        # Step 4: Derive the AES key and verify AAD binding to both key-exchange halves.
        aes = AESGCMEncryptor(key=_derive_aes_key(kem_shared, x25519_shared))
        aad = _AAD_CONTEXT + kem_ciphertext + eph_pub_bytes
        return aes.decrypt(aes_encrypted, associated_data=aad)

    def decrypt_legacy_mlkem_v1(self, data: bytes, secret_key: bytes) -> bytes:
        """Read-only decryptor for pre-T-2.3 ML-KEM-768-only holding-pen blobs.

        Kept solely so existing ``2400``-byte keys and rows sealed by
        ``orbit-edge`` v1 remain readable during key rotation. New encryptions
        always use hybrid ``X25519 + ML-KEM-768`` via :meth:`encrypt`.
        """
        if len(secret_key) != _ML_KEM_768_SECRET_KEY_LEN:
            raise ValueError(
                f"Invalid legacy ML-KEM-768 secret key length: "
                f"expected {_ML_KEM_768_SECRET_KEY_LEN}, got {len(secret_key)}"
            )
        if len(data) < 4:
            raise ValueError("Legacy ciphertext too short")
        kem_ct_len = struct.unpack(">I", data[:4])[0]
        if kem_ct_len != _ML_KEM_768_CIPHERTEXT_LEN:
            raise ValueError("Invalid legacy KEM ciphertext length")
        if len(data) < 4 + kem_ct_len + _AES_GCM_OVERHEAD:
            raise ValueError("Legacy ciphertext truncated")
        kem_ciphertext = data[4 : 4 + kem_ct_len]
        aes_encrypted = data[4 + kem_ct_len :]
        kem_shared = self._kem.decapsulate(kem_ciphertext, secret_key)
        aes = AESGCMEncryptor(key=_derive_aes_key(kem_shared))
        return aes.decrypt(aes_encrypted, associated_data=b"qp-vault/hybrid/v1" + kem_ciphertext)
