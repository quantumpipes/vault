# Copyright 2026 Quantum Pipes Technologies, LLC
# SPDX-License-Identifier: Apache-2.0

"""Regression tests for T-2.3 (qp-vault security hardening)."""

from __future__ import annotations

import builtins
import struct
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from qp_vault.config import VaultConfig
from qp_vault.core.hasher import compute_cid, compute_resource_hash
from qp_vault.enums import (
    DataClassification,
    MembraneResult,
    ResourceStatus,
)
from qp_vault.exceptions import VaultError
from qp_vault.models import MembranePipelineStatus
from qp_vault.protocols import ParseResult, ResourceFilter, ResourceUpdate, SearchQuery
from qp_vault.rbac import Role
from qp_vault.storage.postgres import PostgresBackend
from qp_vault.vault import AsyncVault


# ---------------------------------------------------------------------------
# 1. Persist QUARANTINED status and adversarial_status across storage backends
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_quarantine_and_adversarial_status_persist_across_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("QUANTUMPIPES_DATA_DIR", str(tmp_path / ".quantumpipes"))
    store = tmp_path / "vault_q"

    class QuarantinePipeline:
        async def screen(self, content: str) -> MembranePipelineStatus:
            return MembranePipelineStatus(
                overall_result=MembraneResult.FLAG,
                recommended_status=ResourceStatus.QUARANTINED,
            )

    v1 = AsyncVault(path=store)
    v1._membrane_pipeline = QuarantinePipeline()
    added = await v1.add("suspicious payload", name="flag.md")
    assert added.status == ResourceStatus.QUARANTINED
    assert added.adversarial_status == "suspicious"

    # Re-open from disk to prove persistence rather than in-memory model_copy.
    v2 = AsyncVault(path=store)
    reloaded = await v2.get(added.id)
    assert reloaded.status == ResourceStatus.QUARANTINED
    assert reloaded.adversarial_status.value == "suspicious"
    with pytest.raises(VaultError, match="quarantined"):
        await v2.get_content(added.id)


@pytest.mark.asyncio
async def test_postgres_update_persists_status_and_adversarial_status() -> None:
    executed: list[tuple[str, tuple]] = []

    class FakeConn:
        async def execute(self, sql: str, *params):
            executed.append((sql, params))

        async def fetchrow(self, sql: str, *params):
            return {
                "id": "r-1",
                "name": "doc.md",
                "content_hash": "abc",
                "cid": "vault://sha3-256/abc",
                "trust_tier": "working",
                "data_classification": "internal",
                "resource_type": "note",
                "status": "quarantined",
                "lifecycle": "active",
                "adversarial_status": "suspicious",
                "tags": "[]",
                "metadata": "{}",
                "created_at": "2026-01-01T00:00:00+00:00",
                "updated_at": "2026-01-01T00:00:00+00:00",
            }

    class FakeAcquire:
        async def __aenter__(self):
            return FakeConn()

        async def __aexit__(self, *args):
            return False

    class FakePool:
        def acquire(self):
            return FakeAcquire()

    backend = PostgresBackend("postgresql://example/db")
    backend._pool = FakePool()
    updated = await backend.update_resource(
        "r-1",
        ResourceUpdate(
            status=ResourceStatus.QUARANTINED.value,
            adversarial_status="suspicious",
        ),
    )
    assert executed
    sql, params = executed[0]
    assert "status = $" in sql
    assert "adversarial_status = $" in sql
    assert "quarantined" in params
    assert "suspicious" in params
    assert updated.status == ResourceStatus.QUARANTINED
    assert updated.adversarial_status.value == "suspicious"


@pytest.mark.asyncio
async def test_postgres_search_excludes_quarantined_and_selects_adversarial() -> None:
    captured: list[tuple[str, tuple]] = []

    class FakeConn:
        async def fetch(self, sql: str, *params):
            captured.append((sql, params))
            return []

    class FakeAcquire:
        async def __aenter__(self):
            return FakeConn()

        async def __aexit__(self, *args):
            return False

    class FakePool:
        def acquire(self):
            return FakeAcquire()

    for rrf in (False, True):
        captured.clear()
        backend = PostgresBackend("postgresql://example/db", rrf_enabled=rrf)
        backend._pool = FakePool()
        await backend.search(
            SearchQuery(
                query_text="hello",
                query_embedding=[0.1, 0.2],
                filters=ResourceFilter(tenant_id="t-1"),
            )
        )
        sql, _params = captured[0]
        assert "r.status != 'quarantined'" in sql
        assert "r.adversarial_status" in sql


