# Copyright 2026 Quantum Pipes Technologies, LLC
# SPDX-License-Identifier: Apache-2.0

"""Red-before-green tests for qp-vault Postgres tenant filter and str-as-path fix (T-1.4 / TST-04)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from qp_vault.protocols import ResourceFilter, SearchQuery
from qp_vault.storage.postgres import PostgresBackend
from qp_vault.vault import AsyncVault


@pytest.mark.asyncio
async def test_postgres_search_binds_tenant_id_in_hybrid_and_rrf() -> None:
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
        query = SearchQuery(
            query_text="hello",
            query_embedding=[0.0, 1.0],
            top_k=5,
            filters=ResourceFilter(tenant_id="tenant-xyz"),
        )
        await backend.search(query)
        assert len(captured) == 1
        sql, params = captured[0]
        assert "r.tenant_id = $" in sql, f"Missing r.tenant_id filter (rrf={rrf}): {sql}"
        assert "tenant-xyz" in params, f"Missing bound tenant_id param (rrf={rrf}): {params}"


@pytest.mark.asyncio
async def test_vault_add_str_never_reads_local_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("QUANTUMPIPES_DATA_DIR", str(tmp_path / ".quantumpipes"))
    secret_file = tmp_path / "host-secret.txt"
    secret_file.write_text("TOP_SECRET_CREDENTIAL", encoding="utf-8")

    vault = AsyncVault(path=tmp_path / "vault_store")
    res = await vault.add(str(secret_file), name="note.md")
    chunks = await vault._storage.get_chunks_for_resource(res.id)
    joined = "\n".join(c.content for c in chunks)
    assert "TOP_SECRET_CREDENTIAL" not in joined, (
        "vault.add(str) probed Path(source).exists() and read host file contents"
    )
    assert str(secret_file) in joined


@pytest.mark.asyncio
async def test_vault_add_file_enforces_base_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qp_vault.exceptions import VaultError

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("QUANTUMPIPES_DATA_DIR", str(tmp_path / ".quantumpipes"))
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("SECRET", encoding="utf-8")
    inside = allowed / "ok.txt"
    inside.write_text("HELLO_ALLOWED", encoding="utf-8")

    vault = AsyncVault(path=tmp_path / "vault_store")
    with pytest.raises(VaultError):
        await vault.add_file(outside, base_dir=allowed)
    res = await vault.add_file(inside, base_dir=allowed)
    chunks = await vault._storage.get_chunks_for_resource(res.id)
    assert any("HELLO_ALLOWED" in c.content for c in chunks)
