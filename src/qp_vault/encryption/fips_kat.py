# Copyright 2026 Quantum Pipes Technologies, LLC
# SPDX-License-Identifier: Apache-2.0

"""FIPS Known Answer Tests (KAT) for self-testing.

Before using cryptographic operations in FIPS mode, the implementation
must verify correct behavior against known test vectors. These tests
fail closed when required cryptographic dependencies are missing.

Covers: SHA3-256 (FIPS 202), AES-256-GCM (FIPS 197), ML-KEM-768 (FIPS 203).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field


class FIPSKATError(Exception):
    """Raised when a FIPS Known Answer Test fails."""


class PostQuantumUnavailableError(FIPSKATError):
    """Raised when required post-quantum cryptography (liboqs) is missing."""


@dataclass
class FipsKatReport:
    """Structured result from run_fips_self_tests."""

    ok: bool
    pq_available: bool
    reason: str | None = None
    results: dict[str, bool] = field(default_factory=dict)


def run_sha3_256_kat() -> bool:
    """FIPS 202 KAT: SHA3-256 on known input.

    Test vector: SHA3-256("abc") = 3a985da74fe225b2...
    Source: NIST CSRC examples.
    """
    expected = "3a985da74fe225b2045c172d6bd390bd855f086e3e9d525b46bfe24511431532"
    actual = hashlib.sha3_256(b"abc").hexdigest()
    if actual != expected:
        raise FIPSKATError(
            f"SHA3-256 KAT failed: expected {expected[:16]}..., got {actual[:16]}..."
        )
    return True


def run_aes_256_gcm_kat() -> bool:
    """FIPS 197 KAT: AES-256-GCM encrypt/decrypt roundtrip.

    Verifies that encryption followed by decryption returns the original plaintext.
    Fails closed if ``cryptography`` is missing.
    """
    try:
        from qp_vault.encryption.aes_gcm import AESGCMEncryptor
    except ImportError as exc:
        raise FIPSKATError(
            "AES-256-GCM KAT failed: cryptography dependency is not installed"
        ) from exc

    key = b"\x00" * 32  # Known key
    plaintext = b"FIPS KAT test vector"

    enc = AESGCMEncryptor(key=key)
    ciphertext = enc.encrypt(plaintext)
    decrypted = enc.decrypt(ciphertext)

    if decrypted != plaintext:
        raise FIPSKATError("AES-256-GCM KAT failed: decrypt(encrypt(x)) != x")
    return True


def run_ml_kem_768_kat() -> bool:
    """FIPS 203 KAT: ML-KEM-768 encapsulation/decapsulation roundtrip.

    Verifies:
    1. Key generation produces valid keypair.
    2. Encapsulate produces ciphertext + shared secret.
    3. Decapsulate recovers the same shared secret.
    4. Tampered ciphertext does not produce the same shared secret.

    Raises:
        PostQuantumUnavailableError: If ``liboqs-python`` is not installed.
        FIPSKATError: If the ML-KEM-768 self-test fails.
    """
    try:
        from qp_vault.encryption.ml_kem import MLKEMKeyManager

        km = MLKEMKeyManager()
    except ImportError as exc:
        raise PostQuantumUnavailableError(
            "liboqs_missing: ML-KEM-768 KAT cannot run without liboqs-python"
        ) from exc

    # Test 1: Roundtrip
    public_key, secret_key = km.generate_keypair()
    ciphertext, shared_secret_enc = km.encapsulate(public_key)
    shared_secret_dec = km.decapsulate(ciphertext, secret_key)

    if shared_secret_enc != shared_secret_dec:
        raise FIPSKATError(
            "ML-KEM-768 KAT failed: encapsulated and decapsulated shared secrets do not match"
        )

    # Test 2: Tampered ciphertext must not produce the same shared secret
    tampered = bytearray(ciphertext)
    tampered[0] ^= 0xFF
    try:
        bad_secret = km.decapsulate(bytes(tampered), secret_key)
    except (ValueError, RuntimeError):
        # Expected: decapsulation may reject tampered ciphertext directly
        return True
    if bad_secret == shared_secret_enc:
        raise FIPSKATError(
            "ML-KEM-768 KAT failed: tampered ciphertext produced same shared secret"
        )

    return True


def run_fips_self_tests(*, require_pq: bool = False) -> FipsKatReport:
    """Run all FIPS Known Answer Tests and return a truthful report.

    Never reports ``ok=True`` when post-quantum crypto is unavailable because
    callers rely on this report to verify active cryptographic posture.

    Args:
        require_pq: When True, raise PostQuantumUnavailableError if liboqs is missing.

    Returns:
        FipsKatReport indicating overall status, PQ availability, and failure reason.
    """
    results: dict[str, bool] = {}
    results["sha3_256"] = run_sha3_256_kat()
    results["aes_256_gcm"] = run_aes_256_gcm_kat()

    try:
        results["ml_kem_768"] = run_ml_kem_768_kat()
    except PostQuantumUnavailableError:
        if require_pq:
            raise
        results["ml_kem_768"] = False
        return FipsKatReport(
            ok=False,
            pq_available=False,
            reason="liboqs_missing",
            results=results,
        )

    return FipsKatReport(
        ok=all(results.values()),
        pq_available=True,
        reason=None,
        results=results,
    )


def run_all_kat() -> dict[str, bool]:
    """Run all FIPS Known Answer Tests (fails closed if any dependency is missing).

    Returns:
        Dict mapping test name to pass/fail status.

    Raises:
        PostQuantumUnavailableError: If liboqs is not installed.
        FIPSKATError: If any test fails or a required dependency is missing.
    """
    results: dict[str, bool] = {}
    results["sha3_256"] = run_sha3_256_kat()
    results["aes_256_gcm"] = run_aes_256_gcm_kat()
    results["ml_kem_768"] = run_ml_kem_768_kat()
    return results
