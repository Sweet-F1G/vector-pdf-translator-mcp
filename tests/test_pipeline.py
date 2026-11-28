"""End-to-end tests for pdf-layout-mcp core engine, MCP protocol, OpenAPI spec, and LLM adapter."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import fitz

from pdf_layout_mcp.core.auditor import audit_pdf
from pdf_layout_mcp.core.extractor import extract_segments, inspect_pdf, is_protected_or_numeric
from pdf_layout_mcp.core.fonts import verify_font_glyphs
from pdf_layout_mcp.core.llm_adapter import LLMTranslator, translate_cache_file
from pdf_layout_mcp.core.plugins import load_plugins
from pdf_layout_mcp.core.renderer import apply_translations, patch_regions, render_preview
from pdf_layout_mcp.server.http_bridge import generate_openapi_spec
from pdf_layout_mcp.server.mcp_stdio import handle_rpc_message


def _create_sample_vector_pdf(path: Path) -> None:
    """Create a synthetic PDF containing vector graphics, colored banner, and Russian/English text."""
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)

    # Blue header rectangle (vector drawing)
    page.draw_rect(fitz.Rect(40, 40, 555, 90), color=(0, 0.3, 0.6), fill=(0, 0.3, 0.6))
    # Table grid lines (vector drawings)
    page.draw_rect(fitz.Rect(40, 120, 555, 220), color=(0, 0, 0), width=1.0)
    page.draw_line(fitz.Point(250, 120), fitz.Point(250, 220), color=(0, 0, 0), width=1.0)

    # Text on colored banner + table + footer
    page.insert_text(fitz.Point(55, 70), "TECHNICAL CATALOG", fontsize=16, color=(1, 1, 1))
    page.insert_text(fitz.Point(55, 150), "Nominal voltage", fontsize=11, color=(0, 0, 0))
    page.insert_text(fitz.Point(265, 150), "1000 V", fontsize=11, color=(0, 0, 0))
    page.insert_text(fitz.Point(55, 190), "ISO 9001", fontsize=11, color=(0, 0, 0))
    page.insert_text(fitz.Point(55, 280), "Residual footer note", fontsize=10, color=(0, 0, 0))

    doc.save(str(path))
    doc.close()


def test_font_glyph_verification(tmp_path: Path) -> None:
    png_path = tmp_path / "glyphs.png"
    res_mn = verify_font_glyphs(target_lang="mn", output_png=str(png_path))
    assert res_mn["ok"] is True
    assert res_mn["missing_chars"] == []
    assert png_path.exists()

    res_uz = verify_font_glyphs(target_lang="uz")
    assert res_uz["ok"] is True


def test_protected_tokens_filtering() -> None:
    assert is_protected_or_numeric("1000 V") is False  # contains alpha V outside pure symbols
    assert is_protected_or_numeric("123.45") is True
    assert is_protected_or_numeric("10x2x0.5") is True
    assert is_protected_or_numeric("ISO 9001") is True
    assert is_protected_or_numeric("IEC 60227") is True
    assert is_protected_or_numeric("https://example.com") is True
    assert is_protected_or_numeric("Nominal voltage") is False


def test_full_layout_preserving_pipeline_and_patch(tmp_path: Path) -> None:
    src_pdf = tmp_path / "source.pdf"
    out_pdf = tmp_path / "translated.pdf"
    cache_json = tmp_path / "translations_cache.json"
    _create_sample_vector_pdf(src_pdf)

    # Record original vector drawing count
    orig_doc = fitz.open(str(src_pdf))
    orig_drawings_count = len(orig_doc[0].get_drawings())
    orig_doc.close()

    # 1. Inspect
    meta = inspect_pdf(str(src_pdf))
    assert meta["page_count"] == 1

    # 2. Extract
    ext = extract_segments(str(src_pdf), str(cache_json))
    assert ext["total_unique_segments"] >= 3

    # 3. Populate translations intentionally leaving "Residual footer note" untranslated
    cache = json.loads(cache_json.read_text(encoding="utf-8"))
    for key in list(cache.keys()):
        if "TECHNICAL CATALOG" in key:
            cache[key] = "TEXNIKA KATALOGI Oʻzbek ӨөҮү"
        elif "Nominal voltage" in key:
            cache[key] = "Nominal kuchlanish"
    cache_json.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")

    # 4. Apply translations
    app = apply_translations(str(src_pdf), str(out_pdf), str(cache_json))
    assert app["replaced_blocks"] + app["replaced_lines"] >= 2

    # Verify vector drawings preserved and translated text inserted
    tr_doc = fitz.open(str(out_pdf))
    tr_drawings_count = len(tr_doc[0].get_drawings())
    tr_text = " ".join(tr_doc[0].get_text().split())
    tr_doc.close()

    assert tr_drawings_count == orig_drawings_count
    assert "TEXNIKA KATALOGI Oʻzbek ӨөҮү" in tr_text
    assert "Nominal kuchlanish" in tr_text
    assert "ISO 9001" in tr_text
    assert "TECHNICAL CATALOG" not in tr_text

    # 5. Audit catches the intentionally skipped footer line
    audit_res = audit_pdf(str(src_pdf), str(out_pdf))
    assert audit_res["total_residual_lines"] >= 1
    residual_item = next(
        item for item in audit_res["findings"][0]["items"] if "Residual footer note" in item["text"]
    )

    # 6. Surgical patch fixes ONLY that bbox
    patch_res = patch_regions(
        str(out_pdf),
        patches=[
            {
                "page_index": 0,
                "rect": residual_item["bbox"],
                "text": "Izoh: tarjima qilindi",
                "size": residual_item["size"],
            }
        ],
    )
    assert patch_res["patches_applied"] == 1

    audit_after = audit_pdf(str(src_pdf), str(out_pdf))
    remaining_texts = [
        it["text"]
        for page_hit in audit_after["findings"]
        for it in page_hit["items"]
    ]
    assert not any("Residual footer note" in t for t in remaining_texts)

    # 7. Preview PNG
    prev = render_preview(str(out_pdf), [0], str(tmp_path / "previews"))
    assert Path(prev["rendered"][0]["png_path"]).exists()


def test_mcp_jsonrpc_handshake_and_tools() -> None:
    init_resp = handle_rpc_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init_resp is not None
    assert init_resp["result"]["serverInfo"]["name"] == "pdf-layout-mcp"

    # Notification returns None
    notif_resp = handle_rpc_message({"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert notif_resp is None

    list_resp = handle_rpc_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert list_resp is not None
    tool_names = {t["name"] for t in list_resp["result"]["tools"]}
    assert {"pdf_inspect", "pdf_verify_font", "pdf_extract_segments", "pdf_apply_translations", "pdf_audit", "pdf_patch_regions"} <= tool_names

    call_resp = handle_rpc_message({
        "jsonrpc": "2.0",
        "id": 3,
        "method": "tools/call",
        "params": {"name": "pdf_verify_font", "arguments": {"target_lang": "mn"}},
    })
    assert call_resp is not None
    assert call_resp["result"]["isError"] is False
    parsed = json.loads(call_resp["result"]["content"][0]["text"])
    assert parsed["ok"] is True


def test_openapi_spec_generation() -> None:
    spec = generate_openapi_spec(host="127.0.0.1", port=8765)
    assert spec["openapi"] == "3.1.0"
    assert "/tools/pdf_apply_translations" in spec["paths"]


def test_llm_adapter_mocked_gemini_and_openai(tmp_path: Path) -> None:
    cache_path = tmp_path / "cache.json"
    cache_path.write_text(json.dumps({"Hello world": "", "Cable": ""}), encoding="utf-8")

    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = {
        "candidates": [
            {"content": {"parts": [{"text": json.dumps({"0": "Salom dunyo", "1": "Kabel"})}]}}
        ]
    }

    with patch("pdf_layout_mcp.core.llm_adapter.requests.post", return_value=mock_resp) as post_mock:
        res = translate_cache_file(
            str(cache_path),
            source_lang="English",
            target_lang="Uzbek",
            provider="gemini",
            api_key="test-key",
        )
        assert post_mock.called
        assert res["translated_now"] == 2
        assert res["remaining_pending"] == 0

    updated = json.loads(cache_path.read_text(encoding="utf-8"))
    assert updated["Hello world"] == "Salom dunyo"
    assert updated["Cable"] == "Kabel"

    # Also verify OpenAI parser path
    openai_mock = MagicMock()
    openai_mock.raise_for_status.return_value = None
    openai_mock.json.return_value = {
        "choices": [{"message": {"content": json.dumps({"0": "Salom"})}}]
    }
    tr = LLMTranslator(provider="openai", api_key="sk-test", model="gpt-4o-mini")
    with patch("pdf_layout_mcp.core.llm_adapter.requests.post", return_value=openai_mock):
        out = tr.translate_batch(["Hello"], "English", "Uzbek")
        assert out == {"Hello": "Salom"}


def test_open_core_plugin_registry_defaults() -> None:
    plugins = load_plugins()
    assert plugins["mode"] == "open-core"
    assert plugins["layout_plugin"].name == "open-core-baseline"
    assert plugins["visual_qa_plugin"].name == "open-core-manual-preview"
