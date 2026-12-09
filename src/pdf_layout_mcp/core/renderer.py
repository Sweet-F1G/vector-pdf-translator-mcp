"""Layout-preserving PDF redaction, RTL/BiDi shaping, selective mirroring, surgical patching, and PNG previews."""

from __future__ import annotations

import html
import json
import os
import re
import shutil
from typing import Dict, List, Optional, Sequence, Tuple, Union

import fitz

from .extractor import block_has_horizontal_columns
from .fonts import contains_rtl_chars, is_rtl_language, resolve_fonts


def int_to_rgb(val: Union[int, Tuple[float, ...], List[float]]) -> Tuple[float, float, float]:
    """Convert a PyMuPDF integer RGB color or float sequence to an (r, g, b) tuple in [0, 1]."""
    if isinstance(val, (tuple, list)):
        if len(val) >= 3:
            r, g, b = float(val[0]), float(val[1]), float(val[2])
            if max(r, g, b) > 1.0:
                return (r / 255.0, g / 255.0, b / 255.0)
            return (r, g, b)
        return (0.0, 0.0, 0.0)
    r = ((int(val) >> 16) & 255) / 255.0
    g = ((int(val) >> 8) & 255) / 255.0
    b = (int(val) & 255) / 255.0
    return (r, g, b)


def _line_dir_to_rotation(line_dir: Optional[Sequence[float]]) -> int:
    """Map PyMuPDF line direction vector (cos, sin) to nearest 90-degree rotation."""
    if not line_dir or len(line_dir) < 2:
        return 0
    dx, dy = float(line_dir[0]), float(line_dir[1])
    if abs(dx) >= abs(dy):
        return 0 if dx >= 0 else 180
    return 90 if dy < 0 else 270


def _is_full_page_bg(rect: fitz.Rect, page_w: float, page_h: float) -> bool:
    if rect.width > 0.9 * page_w and rect.height > 0.9 * page_h:
        return True
    # Also treat single full-height half-page covers on 2-up landscape spreads as background layers
    if page_w > page_h * 1.15 and rect.width > 0.45 * page_w and rect.height > 0.9 * page_h:
        return True
    return False


def _is_top_banner_bg(rect: fitz.Rect, page_w: float, page_h: float) -> bool:
    """Return True for decorative raster header strips running behind page titles."""
    return rect.y0 <= 5.0 and rect.y1 <= 0.13 * page_h and rect.width > 0.08 * page_w


def _is_pale_watermark_drawing(drawing: Dict[str, object]) -> bool:
    """Return True for faint unstroked watermark washes that should not block table mirroring."""
    fill = drawing.get("fill")
    color = drawing.get("color")
    fill_opacity = drawing.get("fill_opacity")
    if fill_opacity is not None and float(fill_opacity) < 0.35:
        return True
    if color is None and isinstance(fill, (tuple, list)) and len(fill) >= 3:
        if min(float(fill[0]), float(fill[1]), float(fill[2])) >= 0.85:
            return True
    return False


def _is_orthogonal_drawing(drawing: Dict[str, object]) -> bool:
    """Return True if drawing consists solely of axis-aligned rectangles or vertical/horizontal lines."""
    items = drawing.get("items") or []
    if not items:
        return False
    for item in items:  # type: ignore[attr-defined]
        kind = item[0]
        if kind == "re":
            continue
        if kind == "l" and len(item) >= 3:
            p1, p2 = item[1], item[2]
            if abs(p2.x - p1.x) > 2.0 and abs(p2.y - p1.y) > 2.0:
                return False
            continue
        return False
    return True


def _is_narrow_shaded_box(rect: fitz.Rect, page_w: float, page_h: float) -> bool:
    """Return True for asymmetric shaded xref=0 boxes (e.g. half-column table headers) that cannot mirror."""
    if _is_full_page_bg(rect, page_w, page_h) or _is_top_banner_bg(rect, page_w, page_h):
        return False
    half_w = page_w / 2.0 if page_w > page_h * 1.15 else page_w
    return rect.height >= 12.0 and rect.width < 0.60 * half_w


