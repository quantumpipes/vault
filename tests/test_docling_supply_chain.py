# Copyright 2026 Quantum Pipes Technologies, LLC
# SPDX-License-Identifier: Apache-2.0

"""US-origin OCR supply-chain and non-blocking async Docling tests (AGE-11)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from qp_vault.processing import docling_parser as dp

if TYPE_CHECKING:
    from pathlib import Path


class _RapidOcrStub:
    kind = "rapidocr"


class _PaddleOcrStub:
    kind = "paddleocr"


class _TesseractStub:
    kind = "tesseract_cli"


class _AutoOcrStub:
    kind = "auto"


def test_validate_ocr_options_rejects_rapidocr_and_paddleocr() -> None:
    """RapidOCR, PaddleOCR, and OcrAutoOptions (`auto`) must be rejected unconditionally."""
    with pytest.raises(ValueError, match="banned"):
        dp.validate_ocr_options({"ocr_options": _RapidOcrStub()})
    with pytest.raises(ValueError, match="banned"):
        dp.validate_ocr_options({"ocr_options": _PaddleOcrStub()})
    with pytest.raises(ValueError, match="auto"):
        dp.validate_ocr_options({"ocr_options": _AutoOcrStub()})

    # Allowlisted US-origin / permissive engines pass cleanly.
    dp.validate_ocr_options({"ocr_options": _TesseractStub()})
    dp.validate_ocr_options({"do_ocr": False})


def test_strip_rapidocr_default_replaces_or_disables_banned_default() -> None:
    """Even if Linux Docling defaults to RapidOCR or OcrAutoOptions, _strip_rapidocr_default removes it."""
    for bad in (_RapidOcrStub(), _AutoOcrStub()):
        opts = SimpleNamespace(ocr_options=bad, do_ocr=True)
        dp._strip_rapidocr_default(opts)
        kind = str(getattr(opts.ocr_options, "kind", "")).lower()
        assert kind in dp.US_ORIGIN_OCR_ALLOWLIST or opts.do_ocr is False


@pytest.mark.asyncio
async def test_docling_parser_parse_offloads_convert_via_asyncio_to_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DoclingParser.parse() must run sync convert() off the event loop via asyncio.to_thread."""
    sample = tmp_path / "roster.pdf"
    sample.write_bytes(b"%PDF-1.4 sample")

    fake_cap = SimpleNamespace(
        available=True,
        extensions=frozenset({".pdf"}),
        version="2.99.0",
        artifacts=tmp_path,
        offline_enforced=True,
    )
    monkeypatch.setattr(dp, "capability", lambda: fake_cap)

    thread_calls: list[str] = []
    real_to_thread = asyncio.to_thread

    async def spy_to_thread(func, *args, **kwargs):
        thread_calls.append(getattr(func, "__name__", "callable"))
        return await real_to_thread(func, *args, **kwargs)

    monkeypatch.setattr(dp.asyncio, "to_thread", spy_to_thread)

    class _FakeDoc:
        pages = [1, 2, 3]

        def export_to_markdown(self) -> str:
            return "# Arkansas Roster\n| Provider | Status |\n| Acme | Active |"

    class _FakeConverter:
        def convert(self, p: str):
            assert p == str(sample)
            return SimpleNamespace(document=_FakeDoc())

    parser = dp.DoclingParser()
    parser._converter = _FakeConverter()
    res = await parser.parse(sample)

    assert thread_calls == ["_convert_sync"]
    assert res.pages == 3
    assert "Arkansas Roster" in res.text
    assert res.metadata["offline_enforced"] is True
