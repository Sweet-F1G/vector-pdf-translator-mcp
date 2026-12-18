"""Unified CLI entry point for pdf-layout-mcp (MCP server, HTTP bridge, and pipeline commands)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Dict, Optional

from .core.auditor import audit_pdf
from .core.extractor import extract_segments, inspect_pdf
from .core.fonts import verify_font_glyphs
from .core.llm_adapter import translate_cache_file
from .core.renderer import apply_translations, patch_regions
from .server.http_bridge import generate_openapi_spec, run_http_bridge
from .server.mcp_stdio import run_stdio_server


def _load_dotenv(env_path: str = ".env") -> None:
    if not os.path.exists(env_path):
        return
    with open(env_path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val


def build_client_configs(python_executable: Optional[str] = None) -> Dict[str, object]:
    """Generate ready-to-use MCP and OpenAPI configurations for major AI apps."""
    py = python_executable or sys.executable
    mcp_entry = {
        "command": py,
        "args": ["-m", "pdf_layout_mcp", "serve-mcp"],
        "env": {
            "PDF_TRANSLATE_PROVIDER": "gemini",
            "GEMINI_API_KEY": "${GEMINI_API_KEY}",
        },
    }
    return {
        "antigravity_mcp_config": {"mcpServers": {"pdf-layout-translator": mcp_entry}},
        "claude_desktop_config": {"mcpServers": {"pdf-layout-translator": mcp_entry}},
        "cursor_mcp_json": {"mcpServers": {"pdf-layout-translator": mcp_entry}},
        "gemini_cli_settings": {"mcpServers": {"pdf-layout-translator": mcp_entry}},
        "openapi_schema": generate_openapi_spec(),
    }


def _print_json(obj: object) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def main(argv: Optional[list[str]] = None) -> int:
    _load_dotenv()

    parser = argparse.ArgumentParser(
        prog="pdf-layout-mcp",
        description="Local AI-agent add-on (MCP + OpenAPI + CLI) for layout-preserving PDF translation.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # 1. MCP stdio server
    sub.add_parser("serve-mcp", help="Run MCP JSON-RPC 2.0 server over stdio.")

    # 2. HTTP / OpenAPI server + Web Studio UI
    p_http = sub.add_parser("serve-http", help="Run local HTTP/OpenAPI server + Web Studio UI.")
    p_http.add_argument("--host", default="127.0.0.1")
    p_http.add_argument("--port", type=int, default=8765)
    p_http.add_argument("--open", action="store_true", help="Open Web Studio in the default browser.")

    p_ui = sub.add_parser("serve-ui", help="Launch the browser Web Studio UI (with OpenAPI bridge).")
    p_ui.add_argument("--host", default="127.0.0.1")
    p_ui.add_argument("--port", type=int, default=8765)
    p_ui.add_argument("--open", action="store_true", help="Open Web Studio in the default browser.")

    # 3. Inspect
    p_insp = sub.add_parser("inspect", help="Inspect PDF fonts, dimensions, and sample blocks.")
    p_insp.add_argument("pdf_path")
    p_insp.add_argument("--sample-pages", type=int, default=2)

    # 4. Verify font
    p_font = sub.add_parser("verify-font", help="Verify target language glyph support in font.")
    p_font.add_argument("--font", default=None)
    p_font.add_argument("--sample", default=None)
    p_font.add_argument("--lang", default=None)
    p_font.add_argument("--output-png", default=None)

    # 5. Extract
    p_ext = sub.add_parser("extract", help="Extract unique translatable strings to JSON cache.")
    p_ext.add_argument("pdf_path")
    p_ext.add_argument("-o", "--output", default="translations_cache.json")
    p_ext.add_argument("--pages", type=int, nargs="*", default=None)

    # 6. Translate cache via LLM adapter
    p_tr = sub.add_parser("translate-cache", help="Translate empty cache entries via LLM API.")
    p_tr.add_argument("cache_path")
    p_tr.add_argument("--src", required=True, help="Source language (e.g. English, Russian)")
    p_tr.add_argument("--tgt", required=True, help="Target language (e.g. Arabic, Hebrew, Uzbek, Mongolian)")
    p_tr.add_argument("--dialect", default=None, help="Optional Arabic dialect (msa, egyptian, gulf, levantine, maghrebi)")
    p_tr.add_argument("--provider", default=None, choices=["kimi", "moonshot", "gemini", "openai", "openrouter", "ollama", "manual"])
    p_tr.add_argument("--model", default=None)
    p_tr.add_argument("--glossary", default=None, help="Optional JSON file mapping source->target terms")
    p_tr.add_argument("--batch-size", type=int, default=25)

    # 7. Apply translations
    p_app = sub.add_parser("apply", help="Apply translated cache to PDF preserving layout and graphics.")
    p_app.add_argument("input_pdf")
    p_app.add_argument("-o", "--output", required=True)
    p_app.add_argument("-c", "--cache", required=True)
    p_app.add_argument("--tgt", default=None, help="Optional target language hint (auto-enables RTL for ar/he/fa/ur)")
    p_app.add_argument("--rtl", action="store_true", default=None, help="Force RTL HarfBuzz rendering mode")
    p_app.add_argument("--mirror-layout", default="auto", choices=["auto", "page", "none"], help="RTL selective mirroring mode")
    p_app.add_argument("--font-regular", default=None)
    p_app.add_argument("--font-bold", default=None)
    p_app.add_argument("--min-font-size", type=float, default=4.5)
    p_app.add_argument("--pages", type=int, nargs="*", default=None)

    # 8. End-to-end translate
    p_full = sub.add_parser("translate", help="Full pipeline: extract -> LLM translate -> apply -> audit.")
    p_full.add_argument("input_pdf")
    p_full.add_argument("-o", "--output", required=True)
    p_full.add_argument("--src", required=True)
    p_full.add_argument("--tgt", required=True)
    p_full.add_argument("--dialect", default=None, help="Optional Arabic dialect (msa, egyptian, gulf, levantine, maghrebi)")
    p_full.add_argument("--mirror-layout", default="auto", choices=["auto", "page", "none"], help="RTL selective mirroring mode")
    p_full.add_argument("--cache", default="translations_cache.json")
    p_full.add_argument("--provider", default=None, choices=["kimi", "moonshot", "gemini", "openai", "openrouter", "ollama"])
    p_full.add_argument("--model", default=None)
    p_full.add_argument("--glossary", default=None)
    p_full.add_argument("--font-regular", default=None)
    p_full.add_argument("--font-bold", default=None)
    p_full.add_argument("--pages", type=int, nargs="*", default=None)

    # 9. Audit
    p_aud = sub.add_parser("audit", help="Audit translated PDF for residual source-language lines.")
    p_aud.add_argument("original_pdf")
    p_aud.add_argument("translated_pdf")
    p_aud.add_argument("-r", "--report", default="audit_report.json")

    # 10. Patch
    p_pat = sub.add_parser("patch", help="Surgically patch specific bounding boxes from JSON file.")
    p_pat.add_argument("pdf_path")
    p_pat.add_argument("--patches", required=True)
    p_pat.add_argument("--font-regular", default=None)
    p_pat.add_argument("--font-bold", default=None)

    # 11. Config generator
    sub.add_parser("configs", help="Print ready-to-paste MCP/OpenAPI configs for AI apps.")

    args = parser.parse_args(argv)

    if args.command == "serve-mcp":
        run_stdio_server()
        return 0

    if args.command in ("serve-http", "serve-ui"):
        run_http_bridge(host=args.host, port=args.port, open_browser=bool(getattr(args, "open", False)))
        return 0

    if args.command == "inspect":
        _print_json(inspect_pdf(args.pdf_path, sample_pages=args.sample_pages))
        return 0

    if args.command == "verify-font":
        res = verify_font_glyphs(
            font_path=args.font,
            sample_text=args.sample,
            target_lang=args.lang,
            output_png=args.output_png,
        )
        _print_json(res)
        return 0 if res["ok"] else 1

    if args.command == "extract":
        _print_json(extract_segments(args.pdf_path, args.output, pages=args.pages))
        return 0

    if args.command == "translate-cache":
        glossary = None
        if args.glossary:
            with open(args.glossary, "r", encoding="utf-8") as gf:
                glossary = json.load(gf)
        _print_json(
            translate_cache_file(
                cache_path=args.cache_path,
                source_lang=args.src,
                target_lang=args.tgt,
                provider=args.provider,
                model=args.model,
                glossary=glossary,
                dialect=args.dialect,
                batch_size=args.batch_size,
            )
        )
        return 0

    if args.command == "apply":
        _print_json(
            apply_translations(
                input_pdf=args.input_pdf,
                output_pdf=args.output,
                cache_path=args.cache,
                regular_font=args.font_regular,
                bold_font=args.font_bold,
                min_fontsize=args.min_font_size,
                pages=args.pages,
                rtl=args.rtl,
                mirror_layout=args.mirror_layout,
                target_lang=args.tgt,
            )
        )
        return 0

    if args.command == "translate":
        glossary = None
        if args.glossary:
            with open(args.glossary, "r", encoding="utf-8") as gf:
                glossary = json.load(gf)
        ext_res = extract_segments(args.input_pdf, args.cache, pages=args.pages)
        tr_res = translate_cache_file(
            cache_path=args.cache,
            source_lang=args.src,
            target_lang=args.tgt,
            provider=args.provider,
            model=args.model,
            glossary=glossary,
            dialect=args.dialect,
        )
        app_res = apply_translations(
            input_pdf=args.input_pdf,
            output_pdf=args.output,
            cache_path=args.cache,
            regular_font=args.font_regular,
            bold_font=args.font_bold,
            pages=args.pages,
            mirror_layout=args.mirror_layout,
            target_lang=args.tgt,
        )
        aud_res = audit_pdf(args.input_pdf, args.output)
        _print_json({
            "extract": ext_res,
            "translate": tr_res,
            "apply": app_res,
            "audit": {
                "total_residual_lines": aud_res["total_residual_lines"],
                "pages_with_residual_text": aud_res["pages_with_residual_text"],
            },
        })
        return 0

    if args.command == "audit":
        _print_json(audit_pdf(args.original_pdf, args.translated_pdf, output_report_path=args.report))
        return 0

    if args.command == "patch":
        with open(args.patches, "r", encoding="utf-8") as pf:
            patches = json.load(pf)
        _print_json(patch_regions(args.pdf_path, patches, regular_font=args.font_regular, bold_font=args.font_bold))
        return 0

    if args.command == "configs":
        _print_json(build_client_configs())
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