def _collect_wide_bg_bars(page: fitz.Page) -> List[fitz.Rect]:
    """Collect wide xref=0 color bars so text inside them mirrors symmetrically within the bar bounds."""
    page_w, page_h = page.rect.width, page.rect.height
    half_w = page_w / 2.0 if page_w > page_h * 1.15 else page_w
    bars: List[fitz.Rect] = []
    for img in page.get_image_info(xrefs=True):
        if int(img.get("xref", 0) or 0) > 0:
            continue
        bbox = fitz.Rect(img["bbox"])
        if _is_full_page_bg(bbox, page_w, page_h) or _is_top_banner_bg(bbox, page_w, page_h):
            continue
        if bbox.height >= 12.0 and bbox.width >= 0.60 * half_w:
            bars.append(bbox)
    return bars


def _analyze_page_graphics(page: fitz.Page) -> Tuple[List[fitz.Rect], List[Dict[str, object]]]:
    """Separate protected graphic/diagram zones from mirror-safe orthogonal table/banner drawings."""
    page_w, page_h = page.rect.width, page.rect.height
    protected_zones: List[fitz.Rect] = []
    candidate_orthogonals: List[Dict[str, object]] = []

    for img in page.get_image_info(xrefs=True):
        bbox = fitz.Rect(img["bbox"])
        if int(img.get("xref", 0) or 0) <= 0:
            if _is_narrow_shaded_box(bbox, page_w, page_h):
                protected_zones.append(bbox)
            continue
        if _is_full_page_bg(bbox, page_w, page_h) or _is_top_banner_bg(bbox, page_w, page_h):
            continue
        protected_zones.append(bbox)

    for drawing in page.get_drawings():
        rect = fitz.Rect(drawing["rect"])
        if _is_full_page_bg(rect, page_w, page_h) or _is_pale_watermark_drawing(drawing):
            continue
        if _is_orthogonal_drawing(drawing):
            candidate_orthogonals.append(drawing)
        else:
            protected_zones.append(rect)

    # Expand protected zones across connected orthogonal diagram primitives (e.g. pointer stems + boxes)
    # while skipping page-wide header/footer bars so symmetric page chrome still mirrors cleanly.
    remaining = list(candidate_orthogonals)
    changed = True
    while changed and remaining:
        changed = False
        next_remaining: List[Dict[str, object]] = []
        for d in remaining:
            r = fitz.Rect(d["rect"])
            is_wide_bar = r.width > 0.45 * page_w
            if not is_wide_bar and any(r.intersects(pz + (-3.0, -3.0, 3.0, 3.0)) for pz in protected_zones):
                protected_zones.append(r)
                changed = True
            else:
                next_remaining.append(d)
        remaining = next_remaining

    return protected_zones, remaining


def _mirror_bounds_for_rect(rect: fitz.Rect, page_w: float, page_h: float) -> Tuple[float, float]:
    """Mirror within each half-page independently when the PDF is a two-page landscape spread."""
    if page_w > page_h * 1.15:
        half = page_w / 2.0
        if rect.x1 <= half + 4.0:
            return (0.0, half)
        if rect.x0 >= half - 4.0:
            return (half, page_w)
    return (0.0, page_w)


def _mirror_rect_x(
    rect: fitz.Rect,
    page_width: float,
    page_height: float = 0.0,
    bars: Sequence[fitz.Rect] = (),
) -> fitz.Rect:
    y_mid = (rect.y0 + rect.y1) / 2.0
    for bar in bars:
        if bar.y0 - 2.0 <= y_mid <= bar.y1 + 2.0 and rect.x0 >= bar.x0 - 2.0 and rect.x1 <= bar.x1 + 2.0:
            return fitz.Rect(bar.x0 + bar.x1 - rect.x1, rect.y0, bar.x0 + bar.x1 - rect.x0, rect.y1)
    x_min, x_max = _mirror_bounds_for_rect(rect, page_width, page_height)
    return fitz.Rect(x_min + x_max - rect.x1, rect.y0, x_min + x_max - rect.x0, rect.y1)


def _is_near_protected_zone(rect: fitz.Rect, protected_zones: Sequence[fitz.Rect], margin: float = 6.0) -> bool:
    expanded = fitz.Rect(rect.x0 - margin, rect.y0 - margin, rect.x1 + margin, rect.y1 + margin)
    return any(expanded.intersects(pz) for pz in protected_zones)


