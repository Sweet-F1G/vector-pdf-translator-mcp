"""Universal LLM translation adapter (Gemini, OpenAI-compatible, OpenRouter, Ollama)."""

from __future__ import annotations

import json
import os
import re
import time
from typing import Callable, Dict, List, Optional, Sequence

import requests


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
) -> str:
    """Create a strict JSON-array translation prompt preserving technical codes and glossary terms."""
    numbered = {str(i): txt for i, txt in enumerate(items)}
    parts = [
        f"Translate the following technical/document text segments from {source_lang} to {target_lang}.",
        "Rules:",
        "1. Preserve ALL model codes, abbreviations, product marks, standards (ISO, IEC, GOST, TU, ANSI), units, numbers, formulas, emails, and URLs verbatim.",
        "2. Keep translations concise and natural so they fit original layout boxes.",
        "3. Return ONLY a valid JSON object mapping each string index ('0', '1', ...) to its translated string. Do not omit or reorder keys.",
    ]
    if protected_terms:
        parts.append("4. Strictly DO NOT translate or alter these protected tokens: " + ", ".join(protected_terms))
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
        self.provider = (provider or os.getenv("PDF_TRANSLATE_PROVIDER") or self._auto_detect_provider()).lower()
        self.timeout = timeout
        self.model = model
        self.api_key = api_key
        self.base_url = base_url
        self._resolve_credentials()

    def _auto_detect_provider(self) -> str:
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
        if self.provider == "gemini":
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
                "Either set GEMINI_API_KEY / OPENAI_API_KEY / OPENROUTER_API_KEY / OLLAMA_BASE_URL, "
                "or let the connected AI agent translate entries directly in translations_cache.json."
            )

        if self.provider == "gemini":
            if not self.api_key:
                raise ValueError("GEMINI_API_KEY is required for provider='gemini'.")
            url = f"{self.base_url}/models/{self.model}:generateContent?key={self.api_key}"
            payload = {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {
                    "temperature": 0.1,
                    "responseMimeType": "application/json",
                },
            }
            resp = requests.post(url, json=payload, timeout=self.timeout)
            resp.raise_for_status()
            data = resp.json()
            return data["candidates"][0]["content"]["parts"][0]["text"]

        if self.provider in ("openai", "openrouter"):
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
        retries: int = 3,
    ) -> Dict[str, str]:
        """Translate a batch of source strings and return {source: translated}."""
        prompt = build_translation_prompt(items, source_lang, target_lang, glossary, protected_terms)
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
        "translated_now": translated_count,
        "remaining_pending": remaining,
        "total_segments": len(cache),
    }
