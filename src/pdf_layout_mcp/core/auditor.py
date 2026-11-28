"""Translation completeness auditor comparing original and translated PDFs."""

from __future__ import annotations

import json
import os
import re
from typing import Dict, List, Optional, Sequence

import fitz

from .extractor import is_protected_or_numeric


def audit_pdf(
    original_pdf: str,
    translated_pdf: str,
    output_report_path: Optional[str] = None,
    min_word_len: int = 3,
    extra_protected_patterns: Optional[Sequence[str]] = None,
) -> Dict[str, object]:
    """Identify residual source-language lines still present verbatim in the translated PDF."""
    if not os.path.exists(original_pdf):
        raise FileNotFoundError(f"Original PDF not found: {original_pdf}")
    if not os.path.exists(translated_pdf):
        raise FileNotFoundError(f"Translated PDF not found: {translated_pdf}")

    orig = fitz.open(original_pdf)
    trans = fitz.open(translated_pdf)

    findings: List[Dict[str, object]] = []
    word_re = re.compile(rf"[^\W\d_]{{{min_word_len},}}", re.UNICODE)

    pages_count = min(len(orig), len(trans))
    for pidx in range(pages_count):
        orig_text_norm = " ".join(orig[pidx].get_text().split())
        trans_page = trans[pidx]
        page_hits: List[Dict[str, object]] = []

        for b in trans_page.get_text("dict").get("blocks", []):
            if "lines" not in b:
                continue
            for line in b["lines"]:
                line_text = " ".join("".join(s["text"] for s in line["spans"]).split())
                if not line_text or is_protected_or_numeric(line_text, extra_protected_patterns):
                    continue

                words = word_re.findall(line_text)
                meaningful = [w for w in words if not (w.isupper() and len(w) <= 6)]
                if not meaningful:
                    continue

                if line_text in orig_text_norm:
                    s0 = line["spans"][0]
                    page_hits.append({
                        "text": line_text,
                        "bbox": [round(x, 1) for x in line["bbox"]],
                        "font": s0.get("font", ""),
                        "size": round(float(s0.get("size", 10.0)), 1),
                        "color": s0.get("color", 0),
                    })

        if page_hits:
            findings.append({
                "page_index": pidx,
                "page_number": pidx + 1,
                "count": len(page_hits),
                "items": page_hits,
            })

    orig.close()
    trans.close()

    total_hits = sum(int(f["count"]) for f in findings)  # type: ignore[arg-type]
    report = {
        "original_pdf": os.path.abspath(original_pdf),
        "translated_pdf": os.path.abspath(translated_pdf),
        "pages_audited": pages_count,
        "pages_with_residual_text": len(findings),
        "total_residual_lines": total_hits,
        "findings": findings,
    }

    if output_report_path:
        os.makedirs(os.path.dirname(os.path.abspath(output_report_path)), exist_ok=True)
        with open(output_report_path, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)

    return report