def _redraw_mirrored_drawings(
    page: fitz.Page,
    drawings: Sequence[Dict[str, object]],
    page_width: float,
    page_height: float,
) -> None:
    """Redraw orthogonal vector lines and rectangles mirrored horizontally within page bounds."""
    shape = page.new_shape()
    for d in drawings:
        d_rect = fitz.Rect(d["rect"])
        x_min, x_max = _mirror_bounds_for_rect(d_rect, page_width, page_height)
        for item in d.get("items") or []:  # type: ignore[attr-defined]
            kind = item[0]
            if kind == "re":
                r = fitz.Rect(item[1])
                shape.draw_rect(fitz.Rect(x_min + x_max - r.x1, r.y0, x_min + x_max - r.x0, r.y1))
            elif kind == "l":
                p1, p2 = item[1], item[2]
                shape.draw_line(
                    fitz.Point(x_min + x_max - p1.x, p1.y),
                    fitz.Point(x_min + x_max - p2.x, p2.y),
                )
        shape.finish(
            color=d.get("color"),  # type: ignore[arg-type]
            fill=d.get("fill"),  # type: ignore[arg-type]
            width=float(d.get("width") or 1.0),  # type: ignore[arg-type]
            fill_opacity=float(d.get("fill_opacity") or 1.0),  # type: ignore[arg-type]
            stroke_opacity=float(d.get("stroke_opacity") or 1.0),  # type: ignore[arg-type]
        )
    shape.commit()


_PHONE_RE = re.compile(r"(\+\d[\d\s\-]{5,}\d)")


def _format_rtl_paragraph(line: str) -> str:
    if not contains_rtl_chars(line):
        return f'<p dir="ltr" style="text-align: right;">{html.escape(line)}</p>'
    return (
        '<p dir="rtl">'
        + _PHONE_RE.sub(r'<span dir="ltr" style="direction: ltr; unicode-bidi: isolate;">\1</span>', html.escape(line))
        + "</p>"
    )


def _insert_rtl_htmlbox(
    page: fitz.Page,
    rect: fitz.Rect,
    text: str,
    fontsize: float,
    fontfile: str,
    color: Tuple[float, float, float],
    min_fontsize: float = 4.5,
    rotate: int = 0,
    archive_cache: Optional[Dict[str, fitz.Archive]] = None,
) -> float:
    """Render Arabic/Hebrew RTL text cleanly via MuPDF HarfBuzz shaper (`insert_htmlbox` + `dir='rtl'`)."""
    font_dir = os.path.dirname(os.path.abspath(fontfile))
    font_name = os.path.basename(fontfile)
    if archive_cache is not None:
        archive = archive_cache.setdefault(font_dir, fitz.Archive(font_dir))
    else:
        archive = fitz.Archive(font_dir)

    r_i, g_i, b_i = (int(round(c * 255)) for c in color)
    paragraphs = "".join(_format_rtl_paragraph(line) for line in (text.splitlines() or [text]))
    tight_single_line = ("\n" not in text) and (rect.height <= fontsize * 1.8)
    line_height = 1.02 if tight_single_line else 1.15
    eff_min = min(min_fontsize, 3.5) if tight_single_line else min_fontsize
    css = (
        f'@font-face {{ font-family: "TargetFont"; src: url("{font_name}"); }} '
        f'* {{ font-family: "TargetFont", sans-serif; font-size: {fontsize:.2f}pt; '
        f'color: rgb({r_i}, {g_i}, {b_i}); margin: 0; padding: 0; line-height: {line_height}; }}'
    )
    scale_low = max(0.15, min(1.0, eff_min / max(fontsize, 1.0)))
    spare, scale = page.insert_htmlbox(
        rect,
        paragraphs,
        css=css,
        scale_low=scale_low,
        archive=archive,
        rotate=rotate,
    )
    if spare < 0:
        if tight_single_line:
            expanded = fitz.Rect(rect.x0 - 4.0, rect.y0 - 0.5, rect.x1 + 4.0, rect.y1 + 0.5)
        else:
            expanded = fitz.Rect(rect.x0 - 3.0, rect.y0 - 2.0, rect.x1 + 3.0, rect.y1 + 6.0)
        _, scale = page.insert_htmlbox(
            expanded,
            paragraphs,
            css=css,
            scale_low=scale_low,
            archive=archive,
            rotate=rotate,
        )
    return round(fontsize * max(scale, scale_low), 2)


