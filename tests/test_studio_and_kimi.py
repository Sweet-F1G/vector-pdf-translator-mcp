"""Tests for Kimi/Moonshot LLM adapter and the Web Studio HTTP backend."""

from __future__ import annotations

import base64
import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch

import fitz

from pdf_layout_mcp.core.llm_adapter import LLMTranslator
from pdf_layout_mcp.server.http_bridge import make_bridge_handler
from pdf_layout_mcp.server.studio_state import StudioManager


def _make_sample_pdf_bytes() -> bytes:
    doc = fitz.open()
    page = doc.new_page(width=595, height=420)
    # Vector banner + border (must survive redaction)
    page.draw_rect(fitz.Rect(30, 25, 565, 70), color=(0.1, 0.2, 0.6), fill=(0.1, 0.2, 0.6))
    page.insert_text((45, 52), "Technical Datasheet", fontsize=16, color=(1, 1, 1))
    page.insert_text((45, 115), "Operating temperature range", fontsize=12, color=(0, 0, 0))
    page.insert_text((45, 145), "ISO 9001 / IEC 60227", fontsize=11, color=(0, 0, 0))
    data = doc.tobytes()
    doc.close()
    return data


def _http_json(url: str, payload: dict | None = None) -> dict:
    if payload is None:
        req = urllib.request.Request(url, method="GET")
    else:
        raw = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=raw, method="POST", headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def test_kimi_and_moonshot_provider_adapter():
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = {
        "choices": [{"message": {"content": json.dumps({"0": "Технический паспорт"})}}]
    }

    with patch("pdf_layout_mcp.core.llm_adapter.requests.post", return_value=mock_resp) as mock_post:
        tr = LLMTranslator(provider="moonshot", api_key="sk-kimi-test")
        assert tr.provider == "kimi"
        assert tr.base_url == "https://api.moonshot.ai/v1"
        out = tr.translate_batch(["Technical Datasheet"], source_lang="English", target_lang="Russian")
        assert out == {"Technical Datasheet": "Технический паспорт"}
        called_url = mock_post.call_args[0][0]
        assert called_url == "https://api.moonshot.ai/v1/chat/completions"


def test_web_studio_end_to_end_bridge_render_and_previews(tmp_path: Path):
    manager = StudioManager(base_dir=str(tmp_path / "studio_jobs"))
    handler_cls = make_bridge_handler(studio=manager, host="127.0.0.1", port=0)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    port = httpd.server_address[1]
    base = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    try:
        # 1. Static HTML/CSS/JS & config
        with urllib.request.urlopen(f"{base}/", timeout=10) as r:
            html = r.read().decode("utf-8")
            assert "Vector PDF Layout Studio" in html
        with urllib.request.urlopen(f"{base}/static/app.js", timeout=10) as r:
            assert r.status == 200
        cfg = _http_json(f"{base}/api/studio/config")
        assert "kimi" in cfg["providers"]

        # 2. Upload PDF
        pdf_bytes = _make_sample_pdf_bytes()
        job = _http_json(
            f"{base}/api/studio/jobs",
            {
                "filename": "cable_sheet.pdf",
                "content_base64": base64.b64encode(pdf_bytes).decode("ascii"),
            },
        )
        job_id = job["job_id"]
        assert job["page_count"] == 1
        assert job["total_segments"] >= 2

        # 3. Generate Browser Chat Bridge prompts with glossary
        prompts = _http_json(
            f"{base}/api/studio/jobs/{job_id}/bridge-prompts",
            {
                "source_lang": "English",
                "target_lang": "Russian",
                "batch_size": 20,
                "glossary": {"Technical Datasheet": "Технический паспорт"},
            },
        )
        assert len(prompts["batches"]) == 1
        batch = prompts["batches"][0]
        assert "Технический паспорт" in batch["prompt"]

        # 4. Import JSON response (wrapped in markdown fence)
        fake_reply = {str(i): f"Перевод {i + 1}" for i in range(len(batch["keys"]))}
        imported = _http_json(
            f"{base}/api/studio/jobs/{job_id}/bridge-import",
            {
                "raw_json": "```json\n" + json.dumps(fake_reply, ensure_ascii=False) + "\n```",
                "batch_keys": batch["keys"],
            },
        )
        assert imported["imported_now"] == len(batch["keys"])
        assert imported["pending_segments"] == 0

        # 5. Render translated PDF
        rendered = _http_json(
            f"{base}/api/studio/jobs/{job_id}/render",
            {"target_lang": "Russian", "mirror_layout": "auto"},
        )
        assert rendered["has_output"] is True
        assert rendered["audit"] is not None

        # 6. Before & After PNG previews
        for kind in ("orig", "translated"):
            with urllib.request.urlopen(f"{base}/api/studio/jobs/{job_id}/preview?kind={kind}&page=1", timeout=10) as r:
                png = r.read()
                assert png.startswith(b"\x89PNG")

        # 7. Download translated PDF and verify translated text + vector drawing intact
        with urllib.request.urlopen(f"{base}/api/studio/jobs/{job_id}/download", timeout=10) as r:
            out_pdf = r.read()
            assert out_pdf.startswith(b"%PDF")
            doc = fitz.open(stream=out_pdf, filetype="pdf")
            text = doc[0].get_text().replace("\xa0", " ")
            assert "Перевод 1" in text
            assert len(doc[0].get_drawings()) >= 1
            doc.close()
    finally:
        httpd.shutdown()
        httpd.server_close()