# ---------------------------------------------------------------------------
# 2. Gate trust_tier="canonical" on Role.ADMIN in FastAPI routes
# ---------------------------------------------------------------------------


def test_canonical_trust_tier_requires_admin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from qp_vault.integrations.fastapi_routes import create_vault_router

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("QUANTUMPIPES_DATA_DIR", str(tmp_path / ".quantumpipes"))
    current_role = Role.WRITER

    async def role_dep() -> Role:
        return current_role

    vault = AsyncVault(path=tmp_path / "vault_rbac")
    app = FastAPI()
    app.include_router(create_vault_router(vault, role_resolver=role_dep), prefix="/v1/vault")
    client = TestClient(app)

    # WRITER cannot create canonical resources via POST /resources or POST /batch.
    resp = client.post(
        "/v1/vault/resources",
        json={"content": "hello", "name": "a.md", "trust_tier": "canonical"},
    )
    assert resp.status_code == 403
    batch_resp = client.post(
        "/v1/vault/batch",
        json={"sources": [{"content": "hello"}], "trust_tier": "canonical"},
    )
    assert batch_resp.status_code == 403

    # WRITER can create working resources, then cannot promote them to canonical.
    ok = client.post(
        "/v1/vault/resources",
        json={"content": "hello", "name": "w.md", "trust_tier": "working"},
    )
    assert ok.status_code == 200
    rid = ok.json()["data"]["id"]
    promote = client.put(f"/v1/vault/resources/{rid}", json={"trust_tier": "canonical"})
    assert promote.status_code == 403

    # ADMIN can create and promote canonical resources.
    current_role = Role.ADMIN
    admin_create = client.post(
        "/v1/vault/resources",
        json={"content": "policy", "name": "p.md", "trust_tier": "canonical"},
    )
    assert admin_create.status_code == 200
    admin_promote = client.put(f"/v1/vault/resources/{rid}", json={"trust_tier": "canonical"})
    assert admin_promote.status_code == 200


# ---------------------------------------------------------------------------
# 3. _verify_all recomputes chunk CIDs (and honors tenant lock)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_verify_all_detects_tampered_chunk_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("QUANTUMPIPES_DATA_DIR", str(tmp_path / ".quantumpipes"))
    vault = AsyncVault(path=tmp_path / "vault_verify")
    res = await vault.add("authentic content here", name="auth.md")

    clean = await vault.verify()
    assert clean.passed is True
    assert clean.verified_count == 1
    assert clean.failed_resources == []

    # Mutate stored chunk text without updating CID or resource content_hash.
    conn = vault._storage._get_conn()
    conn.execute("UPDATE chunks SET content = ? WHERE resource_id = ?", ("TAMPERED", res.id))
    conn.commit()

    broken = await vault.verify()
    assert broken.passed is False
    assert broken.verified_count == 0
    assert len(broken.failed_resources) == 1
    assert broken.failed_resources[0].resource_id == res.id


@pytest.mark.asyncio
async def test_verify_all_scopes_to_locked_tenant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("QUANTUMPIPES_DATA_DIR", str(tmp_path / ".quantumpipes"))
    store = tmp_path / "vault_verify_tenant"
    v = AsyncVault(path=store)
    await v.add("tenant a doc", name="a.md", tenant_id="tenant-a")
    res_b = await v.add("tenant b doc", name="b.md", tenant_id="tenant-b")

    # Tamper only tenant-b's chunk.
    conn = v._storage._get_conn()
    conn.execute("UPDATE chunks SET content = ? WHERE resource_id = ?", ("EVIL", res_b.id))
    conn.commit()

    va = AsyncVault(path=store, tenant_id="tenant-a")
    va_res = await va.verify()
    assert va_res.resource_count == 1
    assert va_res.passed is True


# ---------------------------------------------------------------------------
# 4. PostgresBackend defaults ssl_verify=True and respects it in prefer mode
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_postgres_ssl_verify_defaults_true_and_is_honored() -> None:
    import ssl as _ssl

    backend = PostgresBackend("postgresql://example/db")
    assert backend._ssl_verify is True

    captured_ssl: list[_ssl.SSLContext] = []

    async def fake_create_pool(dsn, **kwargs):
        captured_ssl.append(kwargs["ssl"])
        return object()

    with patch("qp_vault.storage.postgres.asyncpg.create_pool", side_effect=fake_create_pool):
        await backend._create_pool("prefer")
    assert captured_ssl[0].verify_mode == _ssl.CERT_REQUIRED
    assert captured_ssl[0].check_hostname is True


