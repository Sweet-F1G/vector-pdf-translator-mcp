"""Thread-safe workspace and job controller for the Vector PDF Layout Web Studio."""

from __future__ import annotations

import base64
import json
import os
import re
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from ..core.auditor import audit_pdf
from ..core.extractor import extract_segments, inspect_pdf
from ..core.llm_adapter import (
    ARABIC_DIALECT_GUIDES,
    _strip_json_fences,
    build_translation_prompt,
    detect_configured_providers,
    translate_cache_file,
)
from ..core.renderer import apply_translations, render_preview


def parse_page_spec(spec: Optional[str], page_count: int) -> Optional[List[int]]:
    """Parse 1-based user page spec like '1-3, 5' into sorted 0-based page indices."""
    if not spec or not spec.strip():
        return None
    result = set()
    for part in spec.split(","):
        token = part.strip()
        if not token:
            continue
        if "-" in token:
            bounds = token.split("-", 1)
            start = max(1, int(bounds[0].strip()))
            end = min(page_count, int(bounds[1].strip()))
            for p in range(start, end + 1):
                result.add(p - 1)
        else:
            p = int(token)
            if 1 <= p <= page_count:
                result.add(p - 1)
    return sorted(result) if result else None


def _safe_filename(name: str) -> str:
    base = os.path.basename(name or "document.pdf")
    cleaned = re.sub(r"[^A-Za-z0-9._\-\u0400-\u04FF ]+", "_", base).strip()
    if not cleaned.lower().endswith(".pdf"):
        cleaned = f"{cleaned}.pdf"
    return cleaned or "document.pdf"


