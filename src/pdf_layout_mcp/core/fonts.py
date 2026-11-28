"""Font resolution, RTL detection, and glyph verification for multi-language PDF translation."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import fitz

PACKAGE_FONTS_DIR = Path(__file__).resolve().parent.parent / "fonts"

RTL_LANGUAGE_ALIASES = {
    "ar",
    "ara",
    "arabic",
    "арабский",
    "ar-msa",
    "ar-eg",
    "ar-gulf",
    "ar-levant",
    "ar-maghreb",
    "he",
    "heb",
    "iw",
    "hebrew",
    "иврит",
    "fa",
    "fas",
    "persian",
    "farsi",
    "персидский",
    "ur",
    "urd",
    "urdu",
    "урду",
}

# Unicode ranges: Hebrew (0590-05FF), Arabic + Supplement + Extended (0600-06FF, 0750-077F, 08A0-08FF, FB50-FDFF, FE70-FEFF)
RTL_CHARS_RE = re.compile(r"[\u0590-\u05FF\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]")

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
    "ar": "ابتثجحخدذرزسشصضطظعغفقكلمنهوي ةىأإآؤئ 0123456789 ISO V",
    "ar-msa": "الجهد الاسمي والمواصفات الفنية وفقا لمعيار ISO 9001",
    "ar-eg": "الكابل ده مناسب للاستخدام الصناعي 1000 V",
    "ar-gulf": "المواصفات المعتمدة حسب معيار ISO 9001",
    "ar-levant": "الكابل مصمم للتمديد الأرضي 1000 V",
    "ar-maghreb": "المعايير التقنية للكابلات الكهربائية ISO 9001",
    "he": "אבגדהוזחטיךכלםמןנסעףפץצקרשת מתח נומינלי 1000 V ISO",
    "fa": "ا ب پ ت ث ج چ ح خ د ذ ر ز ژ س ش ص ض ط ظ ع غ ف ق ک گ ل م ن و ه ی 1000 V",
    "ur": "ا ب پ ت ٹ ث ج چ ح خ د ڈ ذ ر ڑ ز ژ س ش ص ض ط ظ ع غ ف ق ک گ ل م ن و ہ ی ے 1000 V",
}

SYSTEM_FONT_CANDIDATES: List[Tuple[str, str]] = [
    # macOS Arial / Tahoma (excellent Latin + Cyrillic + Extended Cyrillic + Arabic + Hebrew support)
    ("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
    ("/System/Library/Fonts/Supplemental/Tahoma.ttf", "/System/Library/Fonts/Supplemental/Tahoma Bold.ttf"),
    ("/Library/Fonts/Arial.ttf", "/Library/Fonts/Arial Bold.ttf"),
    # Linux DejaVu / Liberation / Noto
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf", "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf"),
    ("/usr/share/fonts/truetype/noto/NotoSansArabic-Regular.ttf", "/usr/share/fonts/truetype/noto/NotoSansArabic-Bold.ttf"),
    ("/usr/share/fonts/truetype/noto/NotoSansHebrew-Regular.ttf", "/usr/share/fonts/truetype/noto/NotoSansHebrew-Bold.ttf"),
    ("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
]


def is_rtl_language(lang: Optional[str]) -> bool:
    """Return True if the specified language code or name uses Right-to-Left script."""
    if not lang:
        return False
    norm = lang.strip().lower().replace("_", "-")
    if norm in RTL_LANGUAGE_ALIASES:
        return True
    prefix = norm.split("-", 1)[0]
    return prefix in {"ar", "he", "iw", "fa", "ur"}


def contains_rtl_chars(text: str) -> bool:
    """Return True if text contains Arabic or Hebrew Unicode characters."""
    return bool(text and RTL_CHARS_RE.search(text))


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
        lang_key = (target_lang or "").lower().strip().replace("_", "-")
        sample_text = LANGUAGE_TEST_SAMPLES.get(lang_key)
        if not sample_text and "-" in lang_key:
            sample_text = LANGUAGE_TEST_SAMPLES.get(lang_key.split("-", 1)[0])
        if not sample_text:
            sample_text = "AaBbCc АаБбВв ӨөҮү OʻoʻGʻgʻ العربية עברית"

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
        if contains_rtl_chars(sample_text):
            arch = fitz.Archive(os.path.dirname(reg_font))
            fname = os.path.basename(reg_font)
            css = f'@font-face {{ font-family: VF; src: url("{fname}"); }} * {{ font-family: VF, sans-serif; font-size: 16pt; color: #000000; margin: 0; }}'
            page.insert_htmlbox(rect, f'<p dir="rtl">{sample_text}</p>', css=css, archive=arch, scale_low=0.2)
        else:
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
        "rtl_script": is_rtl_language(target_lang) or contains_rtl_chars(sample_text),
        "checked_unique_chars": len(seen),
        "missing_chars": missing_chars,
        "sample_tested": sample_text,
        "preview_png": preview_saved,
    }
