"""Font resolution and glyph verification for multi-language PDF translation."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import fitz

PACKAGE_FONTS_DIR = Path(__file__).resolve().parent.parent / "fonts"

LANGUAGE_TEST_SAMPLES: Dict[str, str] = {
    "mn": "ӨөҮү АаБбВвГгДдЕеЁёЖжЗзИиЙйКкЛлМмНнОоПпРрСсТтУуФфХхЦцЧчШшЩщЪъЫыЬьЭэЮюЯя",
    "kk": "ӘәҒғҚқҢңӨөҰұҮүҺһІі",
    "uz": "OʻoʻGʻgʻShshChch",
    "uz_cyrl": "ҒғҚқЎўҲҳ",
    "tr": "ÇçĞğİıÖöŞşÜü",
    "vi": "ĂăÂâĐđÊêÔôƠơƯưàảãáạ",
    "de": "ÄäÖöÜüß",
    "fr": "ÀÂÆÇÉÈÊËÎÏÔŒÙÛÜŸàâæçéèêëîïôœùûüÿ",
    "es": "ÁÉÍÑÓÚÜáéíñóúü¿¡",
    "ru": "АаБбВвЁёЙйЪъЫыЬьЭэЮюЯя",
    "uk": "ҐґЄєІіЇї",
}

SYSTEM_FONT_CANDIDATES: List[Tuple[str, str]] = [
    # macOS Arial / Supplemental
    ("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
    ("/Library/Fonts/Arial.ttf", "/Library/Fonts/Arial Bold.ttf"),
    # Linux DejaVu / Liberation / Noto
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
    ("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf", "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf"),
]


def resolve_fonts(
    regular_font: Optional[str] = None,
    bold_font: Optional[str] = None,
) -> Tuple[str, str]:
    """Resolve regular and bold TTF/OTF font paths, falling back to bundled or system fonts."""
    if regular_font and os.path.exists(regular_font):
        reg = regular_font
    else:
        bundled_reg = PACKAGE_FONTS_DIR / "Arial-Regular.ttf"
        if bundled_reg.exists():
            reg = str(bundled_reg)
        else:
            reg = next((r for r, _ in SYSTEM_FONT_CANDIDATES if os.path.exists(r)), "")

    if not reg:
        raise FileNotFoundError("No suitable Regular TTF/OTF font found. Provide --font-regular explicitly.")

    if bold_font and os.path.exists(bold_font):
        bld = bold_font
    else:
        bundled_bld = PACKAGE_FONTS_DIR / "Arial-Bold.ttf"
        if bundled_bld.exists() and reg == str(PACKAGE_FONTS_DIR / "Arial-Regular.ttf"):
            bld = str(bundled_bld)
        else:
            bld = next((b for r, b in SYSTEM_FONT_CANDIDATES if r == reg and os.path.exists(b)), reg)

    return reg, bld


def verify_font_glyphs(
    font_path: Optional[str] = None,
    sample_text: Optional[str] = None,
    target_lang: Optional[str] = None,
    output_png: Optional[str] = None,
) -> Dict[str, object]:
    """Verify every character in sample_text (or language preset) has a glyph in the font."""
    reg_font, _ = resolve_fonts(regular_font=font_path)

    if not sample_text:
        lang_key = (target_lang or "").lower().strip()
        sample_text = LANGUAGE_TEST_SAMPLES.get(lang_key, "AaBbCc АаБбВв ӨөҮү OʻoʻGʻgʻ")

    font_obj = fitz.Font(fontfile=reg_font)
    missing_chars: List[str] = []
    seen = set()

    for ch in sample_text:
        if ch.isspace() or ch in seen:
            continue
        seen.add(ch)
        if font_obj.has_glyph(ord(ch)) == 0:
            missing_chars.append(ch)

    preview_saved: Optional[str] = None
    if output_png:
        doc = fitz.open()
        page = doc.new_page(width=640, height=160)
        rect = fitz.Rect(20, 20, 620, 140)
        page.insert_textbox(
            rect,
            sample_text,
            fontsize=16,
            fontname="VerifyFont",
            fontfile=reg_font,
            color=(0, 0, 0),
        )
        page.get_pixmap(dpi=150).save(output_png)
        doc.close()
        preview_saved = output_png

    return {
        "ok": len(missing_chars) == 0,
        "font_path": reg_font,
        "font_name": font_obj.name,
        "checked_unique_chars": len(seen),
        "missing_chars": missing_chars,
        "sample_tested": sample_text,
        "preview_png": preview_saved,
    }