# ---------------------------------------------------------------------------
# 5. Hybrid X25519+ML-KEM-768 encryption and Ed25519+ML-DSA-65 signing
# ---------------------------------------------------------------------------


def test_hybrid_encryptor_x25519_plus_ml_kem_real_crypto() -> None:
    from qp_vault.encryption.hybrid import HybridEncryptor

    enc = HybridEncryptor()
    pub, sec = enc.generate_keypair()
    assert len(pub) == 32 + 1184
    assert len(sec) == 32 + 2400

    plaintext = b"classified quantum-resistant payload"
    ct = enc.encrypt(plaintext, pub)
    assert enc.decrypt(ct, sec) == plaintext

    # Flipping a byte in the ephemeral X25519 public key must fail decryption.
    tampered = bytearray(ct)
    eph_offset = 4 + 1088
    tampered[eph_offset] ^= 0x01
    with pytest.raises(ValueError):
        enc.decrypt(bytes(tampered), sec)

    # Bad length prefix and short key fail closed.
    with pytest.raises(ValueError):
        enc.decrypt(struct.pack(">I", 1088) + b"\x00" * 1088, sec)
    with pytest.raises(ValueError):
        enc.encrypt(plaintext, b"\x00" * 1184)


def test_hybrid_signer_ed25519_plus_ml_dsa_real_crypto() -> None:
    from qp_vault.encryption.ml_dsa import HybridSigner

    signer = HybridSigner()
    pub, sec = signer.generate_keypair()
    assert len(pub) == 32 + 1952
    assert len(sec) == 32 + 4032

    msg = b"immutable audit attestation"
    sig = signer.sign(msg, sec)
    assert len(sig) == 64 + 3309
    assert signer.verify(msg, sig, pub) is True
    assert signer.verify(b"tampered", sig, pub) is False

    # Flipping Ed25519 byte fails verification.
    bad_ed = bytearray(sig)
    bad_ed[0] ^= 0xFF
    assert signer.verify(msg, bytes(bad_ed), pub) is False

    # Flipping ML-DSA-65 byte fails verification.
    bad_pq = bytearray(sig)
    bad_pq[64] ^= 0xFF
    assert signer.verify(msg, bytes(bad_pq), pub) is False

    # Truncated signature fails closed.
    assert signer.verify(msg, sig[:-1], pub) is False


# ---------------------------------------------------------------------------
# 6. Fail-closed FIPS KAT and Ollama screener
# ---------------------------------------------------------------------------


def test_fips_kat_fails_closed_when_crypto_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    from qp_vault.encryption.fips_kat import (
        FIPSKATError,
        PostQuantumUnavailableError,
        run_aes_256_gcm_kat,
        run_fips_self_tests,
        run_ml_kem_768_kat,
    )

    real_import = builtins.__import__

    def block_ml_kem(name, *args, **kwargs):
        if name == "qp_vault.encryption.ml_kem":
            raise ImportError("simulated missing liboqs")
        return real_import(name, *args, **kwargs)

    def block_aes(name, *args, **kwargs):
        if name == "qp_vault.encryption.aes_gcm":
            raise ImportError("simulated missing cryptography")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", block_ml_kem)
    with pytest.raises(PostQuantumUnavailableError, match="liboqs_missing"):
        run_ml_kem_768_kat()
    report = run_fips_self_tests(require_pq=False)
    assert report.ok is False
    assert report.pq_available is False
    assert report.reason == "liboqs_missing"
    with pytest.raises(PostQuantumUnavailableError):
        run_fips_self_tests(require_pq=True)

    monkeypatch.setattr(builtins, "__import__", block_aes)
    with pytest.raises(FIPSKATError):
        run_aes_256_gcm_kat()


@pytest.mark.asyncio
async def test_ollama_screener_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    from qp_vault.membrane.screeners.ollama import OllamaScreener

    screener = OllamaScreener()
    real_import = builtins.__import__

    def block_httpx(name, *args, **kwargs):
        if name == "httpx":
            raise ImportError("simulated missing httpx")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", block_httpx)
    res = await screener.screen("benign text")
    assert res.risk_score == 1.0
    assert "screening_unavailable" in (res.flags or [])

    for bad_payload in (
        "not json",
        "[1, 2, 3]",
        "{}",
        '{"risk_score": true}',
        '{"risk_score": "NaN"}',
        '{"risk_score": 1e309}',
    ):
        parsed = OllamaScreener._parse_response(bad_payload)
        assert parsed.risk_score == 1.0
        assert "parse_error" in (parsed.flags or [])


