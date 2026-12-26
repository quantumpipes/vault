# Copyright 2026 Quantum Pipes Technologies, LLC
# SPDX-License-Identifier: Apache-2.0

"""ML-DSA-65 and hybrid Ed25519 + ML-DSA-65 signatures for provenance attestation.

Signs and verifies data using ML-DSA-65 (FIPS 204) directly via ``MLDSASigner``,
or as a dual classical + post-quantum hybrid (Ed25519 + ML-DSA-65) via
``HybridSigner`` for defense-in-depth on long-lived audit attestations.

Requires: pip install qp-vault[pq]
"""

from __future__ import annotations

try:
    import oqs

    HAS_OQS = True
except ImportError:
    HAS_OQS = False

try:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey,
        Ed25519PublicKey,
    )

    HAS_ED25519 = True
except ImportError:
    HAS_ED25519 = False

# Fixed binary lengths for Ed25519 + ML-DSA-65 hybrid artifacts.
_ED25519_PUBLIC_KEY_LEN = 32
_ED25519_SECRET_KEY_LEN = 32
_ED25519_SIGNATURE_LEN = 64
_ML_DSA_65_PUBLIC_KEY_LEN = 1952
_ML_DSA_65_SECRET_KEY_LEN = 4032
_ML_DSA_65_SIGNATURE_LEN = 3309
_HYBRID_SIG_DOMAIN = b"qp-vault/hybrid-sig/ed25519+ml-dsa-65/v1\x00"


class MLDSASigner:
    """ML-DSA-65 digital signature manager (FIPS 204).

    Generates keypairs, signs data, and verifies signatures.
    Used for provenance attestation and audit record signing.

    Usage:
        signer = MLDSASigner()
        pub, sec = signer.generate_keypair()
        signature = signer.sign(b"data", sec)
        assert signer.verify(b"data", signature, pub)
    """

    ALGORITHM = "ML-DSA-65"

    def __init__(self) -> None:
        if not HAS_OQS:
            raise ImportError(
                "liboqs-python is required for ML-DSA-65. Install with: pip install qp-vault[pq]"
            )

    def generate_keypair(self) -> tuple[bytes, bytes]:
        """Generate an ML-DSA-65 keypair.

        Returns:
            (public_key, secret_key) as bytes.
        """
        sig = oqs.Signature(self.ALGORITHM)
        public_key = sig.generate_keypair()
        secret_key = sig.export_secret_key()
        return public_key, secret_key

    def sign(self, message: bytes, secret_key: bytes) -> bytes:
        """Sign a message with ML-DSA-65.

        Args:
            message: The data to sign.
            secret_key: ML-DSA-65 secret key.

        Returns:
            The signature bytes.
        """
        sig = oqs.Signature(self.ALGORITHM, secret_key=secret_key)
        return sig.sign(message)  # type: ignore[no-any-return]

    def verify(self, message: bytes, signature: bytes, public_key: bytes) -> bool:
        """Verify an ML-DSA-65 signature.

        Args:
            message: The original signed data.
            signature: The signature to verify.
            public_key: ML-DSA-65 public key.

        Returns:
            True if signature is valid.
        """
        sig = oqs.Signature(self.ALGORITHM)
        return sig.verify(message, signature, public_key)  # type: ignore[no-any-return]


class HybridSigner:
    """Hybrid Ed25519 + ML-DSA-65 digital signature manager.

    Combines classical Ed25519 with post-quantum ML-DSA-65 (FIPS 204).
    Verification succeeds only when both signatures are valid over the
    domain-separated message.

    Key formats:
        public_key:  ed25519_pub (32) || ml_dsa_65_pub (1952) = 1984 bytes
        secret_key:  ed25519_sec (32) || ml_dsa_65_sec (4032) = 4064 bytes
        signature:   ed25519_sig (64) || ml_dsa_65_sig (3309) = 3373 bytes
    """

    ALGORITHM = "Ed25519+ML-DSA-65"

    def __init__(self) -> None:
        if not HAS_ED25519:
            raise ImportError(
                "cryptography is required for Ed25519 hybrid signing. "
                "Install with: pip install qp-vault[encryption]"
            )
        self._pq = MLDSASigner()

    def generate_keypair(self) -> tuple[bytes, bytes]:
        """Generate a paired Ed25519 + ML-DSA-65 keypair.

        Returns:
            (public_key, secret_key) as concatenated raw bytes.
        """
        ed_priv = Ed25519PrivateKey.generate()
        ed_pub_bytes = ed_priv.public_key().public_bytes(
            serialization.Encoding.Raw,
            serialization.PublicFormat.Raw,
        )
        ed_sec_bytes = ed_priv.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )
        pq_pub, pq_sec = self._pq.generate_keypair()
        return ed_pub_bytes + pq_pub, ed_sec_bytes + pq_sec

    def sign(self, message: bytes, secret_key: bytes) -> bytes:
        """Sign a message with both Ed25519 and ML-DSA-65.

        Args:
            message: The data to sign.
            secret_key: Paired Ed25519 (32B) || ML-DSA-65 (4032B) secret key.

        Returns:
            Concatenated Ed25519 (64B) || ML-DSA-65 (3309B) signature bytes.

        Raises:
            ValueError: If secret_key length does not match the hybrid key size.
        """
        expected_len = _ED25519_SECRET_KEY_LEN + _ML_DSA_65_SECRET_KEY_LEN
        if len(secret_key) != expected_len:
            raise ValueError(
                f"Invalid hybrid secret key length: expected {expected_len}, got {len(secret_key)}"
            )
        payload = _HYBRID_SIG_DOMAIN + message
        ed_priv = Ed25519PrivateKey.from_private_bytes(secret_key[:_ED25519_SECRET_KEY_LEN])
        ed_sig = ed_priv.sign(payload)
        pq_sig = self._pq.sign(payload, secret_key[_ED25519_SECRET_KEY_LEN:])
        return ed_sig + pq_sig

    def verify(self, message: bytes, signature: bytes, public_key: bytes) -> bool:
        """Verify both Ed25519 and ML-DSA-65 signatures (fail-closed).

        Args:
            message: The original signed data.
            signature: Paired Ed25519 (64B) || ML-DSA-65 (3309B) signature.
            public_key: Paired Ed25519 (32B) || ML-DSA-65 (1952B) public key.

        Returns:
            True only if both Ed25519 and ML-DSA-65 signatures verify.
        """
        expected_sig_len = _ED25519_SIGNATURE_LEN + _ML_DSA_65_SIGNATURE_LEN
        expected_pub_len = _ED25519_PUBLIC_KEY_LEN + _ML_DSA_65_PUBLIC_KEY_LEN
        if len(signature) != expected_sig_len or len(public_key) != expected_pub_len:
            return False

        payload = _HYBRID_SIG_DOMAIN + message
        ed_sig = signature[:_ED25519_SIGNATURE_LEN]
        pq_sig = signature[_ED25519_SIGNATURE_LEN:]
        ed_pub_bytes = public_key[:_ED25519_PUBLIC_KEY_LEN]
        pq_pub_bytes = public_key[_ED25519_PUBLIC_KEY_LEN:]

        try:
            ed_pub = Ed25519PublicKey.from_public_bytes(ed_pub_bytes)
            ed_pub.verify(ed_sig, payload)
        except (InvalidSignature, ValueError):
            return False

        try:
            return bool(self._pq.verify(payload, pq_sig, pq_pub_bytes))
        except (ValueError, RuntimeError):
            return False
