"""Unified tool schemas and execution handlers shared across MCP stdio, HTTP/OpenAPI, and CLI."""

from __future__ import annotations

from typing import Any, Callable, Dict, List

from ..core.auditor import audit_pdf
from ..core.extractor import extract_segments, inspect_pdf
from ..core.fonts import verify_font_glyphs
from ..core.llm_adapter import translate_cache_file
from ..core.renderer import apply_translations, patch_regions, render_preview

ToolHandler = Callable[[Dict[str, Any]], Dict[str, Any]]

TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "name": "pdf_inspect",
        "description": "Inspect PDF page count, embedded fonts, page dimensions, active plugin mode, and sample text blocks with bounding boxes.",
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "pdf_path": {"type": "string", "description": "Absolute path to the source PDF file."},
                "sample_pages": {"type": "integer", "default": 2, "description": "Number of pages to sample."},
            },
            "required": ["pdf_path"],
        },
    },
    {
        "name": "pdf_verify_font",
        "description": "Verify that a font supports every character/glyph needed for the target language (supports Latin, Cyrillic, Mongolian, Kazakh, Uzbek, Arabic dialects, Hebrew, Persian, etc.).",
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "font_path": {"type": "string", "description": "Optional path to TTF/OTF font; defaults to system Unicode font."},
                "sample_text": {"type": "string", "description": "Sample characters to verify."},
                "target_lang": {
                    "type": "string",
                    "description": "Language code preset (mn, uz, kk, ar, ar-msa, ar-eg, ar-gulf, ar-levant, ar-maghreb, he, fa, ur, tr, vi, de, fr, es, ru, uk).",
                },
                "output_png": {"type": "string", "description": "Optional path to save visual PNG glyph preview."},
            },
        },
    },
    {
        "name": "pdf_extract_segments",
        "description": "Extract unique translatable text blocks/lines from a PDF into a persistent JSON cache, protecting numbers, formulas, standards, and URLs.",
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "pdf_path": {"type": "string", "description": "Absolute path to the source PDF."},
                "output_cache_path": {"type": "string", "description": "Path to write/update translations_cache.json."},
                "pages": {"type": "array", "items": {"type": "integer"}, "description": "Optional 0-indexed page numbers to extract."},
                "extra_protected_patterns": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional regex strings for domain codes that must never be translated.",
                },
            },
            "required": ["pdf_path", "output_cache_path"],
        },
    },
    {
        "name": "pdf_translate_cache",
        "description": (
            "Translate pending empty keys inside translations_cache.json using Kimi/Moonshot, Gemini, OpenAI/OpenRouter, or local Ollama API. "
            "For Arabic, pass `dialect` (msa/egyptian/gulf/levantine/maghrebi); if unspecified by the user, clarify dialect preference or default to `msa`."
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "cache_path": {"type": "string", "description": "Path to translations_cache.json."},
                "source_lang": {"type": "string", "description": "Source language name or code (e.g. 'Russian', 'English')."},
                "target_lang": {"type": "string", "description": "Target language name or code (e.g. 'Arabic', 'Hebrew', 'Mongolian', 'Uzbek')."},
                "dialect": {
                    "type": "string",
                    "description": "Optional Arabic dialect: msa (Modern Standard Arabic, default for technical docs), egyptian, gulf, levantine, maghrebi.",
                },
                "provider": {"type": "string", "enum": ["kimi", "moonshot", "gemini", "openai", "openrouter", "ollama", "manual"]},
                "model": {"type": "string", "description": "Optional model override."},
                "glossary": {"type": "object", "additionalProperties": {"type": "string"}, "description": "Mandatory terminology map."},
                "protected_terms": {"type": "array", "items": {"type": "string"}, "description": "Tokens that must stay verbatim."},
                "batch_size": {"type": "integer", "default": 25},
            },
            "required": ["cache_path", "source_lang", "target_lang"],
        },
    },
    {
        "name": "pdf_apply_translations",
        "description": (
            "Redact source text without touching raster images or diagrams, and insert translated text in-place. "
            "Automatically enables MuPDF HarfBuzz RTL/BiDi shaping (`insert_htmlbox`) and selective horizontal mirroring (`mirror_layout='auto'`) for Arabic/Hebrew while keeping CAD schematics/images unmirrored."
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "input_pdf": {"type": "string", "description": "Path to source PDF."},
                "output_pdf": {"type": "string", "description": "Path to write translated PDF."},
                "cache_path": {"type": "string", "description": "Path to populated translations_cache.json."},
                "target_lang": {"type": "string", "description": "Optional target language hint (auto-enables RTL for ar/he/fa/ur)."},
                "rtl": {"type": "boolean", "description": "Explicitly force RTL shaping on/off (default: auto-detected from target_lang or cache text)."},
                "mirror_layout": {
                    "type": "string",
                    "enum": ["auto", "page", "none"],
                    "default": "auto",
                    "description": "RTL layout mirroring: 'auto' mirrors non-diagram tables/text while preserving schemas/images; 'page' mirrors all non-protected blocks; 'none' keeps LTR coordinates.",
                },
                "regular_font": {"type": "string", "description": "Optional regular TTF/OTF font path."},
                "bold_font": {"type": "string", "description": "Optional bold TTF/OTF font path."},
                "min_fontsize": {"type": "number", "default": 4.5},
                "pages": {"type": "array", "items": {"type": "integer"}, "description": "Optional 0-indexed pages to process (e.g. [0] for single-page test)."},
            },
            "required": ["input_pdf", "output_pdf", "cache_path"],
        },
    },
    {
        "name": "pdf_audit",
        "description": "Audit a translated PDF against the original PDF to detect any residual untranslated source-language lines and their bounding boxes.",
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "original_pdf": {"type": "string"},
                "translated_pdf": {"type": "string"},
                "output_report_path": {"type": "string"},
                "min_word_len": {"type": "integer", "default": 3},
                "extra_protected_patterns": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["original_pdf", "translated_pdf"],
        },
    },
    {
        "name": "pdf_patch_regions",
        "description": "Surgically redact and replace specific bounding boxes in an already translated PDF without re-laying out the rest of the document (auto-detects RTL/BiDi text).",
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": False,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "pdf_path": {"type": "string", "description": "Target translated PDF to update in place."},
                "patches": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "page_index": {"type": "integer"},
                            "rect": {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4},
                            "text": {"type": "string"},
                            "is_bold": {"type": "boolean", "default": False},
                            "size": {"type": "number", "default": 10.0},
                            "color": {"default": 0},
                            "align": {"type": "integer", "default": 0},
                            "rotate": {"type": "integer", "default": 0},
                            "rtl": {"type": "boolean"},
                        },
                        "required": ["page_index", "rect", "text"],
                    },
                },
                "rtl": {"type": "boolean"},
                "regular_font": {"type": "string"},
                "bold_font": {"type": "string"},
                "min_fontsize": {"type": "number", "default": 4.0},
            },
            "required": ["pdf_path", "patches"],
        },
    },
    {
        "name": "pdf_render_preview",
        "description": "Render selected 0-indexed PDF pages to PNG files so an AI agent or user can visually inspect layout fidelity.",
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "pdf_path": {"type": "string"},
                "pages": {"type": "array", "items": {"type": "integer"}},
                "output_dir": {"type": "string"},
                "dpi": {"type": "integer", "default": 150},
                "prefix": {"type": "string", "default": "preview_page"},
            },
            "required": ["pdf_path", "pages", "output_dir"],
        },
    },
]

