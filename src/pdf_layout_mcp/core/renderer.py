"""Layout-preserving PDF redaction, text re-insertion, surgical patching, and preview rendering."""

from __future__ import annotations

import json
import os
import shutil
from typing import Dict, List, Optional, Sequence, Tuple, Union

import fitz

from .fonts import resolve_fonts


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


def _insert_with_auto_shrink(
    page: fitz.Page,
    rect: fitz.Rect,
    text: str,
    fontsize: float,
    fontname: str,
    fontfile: str,
    color: Tuple[float, float, float],
    align: int = 0,
    min_fontsize: float = 4.5,
) -> float:
    fs = float(fontsize)
    rc = -1.0
    while fs >= min_fontsize:
        rc = page.insert_textbox(
            rect,
            text,
            fontsize=fs,
            fontname=fontname,
            fontfile=fontfile,
            color=color,
            align=align,
        )
        if rc >= 0:
            return fs
        fs -= 0.5

    # Last-resort mild bounding box expansion so text is never silently dropped
    expanded = fitz.Rect(rect.x0 - 1.0, rect.y0 - 1.0, rect.x1 + 6.0, rect.y1 + 4.0)
    page.insert_textbox(
        expanded,
        text,
        fontsize=min_fontsize,
        fontname=fontname,
        fontfile=fontfile,
        color=color,
        align=align,
    )
    return min_fontsize


def apply_translations(
    input_pdf: str,
    output_pdf: str,
    cache_path: str,
    regular_font: Optional[str] = None,
    bold_font: Optional[str] = None,
    min_fontsize: float = 4.5,
    pages: Optional[Sequence[int]] = None,
) -> Dict[str, object]:
    """Redact source text while keeping images/vectors intact and insert translated text in-place."""
    if not os.path.exists(input_pdf):
        raise FileNotFoundError(f"Input PDF not found: {input_pdf}")
    if not os.path.exists(cache_path):
        raise FileNotFoundError(f"Cache file not found: {cache_path}")

    reg_path, bold_path = resolve_fonts(regular_font, bold_font)
    with open(cache_path, "r", encoding="utf-8") as f:
        cache: Dict[str, str] = json.load(f)

    os.makedirs(os.path.dirname(os.path.abspath(output_pdf)), exist_ok=True)
    temp_output = output_pdf + ".tmp.pdf"

    doc = fitz.open(input_pdf)
    total_pages = len(doc)
    page_indices = list(range(total_pages)) if pages is None else [p for p in pages if 0 <= p < total_pages]

    replaced_blocks = 0
    replaced_lines = 0

    for page_idx in page_indices:
        page = doc[page_idx]
        text_page = page.get_text("dict")
        replacements: List[Dict[str, object]] = []

        for block in text_page.get("blocks", []):
            if "lines" not in block:
                continue

            block_lines = []
            for line in block["lines"]:
                line_str = "".join(s["text"] for s in line["spans"]).strip()
                if line_str:
                    block_lines.append((line_str, line["bbox"], line["spans"]))

            if not block_lines:
                continue

            clean_full = " ".join(" ".join(t[0] for t in block_lines).split())
            if clean_full in cache and str(cache[clean_full]).strip():
                s0 = block_lines[0][2][0]
                is_bold = "bold" in s0.get("font", "").lower() or "semibold" in s0.get("font", "").lower() or bool(s0.get("flags", 0) & 16)
                replacements.append({
                    "rect": fitz.Rect(block["bbox"]),
                    "text": str(cache[clean_full]),
                    "is_bold": is_bold,
                    "color": int_to_rgb(s0.get("color", 0)),
                    "size": float(s0.get("size", 10.0)),
                    "align": 0,
                })
                replaced_blocks += 1
            else:
                for line_str, line_bbox, spans in block_lines:
                    clean_line = " ".join(line_str.split())
                    if clean_line in cache and str(cache[clean_line]).strip():
                        s0 = spans[0]
                        is_bold = "bold" in s0.get("font", "").lower() or "semibold" in s0.get("font", "").lower() or bool(s0.get("flags", 0) & 16)
                        replacements.append({
                            "rect": fitz.Rect(line_bbox),
                            "text": str(cache[clean_line]),
                            "is_bold": is_bold,
                            "color": int_to_rgb(s0.get("color", 0)),
                            "size": float(s0.get("size", 10.0)),
                            "align": 0,
                        })
                        replaced_lines += 1

        if replacements:
            for item in replacements:
                r: fitz.Rect = item["rect"]  # type: ignore[assignment]
                page.add_redact_annot(fitz.Rect(r.x0 - 0.5, r.y0 - 0.5, r.x1 + 0.5, r.y1 + 0.5), fill=False)

            page.apply_redactions(
                images=fitz.PDF_REDACT_IMAGE_NONE,
                graphics=fitz.PDF_REDACT_LINE_ART_NONE,
            )

            for item in replacements:
                is_bold = bool(item["is_bold"])
                _insert_with_auto_shrink(
                    page=page,
                    rect=item["rect"],  # type: ignore[arg-type]
                    text=str(item["text"]),
                    fontsize=float(item["size"]),  # type: ignore[arg-type]
                    fontname="Font-Bold" if is_bold else "Font-Regular",
                    fontfile=bold_path if is_bold else reg_path,
                    color=item["color"],  # type: ignore[arg-type]
                    align=int(item["align"]),  # type: ignore[arg-type]
                    min_fontsize=min_fontsize,
                )

    doc.save(temp_output, deflate=True)
    doc.close()
    shutil.move(temp_output, output_pdf)

    return {
        "input_pdf": os.path.abspath(input_pdf),
        "output_pdf": os.path.abspath(output_pdf),
        "pages_processed": len(page_indices),
        "replaced_blocks": replaced_blocks,
        "replaced_lines": replaced_lines,
        "regular_font": reg_path,
        "bold_font": bold_path,
    }


def patch_regions(
    pdf_path: str,
    patches: Sequence[Dict[str, object]],
    regular_font: Optional[str] = None,
    bold_font: Optional[str] = None,
    min_fontsize: float = 4.0,
) -> Dict[str, object]:
    """Surgically redact and replace specific bounding boxes in an existing PDF without re-layout."""
    if not os.path.exists(pdf_path):
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    reg_path, bold_path = resolve_fonts(regular_font, bold_font)
    doc = fitz.open(pdf_path)
    temp_output = pdf_path + ".tmp.pdf"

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
            used_fs = _insert_with_auto_shrink(
                page=page,
                rect=fitz.Rect(p["rect"]),  # type: ignore[arg-type]
                text=str(p["text"]),
                fontsize=float(p.get("size", 10.0)),  # type: ignore[arg-type]
                fontname="Font-Bold" if is_bold else "Font-Regular",
                fontfile=bold_path if is_bold else reg_path,
                color=int_to_rgb(p.get("color", 0)),  # type: ignore[arg-type]
                align=int(p.get("align", 0)),  # type: ignore[arg-type]
                min_fontsize=min_fontsize,
            )
            applied.append({"page_index": pidx, "fitted_size": used_fs, "text": str(p["text"])[:80]})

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