@dataclass
class StudioJob:
    job_id: str
    filename: str
    work_dir: Path
    source_pdf: Path
    output_pdf: Path
    cache_path: Path
    glossary_path: Path
    preview_dir: Path
    page_count: int
    pages_filter: Optional[List[int]] = None
    extra_protected_patterns: List[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    last_target_lang: str = "English"
    last_source_lang: str = "Russian"
    last_dialect: Optional[str] = None
    last_mirror_layout: str = "auto"
    has_output: bool = False
    render_version: int = 0
    audit: Optional[Dict[str, Any]] = None
    progress: Dict[str, Any] = field(
        default_factory=lambda: {"state": "idle", "done": 0, "total": 0, "message": "", "error": None}
    )


class StudioManager:
    """Manages local Web Studio PDF translation jobs on disk."""

    def __init__(self, base_dir: Optional[str] = None) -> None:
        root = base_dir or os.getenv("PDF_LAYOUT_WORK_DIR") or os.path.join(
            tempfile.gettempdir(), "pdf_layout_studio_jobs"
        )
        self.base_dir = Path(root)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self._jobs: Dict[str, StudioJob] = {}
        self._lock = threading.RLock()

    def get_config(self, version: str) -> Dict[str, Any]:
        return {
            "version": version,
            "providers": detect_configured_providers(),
            "arabic_dialects": list(ARABIC_DIALECT_GUIDES.keys()),
            "languages": [
                {"code": "English", "label": "English"},
                {"code": "Russian", "label": "Russian (Русский)"},
                {"code": "Mongolian", "label": "Mongolian (Монгол)"},
                {"code": "Uzbek", "label": "Uzbek (Oʻzbekcha)"},
                {"code": "Kazakh", "label": "Kazakh (Қазақша)"},
                {"code": "Chinese", "label": "Chinese (中文)"},
                {"code": "Arabic", "label": "Arabic (العربية — RTL)"},
                {"code": "Hebrew", "label": "Hebrew (עברית — RTL)"},
                {"code": "German", "label": "German (Deutsch)"},
                {"code": "French", "label": "French (Français)"},
                {"code": "Spanish", "label": "Spanish (Español)"},
                {"code": "Turkish", "label": "Turkish (Türkçe)"},
            ],
        }

    def _get_job(self, job_id: str) -> StudioJob:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                raise KeyError(f"Unknown studio job: {job_id}")
            return job

    def _read_cache(self, job: StudioJob) -> Dict[str, str]:
        if not job.cache_path.exists():
            return {}
        return json.loads(job.cache_path.read_text(encoding="utf-8"))

    def _write_cache(self, job: StudioJob, cache: Dict[str, str]) -> None:
        job.cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")

    def _read_glossary(self, job: StudioJob) -> Dict[str, str]:
        if not job.glossary_path.exists():
            return {}
        return json.loads(job.glossary_path.read_text(encoding="utf-8"))

    def _write_glossary(self, job: StudioJob, glossary: Dict[str, str]) -> None:
        job.glossary_path.write_text(json.dumps(glossary, ensure_ascii=False, indent=2), encoding="utf-8")

    def create_job(
        self,
        filename: str,
        pdf_bytes: bytes,
        pages_spec: Optional[str] = None,
        extra_protected_patterns: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        if not pdf_bytes or not pdf_bytes.startswith(b"%PDF"):
            raise ValueError("Uploaded file does not appear to be a valid PDF.")

        job_id = uuid.uuid4().hex[:12]
        work_dir = self.base_dir / job_id
        preview_dir = work_dir / "previews"
        preview_dir.mkdir(parents=True, exist_ok=True)

        safe_name = _safe_filename(filename)
        source_pdf = work_dir / "source.pdf"
        output_pdf = work_dir / "translated.pdf"
        cache_path = work_dir / "translations_cache.json"
        glossary_path = work_dir / "glossary.json"

        source_pdf.write_bytes(pdf_bytes)
        info = inspect_pdf(str(source_pdf), sample_pages=1)
        page_count = int(info["page_count"])
        pages_filter = parse_page_spec(pages_spec, page_count)
        patterns = [p.strip() for p in (extra_protected_patterns or []) if p and p.strip()]

        extract_segments(
            pdf_path=str(source_pdf),
            output_cache_path=str(cache_path),
            pages=pages_filter,
            extra_protected_patterns=patterns or None,
        )
        glossary_path.write_text("{}", encoding="utf-8")

        job = StudioJob(
            job_id=job_id,
            filename=safe_name,
            work_dir=work_dir,
            source_pdf=source_pdf,
            output_pdf=output_pdf,
            cache_path=cache_path,
            glossary_path=glossary_path,
            preview_dir=preview_dir,
            page_count=page_count,
            pages_filter=pages_filter,
            extra_protected_patterns=patterns,
        )
        with self._lock:
            self._jobs[job_id] = job

        return self.get_job_payload(job_id)

    def create_job_from_base64(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        raw_b64 = str(payload.get("content_base64") or "").strip()
        if not raw_b64:
            raise ValueError("Missing 'content_base64' PDF payload.")
        if "," in raw_b64 and raw_b64.startswith("data:"):
            raw_b64 = raw_b64.split(",", 1)[1]
        pdf_bytes = base64.b64decode(raw_b64)
        patterns = payload.get("extra_protected_patterns")
        if isinstance(patterns, str):
            patterns = [p.strip() for p in patterns.splitlines() if p.strip()]
        return self.create_job(
            filename=str(payload.get("filename") or "document.pdf"),
            pdf_bytes=pdf_bytes,
            pages_spec=payload.get("pages"),
            extra_protected_patterns=patterns,
        )

    def get_job_payload(self, job_id: str) -> Dict[str, Any]:
        job = self._get_job(job_id)
        cache = self._read_cache(job)
        glossary = self._read_glossary(job)
        total = len(cache)
        translated = sum(1 for v in cache.values() if str(v).strip())
        return {
            "job_id": job.job_id,
            "filename": job.filename,
            "page_count": job.page_count,
            "pages_filter": [p + 1 for p in job.pages_filter] if job.pages_filter else None,
            "total_segments": total,
            "translated_segments": translated,
            "pending_segments": total - translated,
            "has_output": job.has_output and job.output_pdf.exists(),
            "render_version": job.render_version,
            "audit": job.audit,
            "progress": dict(job.progress),
            "cache": cache,
            "glossary": glossary,
            "extra_protected_patterns": job.extra_protected_patterns,
            "source_lang": job.last_source_lang,
            "target_lang": job.last_target_lang,
            "dialect": job.last_dialect,
            "mirror_layout": job.last_mirror_layout,
        }

    def update_cache_and_glossary(
        self,
        job_id: str,
        cache: Optional[Dict[str, str]] = None,
        glossary: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        job = self._get_job(job_id)
        with self._lock:
            if isinstance(cache, dict):
                cleaned_cache = {str(k): str(v) for k, v in cache.items()}
                self._write_cache(job, cleaned_cache)
            if isinstance(glossary, dict):
                cleaned_glossary = {str(k).strip(): str(v).strip() for k, v in glossary.items() if str(k).strip()}
                self._write_glossary(job, cleaned_glossary)
        return self.get_job_payload(job_id)

    def generate_bridge_prompts(
        self,
        job_id: str,
        source_lang: str,
        target_lang: str,
        dialect: Optional[str] = None,
        batch_size: int = 30,
        only_pending: bool = True,
        glossary: Optional[Dict[str, str]] = None,
        protected_terms: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        job = self._get_job(job_id)
        job.last_source_lang = source_lang
        job.last_target_lang = target_lang
        job.last_dialect = dialect or None
        cache = self._read_cache(job)
        active_glossary = glossary if glossary is not None else self._read_glossary(job)
        if glossary is not None:
            self._write_glossary(job, active_glossary)

        keys = [k for k, v in cache.items() if (not str(v).strip()) or (not only_pending)]
        chunk_size = max(1, min(int(batch_size or 30), 100))
        batches: List[Dict[str, Any]] = []
        total_batches = (len(keys) + chunk_size - 1) // chunk_size if keys else 0

        for idx in range(0, len(keys), chunk_size):
            chunk = keys[idx : idx + chunk_size]
            prompt = build_translation_prompt(
                items=chunk,
                source_lang=source_lang,
                target_lang=target_lang,
                glossary=active_glossary or None,
                protected_terms=protected_terms or None,
                dialect=dialect,
            )
            batches.append(
                {
                    "batch_index": (idx // chunk_size) + 1,
                    "total_batches": total_batches,
                    "item_count": len(chunk),
                    "keys": chunk,
                    "prompt": prompt,
                }
            )

        return {
            "job_id": job_id,
            "total_items": len(keys),
            "batch_size": chunk_size,
            "batches": batches,
        }

    def import_bridge_json(
        self,
        job_id: str,
        raw_json: str,
        batch_keys: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        job = self._get_job(job_id)
        cleaned = _strip_json_fences(raw_json or "")
        if not cleaned:
            raise ValueError("Paste the JSON response returned by your AI chat first.")

        parsed = json.loads(cleaned)
        if not isinstance(parsed, dict):
            raise ValueError("Expected a JSON object mapping indices ('0', '1', ...) or source strings to translations.")

        with self._lock:
            cache = self._read_cache(job)
            updated = 0
            # Case 1: Numbered index map {"0": "...", "1": "..."} paired with batch_keys
            if batch_keys:
                for i, src in enumerate(batch_keys):
                    val = parsed.get(str(i))
                    if isinstance(val, str) and val.strip() and src in cache:
                        cache[src] = val.strip()
                        updated += 1
            # Case 2: Direct {source_text: translated_text} map (always also supported)
            for k, v in parsed.items():
                if k in cache and isinstance(v, str) and v.strip():
                    cache[k] = v.strip()
                    updated += 1

            self._write_cache(job, cache)

        payload = self.get_job_payload(job_id)
        payload["imported_now"] = updated
        return payload

    def start_api_translation(
        self,
        job_id: str,
        source_lang: str,
        target_lang: str,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        dialect: Optional[str] = None,
        glossary: Optional[Dict[str, str]] = None,
        protected_terms: Optional[Sequence[str]] = None,
        batch_size: int = 25,
    ) -> Dict[str, Any]:
        job = self._get_job(job_id)
        with self._lock:
            if job.progress.get("state") == "running":
                raise RuntimeError("An API translation job is already running for this document.")
            if glossary is not None:
                self._write_glossary(job, glossary)
            active_glossary = self._read_glossary(job)
            cache = self._read_cache(job)
            pending_total = sum(1 for v in cache.values() if not str(v).strip())
            job.last_source_lang = source_lang
            job.last_target_lang = target_lang
            job.last_dialect = dialect or None
            job.progress = {
                "state": "running",
                "done": 0,
                "total": pending_total,
                "message": f"Translating {pending_total} pending segments via {provider or 'auto'}...",
                "error": None,
            }

        def _worker() -> None:
            try:
                def _on_batch(done: int, total: int) -> None:
                    with self._lock:
                        job.progress = {
                            "state": "running",
                            "done": done,
                            "total": total,
                            "message": f"Translated {done}/{total} segments...",
                            "error": None,
                        }

                res = translate_cache_file(
                    cache_path=str(job.cache_path),
                    source_lang=source_lang,
                    target_lang=target_lang,
                    provider=provider or None,
                    model=model or None,
                    api_key=api_key or None,
                    base_url=base_url or None,
                    glossary=active_glossary or None,
                    protected_terms=protected_terms or None,
                    dialect=dialect or None,
                    batch_size=max(1, min(int(batch_size or 25), 80)),
                    on_batch=_on_batch,
                )
                with self._lock:
                    job.progress = {
                        "state": "done",
                        "done": int(res.get("translated_now", 0)),
                        "total": int(res.get("total_segments", 0)),
                        "message": f"Completed via {res.get('provider')} ({res.get('model') or 'default'}). "
                        f"{res.get('remaining_pending', 0)} pending.",
                        "error": None,
                    }
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    job.progress = {
                        "state": "error",
                        "done": job.progress.get("done", 0),
                        "total": job.progress.get("total", 0),
                        "message": "Translation failed",
                        "error": str(exc),
                    }

        threading.Thread(target=_worker, daemon=True).start()
        return self.get_job_payload(job_id)

    def render_job(
        self,
        job_id: str,
        target_lang: Optional[str] = None,
        mirror_layout: str = "auto",
        min_fontsize: float = 4.5,
    ) -> Dict[str, Any]:
        job = self._get_job(job_id)
        tgt = target_lang or job.last_target_lang
        job.last_target_lang = tgt
        job.last_mirror_layout = mirror_layout

        apply_translations(
            input_pdf=str(job.source_pdf),
            output_pdf=str(job.output_pdf),
            cache_path=str(job.cache_path),
            min_fontsize=float(min_fontsize or 4.5),
            pages=job.pages_filter,
            mirror_layout=mirror_layout or "auto",
            target_lang=tgt,
        )
        aud = audit_pdf(
            original_pdf=str(job.source_pdf),
            translated_pdf=str(job.output_pdf),
            extra_protected_patterns=job.extra_protected_patterns or None,
        )
        with self._lock:
            job.has_output = True
            job.render_version += 1
            job.audit = {
                "total_residual_lines": aud["total_residual_lines"],
                "pages_with_residual_text": aud["pages_with_residual_text"],
            }
            # Clear stale translated PNG previews so new render is shown immediately
            for png in job.preview_dir.glob("translated_page_*.png"):
                try:
                    png.unlink()
                except OSError:
                    pass

        return self.get_job_payload(job_id)

    def get_preview_png_bytes(self, job_id: str, kind: str, page_one_based: int, dpi: int = 135) -> bytes:
        job = self._get_job(job_id)
        if page_one_based < 1 or page_one_based > job.page_count:
            raise ValueError(f"Page must be between 1 and {job.page_count}.")
        if kind not in ("orig", "translated"):
            raise ValueError("Preview kind must be 'orig' or 'translated'.")
        pdf_path = job.source_pdf if kind == "orig" else job.output_pdf
        if not pdf_path.exists():
            raise FileNotFoundError(f"{kind} PDF is not rendered yet.")

        prefix = f"{kind}_page"
        expected = job.preview_dir / f"{prefix}_{page_one_based}.png"
        if not expected.exists():
            render_preview(
                pdf_path=str(pdf_path),
                pages=[page_one_based - 1],
                output_dir=str(job.preview_dir),
                dpi=dpi,
                prefix=prefix,
            )
        return expected.read_bytes()

    def get_output_pdf(self, job_id: str) -> tuple[bytes, str]:
        job = self._get_job(job_id)
        if not job.output_pdf.exists():
            raise FileNotFoundError("Translated PDF has not been rendered yet.")
        stem = Path(job.filename).stem
        lang_tag = re.sub(r"[^A-Za-z0-9]+", "_", job.last_target_lang).strip("_") or "translated"
        out_name = f"{stem}_{lang_tag}.pdf"
        return job.output_pdf.read_bytes(), out_name

    def get_cache_bytes(self, job_id: str) -> tuple[bytes, str]:
        job = self._get_job(job_id)
        stem = Path(job.filename).stem
        return job.cache_path.read_bytes(), f"{stem}_translations_cache.json"
