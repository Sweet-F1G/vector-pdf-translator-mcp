"""Extension interfaces (Protocols) separating the public Open-Core engine from private Pro plugins."""

from __future__ import annotations

import importlib
import os
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Protocol, Sequence, runtime_checkable


@dataclass
class TextRegion:
    """Normalized layout region extracted from a PDF page."""

    page_index: int
    bbox: List[float]
    text: str
    fontsize: float
    is_bold: bool
    color: int
    rotation: float = 0.0
    region_type: str = "paragraph"  # paragraph | table_cell | header | callout


@runtime_checkable
class LayoutPlugin(Protocol):
    """Contract for advanced layout segmentation (tables, rotated callouts, OCR scans)."""

    name: str

    def refine_regions(self, page: Any, baseline_regions: Sequence[TextRegion]) -> List[TextRegion]:
        """Split merged table columns, detect rotated schematic labels, or run OCR on scanned pages."""
        ...


@runtime_checkable
class VisualQAPlugin(Protocol):
    """Contract for automated multimodal VLM overlap/overflow inspection."""

    name: str

    def evaluate_render(self, original_png: str, translated_png: str) -> Dict[str, Any]:
        """Inspect before/after renders for bbox collisions, clipped lines, or font glitches."""
        ...


class BaselineLayoutPlugin:
    """Open-Core default: preserves PyMuPDF block/line regions as extracted."""

    name = "open-core-baseline"

    def refine_regions(self, page: Any, baseline_regions: Sequence[TextRegion]) -> List[TextRegion]:
        return list(baseline_regions)


class BaselineVisualQAPlugin:
    """Open-Core default: delegates visual QA to the host AI agent via PNG preview."""

    name = "open-core-manual-preview"

    def evaluate_render(self, original_png: str, translated_png: str) -> Dict[str, Any]:
        return {
            "plugin": self.name,
            "automated_vlm_qa": False,
            "message": "Automated VLM collision detection requires a private VisualQAPlugin; inspect PNGs via agent.",
            "original_png": original_png,
            "translated_png": translated_png,
        }


def load_plugins(module_path: Optional[str] = None) -> Dict[str, Any]:
    """Load optional Pro plugins from `PDF_LAYOUT_PLUGIN_MODULE` or fall back to Open-Core baselines."""
    target = module_path or os.getenv("PDF_LAYOUT_PLUGIN_MODULE", "").strip()
    layout_plugin: LayoutPlugin = BaselineLayoutPlugin()
    visual_plugin: VisualQAPlugin = BaselineVisualQAPlugin()

    if target:
        mod = importlib.import_module(target)
        if hasattr(mod, "get_layout_plugin"):
            layout_plugin = mod.get_layout_plugin()
        if hasattr(mod, "get_visual_qa_plugin"):
            visual_plugin = mod.get_visual_qa_plugin()

    return {
        "mode": "pro-extension" if target else "open-core",
        "layout_plugin": layout_plugin,
        "visual_qa_plugin": visual_plugin,
    }
