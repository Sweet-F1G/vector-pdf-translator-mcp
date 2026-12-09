"""PDF inspection and unique translatable segment extraction."""

from __future__ import annotations

import json
import os
import re
from typing import Dict, List, Optional, Sequence, Set

import fitz

from .plugins import load_plugins

NUMERIC_OR_FORMULA_RE = re.compile(r"^[\d\s.,/xX×\-–—+±%°С°C()\[\]Ø#№§:;=*]+$")
URL_OR_EMAIL_RE = re.compile(r"^(https?://|www\.|[\w.\-]+@[\w.\-]+\.\w+)", re.IGNORECASE)
STANDARDS_CODE_RE = re.compile(
    r"^(ISO|IEC|ГОСТ|ТУ|ANSI/TIA|DIN|EN|ASTM|IEEE)[\s\-№]*[\dA-Za-zА-Яа-я.\-/]+$",
    re.IGNORECASE,
)


def is_protected_or_numeric(
    text: str,
    extra_patterns: Optional[Sequence[str]] = None,
) -> bool:
    """Return True when text should be preserved verbatim rather than translated."""
    clean = text.strip()
    if not clean:
        return True
    if NUMERIC_OR_FORMULA_RE.match(clean):
        return True
    if URL_OR_EMAIL_RE.match(clean):
        return True
    if STANDARDS_CODE_RE.match(clean):
        return True
    if len(clean) <= 2 and not any(c.isalpha() for c in clean):
        return True
    if extra_patterns:
        for pat in extra_patterns:
            if re.match(pat, clean):
                return True
    return False


def inspect_pdf(pdf_path: str, sample_pages: int = 2) -> Dict[str, object]:
    """Return structural metadata, embedded fonts, and sample text blocks from a PDF."""
    if not os.path.exists(pdf_path):
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    doc = fitz.open(pdf_path)
    fonts_used: Set[str] = set()
    page_sizes: List[Dict[str, float]] = []

    for page in doc:
        rect = page.rect
        page_sizes.append({"width": round(rect.width, 1), "height": round(rect.height, 1)})
        for font_info in page.get_fonts():
            if len(font_info) >= 4 and font_info[3]:
                fonts_used.add(font_info[3])

    samples: List[Dict[str, object]] = []
    for pidx in range(min(sample_pages, len(doc))):
        page = doc[pidx]
        blocks_preview = []
        for b in page.get_text("dict").get("blocks", []):
            if "lines" not in b:
                continue
            lines_txt = ["".join(s["text"] for s in l["spans"]).strip() for l in b["lines"]]
            joined = " ".join(t for t in lines_txt if t)
            if joined:
                s0 = b["lines"][0]["spans"][0]
                blocks_preview.append({
                    "bbox": [round(x, 1) for x in b["bbox"]],
                    "size": round(s0.get("size", 0.0), 1),
                    "font": s0.get("font", ""),
                    "text": joined[:200],
                })
        samples.append({"page_index": pidx, "page_number": pidx + 1, "blocks": blocks_preview[:25]})

    total_pages = len(doc)
    doc.close()
    plugins = load_plugins()

    return {
        "pdf_path": os.path.abspath(pdf_path),
        "page_count": total_pages,
        "engine_mode": plugins["mode"],
        "layout_plugin": plugins["layout_plugin"].name,
        "visual_qa_plugin": plugins["visual_qa_plugin"].name,
        "unique_fonts": sorted(fonts_used),
        "first_page_size": page_sizes[0] if page_sizes else None,
        "samples": samples,
    }


def block_has_horizontal_columns(line_bboxes: Sequence[Sequence[float]]) -> bool:
    """Return True if any two boxes share a horizontal band separated by an empty >25.5pt gutter."""
    n = len(line_bboxes)
    for i in range(n):
        b1 = line_bboxes[i]
        for j in range(i + 1, n):
            b2 = line_bboxes[j]
            band_y0 = max(b1[1], b2[1])
            band_y1 = min(b1[3], b2[3])
            if band_y1 - band_y0 <= 1.0:
                continue
            left, right = (b1, b2) if b1[0] <= b2[0] else (b2, b1)
            if right[0] - left[2] <= 25.5:
                continue
            # Check whether intermediate tokens on the same visual line bridge the horizontal gap (justified prose)
            band_yc = (band_y0 + band_y1) / 2.0
            same_band = [
                m for m in line_bboxes
                if min(band_y1, m[3]) - max(band_y0, m[1]) > 1.0
                and abs(((m[1] + m[3]) / 2.0) - band_yc) <= 2.5
                and m[2] > left[0]
                and m[0] < right[2]
            ]
            same_band.sort(key=lambda b: b[0])
            reach = left[2]
            bridged = True
            for m in same_band:
                if m[0] - reach > 25.5:
                    bridged = False
                    break
                if m[2] > reach:
                    reach = m[2]
            if not bridged or (right[0] - reach > 25.5):
                return True
    return False


def extract_segments(
    pdf_path: str,
    output_cache_path: str,
    pages: Optional[Sequence[int]] = None,
    extra_protected_patterns: Optional[Sequence[str]] = None,
) -> Dict[str, object]:
    """Extract unique translatable segments into a persistent JSON cache."""
    if not os.path.exists(pdf_path):
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    doc = fitz.open(pdf_path)
    total_pages = len(doc)
    page_indices = list(range(total_pages)) if pages is None else [p for p in pages if 0 <= p < total_pages]

    unique_segments: Set[str] = set()
    occurrence_count = 0

    for pidx in page_indices:
        page = doc[pidx]
        for b in page.get_text("dict").get("blocks", []):
            if "lines" not in b:
                continue
            block_lines: List[str] = []
            line_bboxes: List[Sequence[float]] = []
            for line in b["lines"]:
                line_text = "".join(span["text"] for span in line["spans"]).strip()
                if line_text:
                    block_lines.append(line_text)
                    line_bboxes.append(line["bbox"])
            if not block_lines:
                continue

            if block_has_horizontal_columns(line_bboxes):
                candidates = list(block_lines)
            else:
                candidates = [" ".join(block_lines)]
                if len(block_lines) > 1:
                    candidates.extend(block_lines)

            for cand in candidates:
                normalized = " ".join(cand.split())
                if not is_protected_or_numeric(normalized, extra_protected_patterns):
                    unique_segments.add(normalized)
                    occurrence_count += 1

    doc.close()

    # Merge with existing cache without overwriting completed translations
    existing_cache: Dict[str, str] = {}
    if os.path.exists(output_cache_path):
        with open(output_cache_path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
            if isinstance(loaded, dict):
                existing_cache = loaded

    sorted_segments = sorted(unique_segments, key=lambda x: (-len(x), x))
    merged_cache: Dict[str, str] = dict(existing_cache)
    added_new = 0
    for seg in sorted_segments:
        if seg not in merged_cache:
            merged_cache[seg] = ""
            added_new += 1

    os.makedirs(os.path.dirname(os.path.abspath(output_cache_path)), exist_ok=True)
    with open(output_cache_path, "w", encoding="utf-8") as f:
        json.dump(merged_cache, f, ensure_ascii=False, indent=2)

    pending = sum(1 for v in merged_cache.values() if not str(v).strip())
    return {
        "pdf_path": os.path.abspath(pdf_path),
        "cache_path": os.path.abspath(output_cache_path),
        "pages_scanned": len(page_indices),
        "total_unique_segments": len(merged_cache),
        "newly_added": added_new,
        "pending_translations": pending,
        "already_translated": len(merged_cache) - pending,
    }