_DISPATCH: Dict[str, ToolHandler] = {
    "pdf_inspect": lambda args: inspect_pdf(
        pdf_path=args["pdf_path"],
        sample_pages=int(args.get("sample_pages", 2)),
    ),
    "pdf_verify_font": lambda args: verify_font_glyphs(
        font_path=args.get("font_path"),
        sample_text=args.get("sample_text"),
        target_lang=args.get("target_lang"),
        output_png=args.get("output_png"),
    ),
    "pdf_extract_segments": lambda args: extract_segments(
        pdf_path=args["pdf_path"],
        output_cache_path=args["output_cache_path"],
        pages=args.get("pages"),
        extra_protected_patterns=args.get("extra_protected_patterns"),
    ),
    "pdf_translate_cache": lambda args: translate_cache_file(
        cache_path=args["cache_path"],
        source_lang=args["source_lang"],
        target_lang=args["target_lang"],
        provider=args.get("provider"),
        model=args.get("model"),
        glossary=args.get("glossary"),
        protected_terms=args.get("protected_terms"),
        dialect=args.get("dialect"),
        batch_size=int(args.get("batch_size", 25)),
    ),
    "pdf_apply_translations": lambda args: apply_translations(
        input_pdf=args["input_pdf"],
        output_pdf=args["output_pdf"],
        cache_path=args["cache_path"],
        regular_font=args.get("regular_font"),
        bold_font=args.get("bold_font"),
        min_fontsize=float(args.get("min_fontsize", 4.5)),
        pages=args.get("pages"),
        rtl=args.get("rtl"),
        mirror_layout=str(args.get("mirror_layout", "auto")),
        target_lang=args.get("target_lang"),
    ),
    "pdf_audit": lambda args: audit_pdf(
        original_pdf=args["original_pdf"],
        translated_pdf=args["translated_pdf"],
        output_report_path=args.get("output_report_path"),
        min_word_len=int(args.get("min_word_len", 3)),
        extra_protected_patterns=args.get("extra_protected_patterns"),
    ),
    "pdf_patch_regions": lambda args: patch_regions(
        pdf_path=args["pdf_path"],
        patches=args["patches"],
        regular_font=args.get("regular_font"),
        bold_font=args.get("bold_font"),
        min_fontsize=float(args.get("min_fontsize", 4.0)),
        rtl=args.get("rtl"),
    ),
    "pdf_render_preview": lambda args: render_preview(
        pdf_path=args["pdf_path"],
        pages=args["pages"],
        output_dir=args["output_dir"],
        dpi=int(args.get("dpi", 150)),
        prefix=args.get("prefix", "preview_page"),
    ),
}


def call_tool(name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """Execute a registered PDF tool by name."""
    if name not in _DISPATCH:
        raise KeyError(f"Unknown tool: {name}")
    return _DISPATCH[name](arguments or {})
