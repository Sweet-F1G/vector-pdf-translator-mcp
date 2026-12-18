"""Universal LLM translation adapter with Arabic dialect support and RTL technical rules."""

from __future__ import annotations

import json
import os
import re
import time
from typing import Callable, Dict, Optional, Sequence

from .fonts import is_rtl_language

import requests

ARABIC_DIALECT_GUIDES: Dict[str, str] = {
    "msa": "Modern Standard Arabic (اللغة العربية الفصحى — MSA). Formal, authoritative terminology standard for technical, legal, and official enterprise/B2G documents.",
    "egyptian": "Egyptian Arabic (العامية المصرية — Masri). Natural Cairo Egyptian phrasing while preserving technical parameters and standard codes verbatim.",
    "gulf": "Gulf / Khaleeji Arabic (اللهجة الخليجية — UAE/Saudi/Qatar/Kuwait). Gulf business/commercial phrasing aligned with GCC standards.",
    "levantine": "Levantine Arabic (اللهجة الشامية — Jordan/Lebanon/Syria/Palestine). Clear Levantine regional phrasing while keeping technical terms accurate.",
    "maghrebi": "Maghrebi Arabic (اللهجة المغاربية — Morocco/Algeria/Tunisia). Regional North African phrasing appropriate for local technical/commercial usage.",
}

_DIALECT_ALIASES: Dict[str, str] = {
    "fusha": "msa",
    "fus'ha": "msa",
    "standard": "msa",
    "فصحى": "msa",
    "литературный": "msa",
    "eg": "egyptian",
    "masri": "egyptian",
    "egypt": "egyptian",
    "египетский": "egyptian",
    "مصري": "egyptian",
    "khaleeji": "gulf",
    "gcc": "gulf",
    "залив": "gulf",
    "персидского залива": "gulf",
    "خليجي": "gulf",
    "levant": "levantine",
    "shami": "levantine",
    "левантийский": "levantine",
    "شامي": "levantine",
    "maghreb": "maghrebi",
    "darija": "maghrebi",
    "магрибский": "maghrebi",
    "مغاربي": "maghrebi",
}


def normalize_arabic_dialect(dialect: Optional[str]) -> Optional[str]:
    """Normalize Arabic dialect identifier to canonical key or return custom description."""
    if not dialect:
        return None
    low = dialect.strip().lower()
    if low in ARABIC_DIALECT_GUIDES:
        return low
    return _DIALECT_ALIASES.get(low, dialect.strip())


def _strip_json_fences(raw_text: str) -> str:
    text = raw_text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def build_translation_prompt(
    items: Sequence[str],
    source_lang: str,
    target_lang: str,
    glossary: Optional[Dict[str, str]] = None,
    protected_terms: Optional[Sequence[str]] = None,
    dialect: Optional[str] = None,
) -> str:
    """Create a strict JSON-array translation prompt preserving codes, dialect register, and RTL BiDi order."""
    numbered = {str(i): txt for i, txt in enumerate(items)}
    parts = [
        f"Translate the following technical/document text segments from {source_lang} to {target_lang}.",
        "Rules:",
        "1. Preserve ALL model codes, abbreviations, product marks, standards (ISO, IEC, GOST, TU, ANSI), units, numbers, formulas, emails, and URLs verbatim.",
        "2. Keep translations concise and natural so they fit original layout boxes.",
        "3. Return ONLY a valid JSON object mapping each string index ('0', '1', ...) to its translated string. Do not omit or reorder keys.",
    ]

    norm_dialect = normalize_arabic_dialect(dialect)
    is_arabic = target_lang.strip().lower() in {"ar", "ara", "arabic", "арабский"} or target_lang.strip().lower().startswith("ar-")
    if is_arabic or norm_dialect:
        dialect_key = norm_dialect or "msa"
        dialect_desc = ARABIC_DIALECT_GUIDES.get(dialect_key, f"Arabic dialect: {dialect_key}")
        parts.append(f"Arabic Dialect & Register Requirement: Translate strictly using {dialect_desc}")

    if is_rtl_language(target_lang):
        parts.append(
            "RTL / BiDi Rules: Write text in standard logical Unicode order for Right-to-Left reading. "
            "NEVER manually reverse letters or digits (keep numbers like '1000', units like 'mm2'/'V'/'kV', "
            "and Latin/Cyrillic codes like 'ISO 9001' in standard Left-to-Right logical form inside RTL sentences)."
        )

    if protected_terms:
        parts.append("Protected tokens (strictly DO NOT translate or alter): " + ", ".join(protected_terms))
    if glossary:
        glossary_lines = "\n".join(f"  - {k} -> {v}" for k, v in glossary.items())
        parts.append(f"Mandatory glossary:\n{glossary_lines}")

    parts.append("Input JSON:\n" + json.dumps(numbered, ensure_ascii=False, indent=2))
    return "\n\n".join(parts)