# ---------------------------------------------------------------------------
# 7. reprocess() enforces is_local on CONFIDENTIAL/RESTRICTED resources
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reprocess_blocks_cloud_embedder_for_classified_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("QUANTUMPIPES_DATA_DIR", str(tmp_path / ".quantumpipes"))
    store = tmp_path / "vault_cls"

    class CloudEmbedder:
        dimensions = 2
        is_local = False
        embed = AsyncMock(return_value=[[0.0, 1.0]])

    v = AsyncVault(path=store)
    secret = await v.add(
        "classified text",
        name="sec.md",
        classification=DataClassification.CONFIDENTIAL,
    )
    cloud = CloudEmbedder()
    v._embedder = cloud
    with pytest.raises(VaultError, match="cloud embedder"):
        await v.reprocess(secret.id)
    cloud.embed.assert_not_awaited()

    # An embedder omitting is_local also fails closed.
    class UnknownLocalityEmbedder:
        dimensions = 2
        embed = AsyncMock(return_value=[[0.0, 1.0]])

    unknown = UnknownLocalityEmbedder()
    v._embedder = unknown
    with pytest.raises(VaultError, match="cloud embedder"):
        await v.reprocess(secret.id)
    unknown.embed.assert_not_awaited()


# ---------------------------------------------------------------------------
# 8. chunk_index binding and pre-parse size caps
# ---------------------------------------------------------------------------


def test_compute_resource_hash_binds_chunk_index() -> None:
    c1 = compute_cid("first chunk")
    c2 = compute_cid("second chunk")
    h_normal = compute_resource_hash([c1, c2], chunk_indices=[0, 1])
    h_swapped = compute_resource_hash([c1, c2], chunk_indices=[1, 0])
    assert h_normal != h_swapped
    with pytest.raises(ValueError, match="length must match"):
        compute_resource_hash([c1, c2], chunk_indices=[0])


@pytest.mark.asyncio
async def test_verify_detects_swapped_chunk_indices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qp_vault.core.chunker import ChunkerConfig

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("QUANTUMPIPES_DATA_DIR", str(tmp_path / ".quantumpipes"))
    cfg = VaultConfig(chunk_target_tokens=20, chunk_min_tokens=5, chunk_max_tokens=30, chunk_overlap_tokens=0)
    v = AsyncVault(path=tmp_path / "vault_idx", config=cfg)
    await v._ensure_initialized()
    v._resource_manager._chunker_config = ChunkerConfig(
        target_tokens=20, min_tokens=5, max_tokens=30, overlap_tokens=0
    )
    text = ("alpha " * 30) + "\n\n" + ("beta " * 30) + "\n\n" + ("gamma " * 30)
    res = await v.add(text, name="multi.md")
    chunks = sorted(await v._storage.get_chunks_for_resource(res.id), key=lambda c: c.chunk_index)
    assert len(chunks) >= 2

    # Swap chunk_index between first two chunks.
    conn = v._storage._get_conn()
    conn.execute("UPDATE chunks SET chunk_index = ? WHERE id = ?", (chunks[1].chunk_index, chunks[0].id))
    conn.execute("UPDATE chunks SET chunk_index = ? WHERE id = ?", (chunks[0].chunk_index, chunks[1].id))
    conn.commit()

    vr = await v.verify(res.id)
    assert vr.passed is False


@pytest.mark.asyncio
async def test_pre_parse_size_caps_block_before_parser_and_decode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("QUANTUMPIPES_DATA_DIR", str(tmp_path / ".quantumpipes"))

    parser_called = False

    class SpyParser:
        supported_extensions = {".spy"}

        async def parse(self, path: Path) -> ParseResult:
            nonlocal parser_called
            parser_called = True
            return ParseResult(text="should not run")

    cfg = VaultConfig(max_file_size_mb=1)
    v = AsyncVault(path=tmp_path / "vault_cap", config=cfg)
    v._parsers = [SpyParser()]

    big_file = tmp_path / "huge.spy"
    big_file.write_bytes(b"x" * (1024 * 1024 + 100))
    with pytest.raises(VaultError, match="exceeds max size"):
        await v.add_file(big_file, base_dir=tmp_path)
    assert parser_called is False

    big_bytes = b"y" * (1024 * 1024 + 100)
    with pytest.raises(VaultError, match="exceeds max size"):
        await v.add(big_bytes, name="huge.bin")
