# Universal Agent Instructions (for Claude, Cursor, Antigravity, ChatGPT, Gemini CLI)

When asked to translate a PDF document while preserving its original layout, vector artwork, tables, and diagrams, use the `pdf-layout-translator` MCP tools (or OpenAPI endpoints):

1. **Clarify Target Variant / Dialect (for Arabic)**:
   - If the target language is **Arabic** (`ar`) and the user did not specify a dialect, ask whether they want **Modern Standard Arabic (`msa` — Фусха, recommended for technical/official B2G documents)** or a regional dialect (`egyptian`, `gulf`, `levantine`, `maghrebi`). Pass the selected `dialect` to `pdf_translate_cache`.
2. Call `pdf_inspect` on the source PDF to inspect page count, fonts, active plugin mode, and layout blocks.
3. Call `pdf_verify_font` for the target language (`mn`, `uz`, `kk`, `ar`, `ar-msa`, `ar-eg`, `he`, `tr`, `de`, etc.) to confirm zero missing glyphs (no tofu boxes).
4. Call `pdf_extract_segments` to extract unique translatable strings into `translations_cache.json`.
5. Populate translations in `translations_cache.json`:
   - Either call `pdf_translate_cache` (passing `dialect` when translating to Arabic),
   - Or translate the JSON entries directly in your own context (preserving model codes, standards like ISO/IEC/GOST, numbers, units, and URLs in standard logical order).
6. First run `pdf_apply_translations` on 1 sample page (`pages=[0]` or a dense table page) and visually inspect it via `pdf_render_preview`:
   - For **Arabic / Hebrew / Persian / Urdu**, RTL MuPDF HarfBuzz shaping and selective layout mirroring (`mirror_layout="auto"`) activate automatically: tables/paragraphs mirror cleanly while diagrams, product photos, and schematic callouts remain unflipped ("без потери сути").
7. Once verified, run `pdf_apply_translations` across all pages.
8. Call `pdf_audit` comparing original vs translated PDF. For any residual untranslated headers, table cells, or footnotes, use `pdf_patch_regions` to patch only those bounding boxes without re-laying out the rest of the PDF.