class LLMTranslator:
    """Provider-agnostic batch translator for translations_cache.json."""

    def __init__(
        self,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        timeout: int = 90,
    ) -> None:
        raw_provider = (provider or os.getenv("PDF_TRANSLATE_PROVIDER") or self._auto_detect_provider()).lower()
        self.provider = "kimi" if raw_provider == "moonshot" else raw_provider
        self.timeout = timeout
        self.model = model
        self.api_key = api_key
        self.base_url = base_url
        self._resolve_credentials()

    def _auto_detect_provider(self) -> str:
        if os.getenv("KIMI_API_KEY") or os.getenv("MOONSHOT_API_KEY"):
            return "kimi"
        if os.getenv("GEMINI_API_KEY"):
            return "gemini"
        if os.getenv("OPENROUTER_API_KEY"):
            return "openrouter"
        if os.getenv("OPENAI_API_KEY"):
            return "openai"
        if os.getenv("OLLAMA_BASE_URL"):
            return "ollama"
        return "manual"

    def _resolve_credentials(self) -> None:
        if self.provider == "kimi":
            self.api_key = self.api_key or os.getenv("KIMI_API_KEY") or os.getenv("MOONSHOT_API_KEY", "")
            self.model = self.model or os.getenv("KIMI_MODEL") or os.getenv("MOONSHOT_MODEL", "kimi-k2.5")
            self.base_url = (
                self.base_url
                or os.getenv("KIMI_BASE_URL")
                or os.getenv("MOONSHOT_BASE_URL")
                or "https://api.moonshot.ai/v1"
            ).rstrip("/")
        elif self.provider == "gemini":
            self.api_key = self.api_key or os.getenv("GEMINI_API_KEY", "")
            self.model = self.model or os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
            self.base_url = self.base_url or "https://generativelanguage.googleapis.com/v1beta"
        elif self.provider == "openrouter":
            self.api_key = self.api_key or os.getenv("OPENROUTER_API_KEY", "")
            self.model = self.model or os.getenv("OPENROUTER_MODEL", "google/gemini-2.5-flash")
            self.base_url = self.base_url or "https://openrouter.ai/api/v1"
        elif self.provider == "openai":
            self.api_key = self.api_key or os.getenv("OPENAI_API_KEY", "")
            self.model = self.model or os.getenv("OPENAI_MODEL", "gpt-4o-mini")
            self.base_url = (self.base_url or os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")).rstrip("/")
        elif self.provider == "ollama":
            self.model = self.model or os.getenv("OLLAMA_MODEL", "qwen2.5:14b")
            self.base_url = (self.base_url or os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")).rstrip("/")

    def _call_provider(self, prompt: str) -> str:
        if self.provider == "manual":
            raise RuntimeError(
                "No LLM API credentials detected (provider='manual'). "
                "Either set KIMI_API_KEY / MOONSHOT_API_KEY / GEMINI_API_KEY / OPENAI_API_KEY / OPENROUTER_API_KEY / OLLAMA_BASE_URL, "
                "or use Browser Chat Bridge / connected AI agent to translate entries directly."
            )

        if self.provider == "gemini":
            if not self.api_key:
                raise ValueError("GEMINI_API_KEY is required for provider='gemini'.")
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
            headers = {
                "x-goog-api-key": self.api_key,
                "Content-Type": "application/json",
            }
            payload = {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {
                    "temperature": 0.1,
                    "responseMimeType": "application/json",
                },
            }
            resp = requests.post(url, headers=headers, json=payload, timeout=self.timeout)
            resp.raise_for_status()
            data = resp.json()
            return data["candidates"][0]["content"]["parts"][0]["text"]

        if self.provider in ("kimi", "openai", "openrouter"):
            if not self.api_key and "localhost" not in (self.base_url or "") and "127.0.0.1" not in (self.base_url or ""):
                raise ValueError(f"API key is required for provider='{self.provider}'.")
            url = f"{self.base_url}/chat/completions"
            headers = {"Content-Type": "application/json"}
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
            payload = {
                "model": self.model,
                "temperature": 0.1,
                "messages": [
                    {"role": "system", "content": "You are a precise technical document translator returning valid JSON only."},
                    {"role": "user", "content": prompt},
                ],
                "response_format": {"type": "json_object"},
            }
            resp = requests.post(url, headers=headers, json=payload, timeout=self.timeout)
            resp.raise_for_status()
            data = resp.json()
            return data["choices"][0]["message"]["content"]

        if self.provider == "ollama":
            url = f"{self.base_url}/api/chat"
            payload = {
                "model": self.model,
                "stream": False,
                "format": "json",
                "options": {"temperature": 0.1},
                "messages": [
                    {"role": "system", "content": "You are a precise technical document translator returning valid JSON only."},
                    {"role": "user", "content": prompt},
                ],
            }
            resp = requests.post(url, json=payload, timeout=self.timeout)
            resp.raise_for_status()
            data = resp.json()
            return data["message"]["content"]

        raise ValueError(f"Unsupported provider: {self.provider}")

    def translate_batch(
        self,
        items: Sequence[str],
        source_lang: str,
        target_lang: str,
        glossary: Optional[Dict[str, str]] = None,
        protected_terms: Optional[Sequence[str]] = None,
        dialect: Optional[str] = None,
        retries: int = 3,
    ) -> Dict[str, str]:
        """Translate a batch of source strings and return {source: translated}."""
        prompt = build_translation_prompt(
            items,
            source_lang,
            target_lang,
            glossary=glossary,
            protected_terms=protected_terms,
            dialect=dialect,
        )
        last_err: Optional[Exception] = None

        for attempt in range(retries):
            try:
                raw = self._call_provider(prompt)
                parsed = json.loads(_strip_json_fences(raw))
                result: Dict[str, str] = {}
                for i, src in enumerate(items):
                    val = parsed.get(str(i))
                    if isinstance(val, str) and val.strip():
                        result[src] = val.strip()
                return result
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                if attempt < retries - 1:
                    time.sleep(1.5 * (attempt + 1))

        raise RuntimeError(f"Batch translation failed after {retries} attempts: {last_err}")


def detect_configured_providers() -> Dict[str, Dict[str, object]]:
    """Return environment readiness status for every supported LLM provider."""
    return {
        "kimi": {
            "ready": bool(os.getenv("KIMI_API_KEY") or os.getenv("MOONSHOT_API_KEY")),
            "default_model": os.getenv("KIMI_MODEL") or os.getenv("MOONSHOT_MODEL", "kimi-k2.5"),
            "base_url": os.getenv("KIMI_BASE_URL") or os.getenv("MOONSHOT_BASE_URL", "https://api.moonshot.ai/v1"),
            "label": "Kimi / Moonshot AI",
        },
        "gemini": {
            "ready": bool(os.getenv("GEMINI_API_KEY")),
            "default_model": os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
            "base_url": "https://generativelanguage.googleapis.com/v1beta",
            "label": "Google Gemini",
        },
        "openai": {
            "ready": bool(os.getenv("OPENAI_API_KEY")),
            "default_model": os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
            "base_url": os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1"),
            "label": "OpenAI / Compatible",
        },
        "openrouter": {
            "ready": bool(os.getenv("OPENROUTER_API_KEY")),
            "default_model": os.getenv("OPENROUTER_MODEL", "google/gemini-2.5-flash"),
            "base_url": "https://openrouter.ai/api/v1",
            "label": "OpenRouter",
        },
        "ollama": {
            "ready": bool(os.getenv("OLLAMA_BASE_URL")),
            "default_model": os.getenv("OLLAMA_MODEL", "qwen2.5:14b"),
            "base_url": os.getenv("OLLAMA_BASE_URL", "http://localhost:11434"),
            "label": "Ollama (Local)",
        },
    }


def translate_cache_file(
    cache_path: str,
    source_lang: str,
    target_lang: str,
    provider: Optional[str] = None,
    model: Optional[str] = None,
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    glossary: Optional[Dict[str, str]] = None,
    protected_terms: Optional[Sequence[str]] = None,
    dialect: Optional[str] = None,
    batch_size: int = 25,
    on_batch: Optional[Callable[[int, int], None]] = None,
) -> Dict[str, object]:
    """Translate all empty entries in translations_cache.json with incremental persistence."""
    with open(cache_path, "r", encoding="utf-8") as f:
        cache: Dict[str, str] = json.load(f)

    pending = [k for k, v in cache.items() if not str(v).strip()]
    if not pending:
        return {
            "cache_path": os.path.abspath(cache_path),
            "provider": provider or "none",
            "dialect": normalize_arabic_dialect(dialect),
            "translated_now": 0,
            "remaining_pending": 0,
            "total_segments": len(cache),
        }

    translator = LLMTranslator(provider=provider, model=model, api_key=api_key, base_url=base_url)
    translated_count = 0

    for start in range(0, len(pending), batch_size):
        chunk = pending[start : start + batch_size]
        mapping = translator.translate_batch(
            chunk,
            source_lang=source_lang,
            target_lang=target_lang,
            glossary=glossary,
            protected_terms=protected_terms,
            dialect=dialect,
        )
        for k, v in mapping.items():
            cache[k] = v
            translated_count += 1

        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False, indent=2)

        if on_batch:
            on_batch(min(start + batch_size, len(pending)), len(pending))

    remaining = sum(1 for v in cache.values() if not str(v).strip())
    return {
        "cache_path": os.path.abspath(cache_path),
        "provider": translator.provider,
        "model": translator.model,
        "dialect": normalize_arabic_dialect(dialect),
        "translated_now": translated_count,
        "remaining_pending": remaining,
        "total_segments": len(cache),
    }
