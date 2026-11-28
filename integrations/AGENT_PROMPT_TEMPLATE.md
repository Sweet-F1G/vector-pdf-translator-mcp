# Universal Agent Instructions (for Claude, Cursor, Antigravity, ChatGPT, Gemini CLI)

When asked to translate a PDF document while preserving its original layout, vector artwork, tables, and diagrams, use the `pdf-layout-translator` MCP tools (or OpenAPI endpoints):

1. Call `pdf_inspect` on the source PDF to inspect page count, fonts, and layout blocks.
2. Call `pdf_verify_font` for the target language (`mn`, `uz`, `kk`, `tr`, `de`, etc.) to confirm zero missing glyphs (no tofu boxes).
3. Call `pdf_extract_segments` to extract unique translatable strings into `translations_cache.json`.
4. Populate translations in `translations_cache.json`:
   - Either call `pdf_translate_cache` (if an LLM API provider is configured in `.env`),
   - Or translate the JSON entries directly in your own context (preserving model codes, standards like ISO/IEC/GOST, numbers, units, and URLs).
5. First run `pdf_apply_translations` on 1 sample page (`pages=[0]` or a dense table page) and visually inspect it via `pdf_render_preview`.
6. Once verified, run `pdf_apply_translations` across all pages.
7. Call `pdf_audit` comparing original vs translated PDF. For any residual untranslated headers, table cells, or footnotes, use `pdf_patch_regions` to patch only those bounding boxes without re-laying out the rest of the PDF.