def _insert_ltr_textbox(
    page: fitz.Page,
    rect: fitz.Rect,
    text: str,
    fontsize: float,
    fontname: str,
    fontfile: str,
    color: Tuple[float, float, float],
    align: int = 0,
    min_fontsize: float = 4.5,
    rotate: int = 0,
) -> float:
    """Render LTR text inside rect with dynamic step-down auto-shrink."""
    tight_single_line = ("\n" not in text) and (rect.height <= fontsize * 1.8)
    eff_min = min(min_fontsize, 3.5) if tight_single_line else min_fontsize
    fs = float(fontsize)

    if tight_single_line and rotate in {0, 180}:
        try:
            font_obj = fitz.Font(fontfile=fontfile)
            avail_w = max(rect.width, 1.0)
            while fs > eff_min and font_obj.text_length(text, fontsize=fs) > avail_w:
                fs -= 0.4
        except Exception:
            pass

    while fs >= eff_min:
        rc = page.insert_textbox(
            rect,
            text,
            fontsize=fs,
            fontname=fontname,
            fontfile=fontfile,
            color=color,
            align=align,
            rotate=rotate,
        )
        if rc >= 0:
            return fs
        fs -= 0.5

    if tight_single_line:
        expanded = fitz.Rect(rect.x0 - 2.0, rect.y0 - 0.5, rect.x1 + 5.0, rect.y1 + 0.5)
    else:
        expanded = fitz.Rect(rect.x0 - 1.0, rect.y0 - 1.0, rect.x1 + 6.0, rect.y1 + 4.0)
    page.insert_textbox(
        expanded,
        text,
        fontsize=eff_min,
        fontname=fontname,
        fontfile=fontfile,
        color=color,
        align=align,
        rotate=rotate,
    )
    return eff_min


def _should_use_rtl(rtl_flag: Optional[bool], texts: Sequence[str], target_lang: Optional[str] = None) -> bool:
    if rtl_flag is not None:
        return bool(rtl_flag)
    if is_rtl_language(target_lang):
        return True
    return any(contains_rtl_chars(t) for t in texts)


