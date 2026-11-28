# Fonts Directory

To keep this public repository free of proprietary font binaries (such as Microsoft/Monotype Arial),
no `.ttf` files are committed to Git.

By default, `pdf_layout_mcp.core.fonts.resolve_fonts()` automatically discovers Unicode system fonts
(macOS `/System/Library/Fonts/Supplemental/Arial.ttf`, Linux `DejaVuSans.ttf`, `LiberationSans-Regular.ttf`,
or `NotoSans-Regular.ttf`).

For extended alphabets (Mongolian `ӨөҮү`, Kazakh `ӘәҒғҚқҢңӨөҰұҮүҺһІі`, Uzbek `OʻoʻGʻgʻ`, CJK, Arabic),
you can place open-source **Noto Sans** (SIL OFL) files here or pass `--font-regular` / `--font-bold` explicitly.
