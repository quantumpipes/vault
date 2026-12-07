# Copyright 2026 Quantum Pipes Technologies, LLC
# SPDX-License-Identifier: Apache-2.0

"""Docling document parser: the ONE document-extraction seam in this estate.

Every space that reads a primary document (verisgov, hcbs-ai, waaban, hyperlocal-hub,
greaternorthwoods) goes through this class. Do not construct a `DocumentConverter`
anywhere else. A declared seam with no injector becomes a reimplementation, and this
one was reimplemented three times before 2026-08-16.

Two things changed that day and both are load-bearing:

**The extension set is derived, not written.** It comes from the installed docling's
own `FormatToExtensions`, minus the formats another vault parser owns better. The
previous hand-written set claimed `.rtf`, `.epub`, `.mobi`, `.odt` and the legacy
Office trio, none of which docling reads, so a matching file routed here and crashed.
See `document_intelligence._CEDED` for what is deliberately given away and why.

**Absence is a capability answer, not an ImportError.** `capability()` reports whether
the Document Intelligence pack is installed and its models staged. Ask before you
parse. `DoclingParser()` raises `DocumentIntelligenceUnavailable`, whose message is
written for a person, only if you skipped that check.

Formats docling cannot read route to an alternate parser where one exists
(`ALTERNATE_PARSERS`), and to a named refusal where none does. A file type is never
silently dropped.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from qp_vault.processing.document_intelligence import (
    DocumentIntelligence,
    DocumentIntelligenceUnavailable,
    capability,
)
from qp_vault.protocols import ParseResult

if TYPE_CHECKING:
    from pathlib import Path

#: Formats this estate must read that docling does not support. Each entry names the
#: module that does. Keep the reason with the mapping: the RTF entry exists because
#: Utah publishes its administrative code as RTF and R539-3 (Rights and Protections)
#: and R539-4 (Behavior Interventions) are load-bearing for the HCBS corpus.
ALTERNATE_PARSERS: dict[str, str] = {
    ".rtf": "qp_vault.processing.rtf_parser:RtfParser",
}

#: Back-compatible alias. Prefer `capability().available`, which also tells you WHY.
HAS_DOCLING: bool = capability().available


def supported_extensions() -> frozenset[str]:
    """What the INSTALLED docling reads, right now. Cheap; safe to call repeatedly."""
    return capability().extensions


#: Permitted US-origin / permissive non-PRC OCR backends (AGE-11).
US_ORIGIN_OCR_ALLOWLIST: frozenset[str] = frozenset({
    "tesseract",
    "tesseract_cli",
    "granite_docling_v2",
    "nemotron_parse_2",
    "nemotron_ocr_v2",
    "ocrmac",
})

#: Banned PRC-origin OCR backends (e.g. Linux Docling RapidOCR -> Baidu PaddleOCR ONNX).
BANNED_OCR_ENGINES: frozenset[str] = frozenset({
    "rapidocr",
    "rapid_ocr",
    "paddleocr",
    "paddle_ocr",
    "easyocr",
})


def validate_ocr_options(pdf_options: dict[str, Any]) -> None:
    """Reject banned PRC OCR engines, `OcrAutoOptions` (`auto`), and unallowlisted backends.

    Args:
        pdf_options: Keyword arguments intended for ``PdfPipelineOptions``.

    Raises:
        ValueError: If ``ocr_options`` names a banned, empty, auto, or unallowlisted engine.
    """
    ocr_opts = pdf_options.get("ocr_options")
    if ocr_opts is None:
        return
    raw_kind = getattr(ocr_opts, "kind", None)
    kind = str(raw_kind if raw_kind is not None else type(ocr_opts).__name__).strip().lower()
    if not kind:
        raise ValueError(
            "OCR backend kind cannot be empty; specify an explicit US-origin backend: "
            f"{sorted(US_ORIGIN_OCR_ALLOWLIST)}."
        )
    if kind == "auto" or "auto" in type(ocr_opts).__name__.lower():
        raise ValueError(
            "OCR backend 'auto' (OcrAutoOptions) is disallowed because Linux Docling can "
            "dynamically load RapidOCR/PaddleOCR. Specify an explicit allowlisted backend: "
            f"{sorted(US_ORIGIN_OCR_ALLOWLIST)}."
        )
    for banned in BANNED_OCR_ENGINES:
        if banned in kind:
            raise ValueError(
                f"OCR backend {kind!r} is banned by the US-origin supply-chain policy "
                f"(RapidOCR/PaddleOCR weights forbidden). Use an allowlisted backend: "
                f"{sorted(US_ORIGIN_OCR_ALLOWLIST)}."
            )
    if kind not in US_ORIGIN_OCR_ALLOWLIST:
        raise ValueError(
            f"OCR backend {kind!r} is not in US_ORIGIN_OCR_ALLOWLIST: "
            f"{sorted(US_ORIGIN_OCR_ALLOWLIST)}."
        )


def _strip_rapidocr_default(opts: Any) -> None:
    """Enforce US-origin OCR allowlist on PdfPipelineOptions (blocks RapidOCR and OcrAutoOptions)."""
    ocr_opts = getattr(opts, "ocr_options", None)
    if ocr_opts is None:
        return
    raw_kind = getattr(ocr_opts, "kind", None)
    kind = str(raw_kind if raw_kind is not None else type(ocr_opts).__name__).strip().lower()
    is_auto = kind == "auto" or "auto" in type(ocr_opts).__name__.lower()
    if is_auto or kind not in US_ORIGIN_OCR_ALLOWLIST:
        try:
            from docling.datamodel.pipeline_options import TesseractCliOcrOptions

            opts.ocr_options = TesseractCliOcrOptions()
        except ImportError:
            opts.do_ocr = False


def new_converter(**pdf_options: Any) -> Any:
    """Build a FRESH configured `DocumentConverter`, with caller PDF pipeline options.

    Enforces air-gap operation (`enable_remote_services = False`), pins staged artifacts,
    and bans PRC-origin OCR backends (`RapidOCR` / Baidu PaddleOCR) unconditionally.

    Raises:
        DocumentIntelligenceUnavailable: the pack is not installed.
        ValueError: caller explicitly requested a banned or unallowlisted OCR backend.
    """
    validate_ocr_options(pdf_options)

    cap = capability()
    if not cap.available:
        raise DocumentIntelligenceUnavailable(cap)

    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption

    opts = PdfPipelineOptions(**pdf_options)
    if cap.artifacts is not None:
        opts.artifacts_path = str(cap.artifacts)
    opts.enable_remote_services = False
    _strip_rapidocr_default(opts)
    return DocumentConverter(
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)}
    )


class DoclingParser:
    """Parse documents using docling, with structural awareness.

    Handles multi-column PDF, tables and figures rather than flattening them, which is
    the reason this estate forbids a `pdftotext` fallback for anything it will later
    quote: a fallback that silently produces worse text is indistinguishable from one
    that produced good text.
    """

    def __init__(self) -> None:
        cap = capability()
        if not cap.available:
            raise DocumentIntelligenceUnavailable(cap)
        self._capability = cap
        self._converter: Any | None = None

    @property
    def capability(self) -> DocumentIntelligence:
        """The capability record this parser was built against."""
        return self._capability

    @property
    def supported_extensions(self) -> set[str]:
        return set(self._capability.extensions)

    def _build_converter(self) -> Any:
        """Construct the converter once, enforcing offline mode and US-origin OCR policy.

        Deferred rather than built in `__init__` because loading the layout model costs
        seconds and a caller that only asks `supported_extensions` should pay nothing.
        """
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption

        arts = self._capability.artifacts
        opts = PdfPipelineOptions(artifacts_path=str(arts)) if arts is not None else PdfPipelineOptions()
        opts.enable_remote_services = False
        _strip_rapidocr_default(opts)
        return DocumentConverter(
            format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)}
        )

    def converter(self) -> Any:
        """The configured `DocumentConverter`, for callers that need the document object.

        Text is not always the deliverable. A sealing pass needs page count, table count
        and heading labels off `result.document` to make its structural claim, and
        `ParseResult` deliberately does not carry those.

        This is an escape hatch, not a licence to build your own: the invariant this
        module enforces is that ONE place CONFIGURES docling, pinning staged artifacts
        and refusing remote services. Construct your own `DocumentConverter` and you get
        neither, which is how a supposedly air-gapped host reaches HuggingFace on its
        first PDF. Take the converter from here and the configuration comes with it.
        """
        if self._converter is None:
            self._converter = self._build_converter()
        return self._converter

    async def parse(self, path: Path) -> ParseResult:
        """Extract a document to markdown.

        Args:
            path: Path to the document file.

        Returns:
            ParseResult with markdown text and provenance metadata. The metadata names
            the parser and the docling version, because a seal that cannot say which
            extractor produced its text cannot be re-verified later.

        Raises:
            DocumentIntelligenceUnavailable: the pack is not installed.
            ValueError: docling does not read this extension. The message names the
                alternate parser when one exists, so the caller is never told only
                that something failed.
        """
        suffix = path.suffix.lower()
        if suffix not in self._capability.extensions:
            alt = ALTERNATE_PARSERS.get(suffix)
            hint = f" Use {alt} for this format." if alt else " No parser in this estate reads it."
            raise ValueError(f"docling {self._capability.version} does not read {suffix!r}.{hint}")

        if self._converter is None:
            self._converter = self._build_converter()

        def _convert_sync() -> tuple[str, int]:
            result = self._converter.convert(str(path))
            markdown = result.document.export_to_markdown()
            page_count = len(getattr(result.document, "pages", ()) or ())
            return markdown, page_count

        text, pages = await asyncio.to_thread(_convert_sync)

        return ParseResult(
            text=text,
            metadata={
                "source_path": str(path),
                "format": suffix.lstrip("."),
                "parser": "docling",
                "parser_version": self._capability.version,
                "artifacts_staged": self._capability.artifacts is not None,
                "offline_enforced": self._capability.offline_enforced,
            },
            pages=pages,
        )