def apply_translations(
    input_pdf: str,
    output_pdf: str,
    cache_path: str,
    regular_font: Optional[str] = None,
    bold_font: Optional[str] = None,
    min_fontsize: float = 4.5,
    pages: Optional[Sequence[int]] = None,
    rtl: Optional[bool] = None,
    mirror_layout: str = "auto",
    target_lang: Optional[str] = None,
) -> Dict[str, object]:
    """Redact source text, optionally mirror safe non-diagram layout for RTL, and insert translations."""
    if not os.path.exists(input_pdf):
        raise FileNotFoundError(f"Input PDF not found: {input_pdf}")
    if not os.path.exists(cache_path):
        raise FileNotFoundError(f"Cache file not found: {cache_path}")

    reg_path, bold_path = resolve_fonts(regular_font, bold_font)
    with open(cache_path, "r", encoding="utf-8") as f:
        cache: Dict[str, str] = json.load(f)

    rtl_mode = _should_use_rtl(
        rtl,
        [str(v) for v in cache.values() if str(v).strip()],
        target_lang=target_lang,
    )
    effective_mirror = mirror_layout if rtl_mode else "none"

    os.makedirs(os.path.dirname(os.path.abspath(output_pdf)), exist_ok=True)
    temp_output = output_pdf + ".tmp.pdf"

    doc = fitz.open(input_pdf)
    total_pages = len(doc)
    page_indices = list(range(total_pages)) if pages is None else [p for p in pages if 0 <= p < total_pages]

    replaced_blocks = 0
    replaced_lines = 0
    mirrored_drawings_total = 0
    mirrored_text_boxes_total = 0
    archive_cache: Dict[str, fitz.Archive] = {}

    for page_idx in page_indices:
        page = doc[page_idx]
        page_w, page_h = page.rect.width, page.rect.height
        text_page = page.get_text("dict")
        replacements: List[Dict[str, object]] = []

        protected_zones, safe_orthogonals = (
            _analyze_page_graphics(page) if effective_mirror in {"auto", "page"} else ([], [])
        )
        wide_bg_bars = _collect_wide_bg_bars(page) if effective_mirror in {"auto", "page"} else []

        for block in text_page.get("blocks", []):
            if "lines" not in block:
                continue

            block_lines = []
            for line in block["lines"]:
                line_str = "".join(s["text"] for s in line["spans"]).strip()
                if line_str:
                    block_lines.append((line_str, line["bbox"], line["spans"], _line_dir_to_rotation(line.get("dir"))))

            if not block_lines:
                continue

            clean_full = " ".join(" ".join(t[0] for t in block_lines).split())
            is_multi_col = block_has_horizontal_columns([t[1] for t in block_lines])
            if not is_multi_col and clean_full in cache and str(cache[clean_full]).strip():
                s0 = block_lines[0][2][0]
                is_bold = "bold" in s0.get("font", "").lower() or "semibold" in s0.get("font", "").lower() or bool(s0.get("flags", 0) & 16)
                replacements.append({
                    "rect": fitz.Rect(block["bbox"]),
                    "text": str(cache[clean_full]),
                    "is_translated": True,
                    "is_bold": is_bold,
                    "color": int_to_rgb(s0.get("color", 0)),
                    "size": float(s0.get("size", 10.0)),
                    "rotate": int(block_lines[0][3]),
                    "align": 0,
                })
                replaced_blocks += 1
            else:
                for line_str, line_bbox, spans, rot in block_lines:
                    clean_line = " ".join(line_str.split())
                    s0 = spans[0]
                    is_bold = "bold" in s0.get("font", "").lower() or "semibold" in s0.get("font", "").lower() or bool(s0.get("flags", 0) & 16)
                    lrect = fitz.Rect(line_bbox)
                    if clean_line in cache and str(cache[clean_line]).strip():
                        replacements.append({
                            "rect": lrect,
                            "text": str(cache[clean_line]),
                            "is_translated": True,
                            "is_bold": is_bold,
                            "color": int_to_rgb(s0.get("color", 0)),
                            "size": float(s0.get("size", 10.0)),
                            "rotate": rot,
                            "align": 0,
                        })
                        replaced_lines += 1
                    elif effective_mirror in {"auto", "page"} and (
                        effective_mirror == "page" or not _is_near_protected_zone(lrect, protected_zones)
                    ):
                        # Mirror untranslated numbers, codes, emails, and phones with their table/column
                        replacements.append({
                            "rect": lrect,
                            "text": line_str,
                            "is_translated": False,
                            "is_bold": is_bold,
                            "color": int_to_rgb(s0.get("color", 0)),
                            "size": float(s0.get("size", 10.0)),
                            "rotate": rot,
                            "align": 0,
                        })

        # Decide which orthogonal drawings must be mirrored within their page-half bounds
        drawings_to_redraw: List[Dict[str, object]] = []
        if effective_mirror in {"auto", "page"} and safe_orthogonals:
            has_asymmetric = False
            for d in safe_orthogonals:
                dr = fitz.Rect(d["rect"])
                x_min, x_max = _mirror_bounds_for_rect(dr, page_w, page_h)
                if abs(((dr.x0 + dr.x1) / 2.0) - ((x_min + x_max) / 2.0)) > 2.0:
                    has_asymmetric = True
                    break
            if has_asymmetric:
                drawings_to_redraw = list(safe_orthogonals)

        if replacements or drawings_to_redraw:
            for item in replacements:
                r: fitz.Rect = item["rect"]  # type: ignore[assignment]
                page.add_redact_annot(fitz.Rect(r.x0 - 0.5, r.y0 - 0.5, r.x1 + 0.5, r.y1 + 0.5), fill=False)

            # First pass: strictly remove text without touching any graphics or images
            page.apply_redactions(
                images=fitz.PDF_REDACT_IMAGE_NONE,
                graphics=fitz.PDF_REDACT_LINE_ART_NONE,
            )

            # Second pass (only if asymmetric orthogonal table borders need horizontal mirroring)
            if drawings_to_redraw:
                for d in drawings_to_redraw:
                    dr = fitz.Rect(d["rect"])
                    pad = max(0.5, float(d.get("width") or 1.0))
                    cand = fitz.Rect(dr.x0 - pad, dr.y0 - pad, dr.x1 + pad, dr.y1 + pad)
                    if not any(cand.intersects(pz) for pz in protected_zones):
                        page.add_redact_annot(cand, fill=False)
                page.apply_redactions(
                    images=fitz.PDF_REDACT_IMAGE_NONE,
                    graphics=fitz.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED,
                )
                _redraw_mirrored_drawings(page, drawings_to_redraw, page_w, page_h)
                mirrored_drawings_total += len(drawings_to_redraw)

            # Precompute mirroring decisions with frozen-text collision avoidance
            mirror_targets: List[fitz.Rect] = []
            will_mirror: List[bool] = []
            for item in replacements:
                trect: fitz.Rect = item["rect"]  # type: ignore[assignment]
                item_rtl_flag = contains_rtl_chars(str(item["text"]))
                if effective_mirror in {"auto", "page"} and (rtl_mode or item_rtl_flag):
                    cand = _mirror_rect_x(trect, page_w, page_h, wide_bg_bars)
                    ok = effective_mirror == "page" or (
                        not _is_near_protected_zone(trect, protected_zones)
                        and not _is_near_protected_zone(cand, protected_zones)
                    )
                    mirror_targets.append(cand if ok else trect)
                    will_mirror.append(ok)
                else:
                    mirror_targets.append(trect)
                    will_mirror.append(False)

            if effective_mirror == "auto":
                changed_freeze = True
                while changed_freeze:
                    changed_freeze = False
                    frozen_rects = [
                        replacements[idx]["rect"]  # type: ignore[index]
                        for idx, m in enumerate(will_mirror)
                        if not m
                    ]
                    for idx, m in enumerate(will_mirror):
                        if m and _is_near_protected_zone(mirror_targets[idx], frozen_rects, margin=2.0):
                            will_mirror[idx] = False
                            mirror_targets[idx] = replacements[idx]["rect"]  # type: ignore[assignment]
                            changed_freeze = True

            for idx, item in enumerate(replacements):
                is_bold = bool(item["is_bold"])
                fontfile = bold_path if is_bold else reg_path
                target_rect = mirror_targets[idx]
                item_text = str(item["text"])
                item_rtl = contains_rtl_chars(item_text)
                if will_mirror[idx]:
                    mirrored_text_boxes_total += 1

                if item_rtl:
                    _insert_rtl_htmlbox(
                        page=page,
                        rect=target_rect,
                        text=item_text,
                        fontsize=float(item["size"]),  # type: ignore[arg-type]
                        fontfile=fontfile,
                        color=item["color"],  # type: ignore[arg-type]
                        min_fontsize=min_fontsize,
                        rotate=int(item["rotate"]),  # type: ignore[arg-type]
                        archive_cache=archive_cache,
                    )
                else:
                    # Slight horizontal breathing room prevents font-metric wrapping of LTR codes/numbers/units
                    ltr_rect = fitz.Rect(target_rect.x0 - 1.0, target_rect.y0 - 0.5, target_rect.x1 + 4.0, target_rect.y1 + 0.5)
                    _insert_ltr_textbox(
                        page=page,
                        rect=ltr_rect,
                        text=item_text,
                        fontsize=float(item["size"]),  # type: ignore[arg-type]
                        fontname="Font-Bold" if is_bold else "Font-Regular",
                        fontfile=fontfile,
                        color=item["color"],  # type: ignore[arg-type]
                        align=int(item["align"]),  # type: ignore[arg-type]
                        min_fontsize=min_fontsize,
                        rotate=int(item["rotate"]),  # type: ignore[arg-type]
                    )

    doc.save(temp_output, deflate=True)
    doc.close()
    shutil.move(temp_output, output_pdf)

    return {
        "input_pdf": os.path.abspath(input_pdf),
        "output_pdf": os.path.abspath(output_pdf),
        "pages_processed": len(page_indices),
        "rtl_mode": rtl_mode,
        "mirror_layout": effective_mirror,
        "replaced_blocks": replaced_blocks,
        "replaced_lines": replaced_lines,
        "mirrored_text_boxes": mirrored_text_boxes_total,
        "mirrored_drawings": mirrored_drawings_total,
        "regular_font": reg_path,
        "bold_font": bold_path,
    }


def patch_regions(
    pdf_path: str,
    patches: Sequence[Dict[str, object]],
    regular_font: Optional[str] = None,
    bold_font: Optional[str] = None,
    min_fontsize: float = 4.0,
    rtl: Optional[bool] = None,
) -> Dict[str, object]:
    """Surgically redact and replace specific bounding boxes in an existing PDF without re-layout."""
    if not os.path.exists(pdf_path):
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    reg_path, bold_path = resolve_fonts(regular_font, bold_font)
    doc = fitz.open(pdf_path)
    temp_output = pdf_path + ".tmp.pdf"
    archive_cache: Dict[str, fitz.Archive] = {}

    by_page: Dict[int, List[Dict[str, object]]] = {}
    for p in patches:
        pidx = int(p["page_index"])  # type: ignore[arg-type]
        by_page.setdefault(pidx, []).append(p)

    applied: List[Dict[str, object]] = []

    for pidx, page_patches in by_page.items():
        if not (0 <= pidx < len(doc)):
            continue
        page = doc[pidx]
        for p in page_patches:
            page.add_redact_annot(fitz.Rect(p["rect"]), fill=False)  # type: ignore[arg-type]

        page.apply_redactions(
            images=fitz.PDF_REDACT_IMAGE_NONE,
            graphics=fitz.PDF_REDACT_LINE_ART_NONE,
        )

        for p in page_patches:
            is_bold = bool(p.get("is_bold", False))
            fontfile = bold_path if is_bold else reg_path
            txt = str(p["text"])
            use_rtl = bool(p.get("rtl")) if "rtl" in p else (bool(rtl) if rtl is not None else contains_rtl_chars(txt))
            rot = int(p.get("rotate", 0))  # type: ignore[arg-type]
            if use_rtl:
                used_fs = _insert_rtl_htmlbox(
                    page=page,
                    rect=fitz.Rect(p["rect"]),  # type: ignore[arg-type]
                    text=txt,
                    fontsize=float(p.get("size", 10.0)),  # type: ignore[arg-type]
                    fontfile=fontfile,
                    color=int_to_rgb(p.get("color", 0)),  # type: ignore[arg-type]
                    min_fontsize=min_fontsize,
                    rotate=rot,
                    archive_cache=archive_cache,
                )
            else:
                used_fs = _insert_ltr_textbox(
                    page=page,
                    rect=fitz.Rect(p["rect"]),  # type: ignore[arg-type]
                    text=txt,
                    fontsize=float(p.get("size", 10.0)),  # type: ignore[arg-type]
                    fontname="Font-Bold" if is_bold else "Font-Regular",
                    fontfile=fontfile,
                    color=int_to_rgb(p.get("color", 0)),  # type: ignore[arg-type]
                    align=int(p.get("align", 0)),  # type: ignore[arg-type]
                    min_fontsize=min_fontsize,
                    rotate=rot,
                )
            applied.append({"page_index": pidx, "fitted_size": used_fs, "rtl": use_rtl, "text": txt[:80]})

    doc.save(temp_output, deflate=True)
    doc.close()
    shutil.move(temp_output, pdf_path)

    return {
        "pdf_path": os.path.abspath(pdf_path),
        "patches_applied": len(applied),
        "details": applied,
    }


def render_preview(
    pdf_path: str,
    pages: Sequence[int],
    output_dir: str,
    dpi: int = 150,
    prefix: str = "preview_page",
) -> Dict[str, object]:
    """Render selected 0-indexed PDF pages to PNG images for visual QA."""
    if not os.path.exists(pdf_path):
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    os.makedirs(output_dir, exist_ok=True)
    doc = fitz.open(pdf_path)
    rendered: List[Dict[str, object]] = []

    for pidx in pages:
        if 0 <= pidx < len(doc):
            out_file = os.path.join(output_dir, f"{prefix}_{pidx + 1}.png")
            doc[pidx].get_pixmap(dpi=dpi).save(out_file)
            rendered.append({"page_index": pidx, "page_number": pidx + 1, "png_path": os.path.abspath(out_file)})

    doc.close()
    return {"pdf_path": os.path.abspath(pdf_path), "rendered": rendered}
