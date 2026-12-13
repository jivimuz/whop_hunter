"""Adaptable multi-provider AI intelligence layer (Anthropic, Gemini, OmniRoute, OpenAI-compatible, and deterministic fallback)."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

import httpx

from .config import Config

logger = logging.getLogger("whop_hunter.ai")


@dataclass
class AIResponse:
    provider: str
    model: str
    tier: str
    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_usd: float = 0.0
    fallback_used: bool = False


class AIProviderRouter:
    """Routes AI requests by task complexity tier to the configured LLM provider."""

    SUPPORTED_PROVIDERS = ("anthropic", "gemini", "omniroute", "openai_compatible", "heuristic")

    def __init__(self, config: Config) -> None:
        self.config = config
        self.default_provider = str(config.get("ai.default_provider", "heuristic")).lower()

    def resolve_provider(self, preferred: str | None = None) -> tuple[str, dict[str, Any], str | None]:
        """Resolve active provider, settings, and API key from environment."""
        provider_name = (preferred or self.default_provider or "heuristic").lower()
        if provider_name == "heuristic":
            return "heuristic", {}, None

        providers_cfg = self.config.get("ai.providers", {}) or {}
        prov_cfg = providers_cfg.get(provider_name, {})
        api_key = self.config.get_secret(prov_cfg.get("api_key_env"))
        if not api_key:
            logger.info(
                "No API key configured for provider '%s' (env %s); falling back to deterministic heuristic mode.",
                provider_name,
                prov_cfg.get("api_key_env"),
            )
            return "heuristic", {}, None
        return provider_name, prov_cfg, api_key

    def complete(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        tier: str = "fast",
        provider: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        expect_json: bool = False,
    ) -> AIResponse:
        """Execute a completion using the complexity-appropriate model or graceful fallback."""
        active_provider, prov_cfg, api_key = self.resolve_provider(provider)
        if active_provider == "heuristic" or not api_key:
            return AIResponse(
                provider="heuristic",
                model="deterministic-local",
                tier=tier,
                text="",
                fallback_used=True,
            )

        models = prov_cfg.get("models", {})
        model_name = models.get(tier) or models.get("fast") or "default"
        temp = float(temperature if temperature is not None else prov_cfg.get("temperature", 0.3))
        tokens = int(max_tokens if max_tokens is not None else prov_cfg.get("max_tokens", 2048))
        endpoint = str(prov_cfg.get("endpoint", ""))

        try:
            if active_provider == "anthropic":
                return self._call_anthropic(
                    endpoint=endpoint or "https://api.anthropic.com/v1/messages",
                    api_key=api_key,
                    model=model_name,
                    tier=tier,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    temperature=temp,
                    max_tokens=tokens,
                )
            if active_provider == "gemini":
                return self._call_gemini(
                    endpoint=endpoint or "https://generativelanguage.googleapis.com/v1beta",
                    api_key=api_key,
                    model=model_name,
                    tier=tier,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    temperature=temp,
                    max_tokens=tokens,
                    expect_json=expect_json,
                )
            if active_provider in ("omniroute", "openai_compatible"):
                return self._call_openai_compatible(
                    provider_name=active_provider,
                    endpoint=endpoint or "https://api.openai.com/v1/chat/completions",
                    api_key=api_key,
                    model=model_name,
                    tier=tier,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    temperature=temp,
                    max_tokens=tokens,
                    expect_json=expect_json,
                )
        except Exception as exc:
            logger.warning("AI provider '%s' call failed (%s); falling back to heuristic mode.", active_provider, exc)
            return AIResponse(
                provider="heuristic",
                model="deterministic-local",
                tier=tier,
                text="",
                fallback_used=True,
            )

        return AIResponse(
            provider="heuristic",
            model="deterministic-local",
            tier=tier,
            text="",
            fallback_used=True,
        )

    def _call_anthropic(
        self,
        *,
        endpoint: str,
        api_key: str,
        model: str,
        tier: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        max_tokens: int,
    ) -> AIResponse:
        headers = {
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        payload = {
            "model": model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        resp = httpx.post(endpoint, headers=headers, json=payload, timeout=45.0)
        resp.raise_for_status()
        data = resp.json()
        blocks = data.get("content", [])
        text = "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text")
        usage = data.get("usage", {})
        in_tok = int(usage.get("input_tokens", 0))
        out_tok = int(usage.get("output_tokens", 0))
        return AIResponse(
            provider="anthropic",
            model=model,
            tier=tier,
            text=text.strip(),
            input_tokens=in_tok,
            output_tokens=out_tok,
            estimated_cost_usd=round((in_tok * 3e-6) + (out_tok * 15e-6), 6),
        )

    def _call_gemini(
        self,
        *,
        endpoint: str,
        api_key: str,
        model: str,
        tier: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        max_tokens: int,
        expect_json: bool,
    ) -> AIResponse:
        url = f"{endpoint.rstrip('/')}/models/{model}:generateContent"
        gen_cfg: dict[str, Any] = {
            "temperature": temperature,
            "maxOutputTokens": max_tokens,
        }
        if expect_json:
            gen_cfg["responseMimeType"] = "application/json"
        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": gen_cfg,
        }
        resp = httpx.post(url, params={"key": api_key}, json=payload, timeout=45.0)
        resp.raise_for_status()
        data = resp.json()
        candidates = data.get("candidates", [])
        parts = candidates[0].get("content", {}).get("parts", []) if candidates else []
        text = "\n".join(p.get("text", "") for p in parts if "text" in p)
        usage = data.get("usageMetadata", {})
        in_tok = int(usage.get("promptTokenCount", 0))
        out_tok = int(usage.get("candidatesTokenCount", 0))
        return AIResponse(
            provider="gemini",
            model=model,
            tier=tier,
            text=text.strip(),
            input_tokens=in_tok,
            output_tokens=out_tok,
            estimated_cost_usd=round((in_tok * 1.25e-6) + (out_tok * 5e-6), 6),
        )

    def _call_openai_compatible(
        self,
        *,
        provider_name: str,
        endpoint: str,
        api_key: str,
        model: str,
        tier: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        max_tokens: int,
        expect_json: bool,
    ) -> AIResponse:
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": model,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if expect_json:
            payload["response_format"] = {"type": "json_object"}
        resp = httpx.post(endpoint, headers=headers, json=payload, timeout=45.0)
        resp.raise_for_status()
        data = resp.json()
        choices = data.get("choices", [])
        text = choices[0].get("message", {}).get("content", "") if choices else ""
        usage = data.get("usage", {})
        in_tok = int(usage.get("prompt_tokens", 0))
        out_tok = int(usage.get("completion_tokens", 0))
        return AIResponse(
            provider=provider_name,
            model=model,
            tier=tier,
            text=(text or "").strip(),
            input_tokens=in_tok,
            output_tokens=out_tok,
            estimated_cost_usd=round((in_tok * 2.5e-6) + (out_tok * 10e-6), 6),
        )

    @staticmethod
    def parse_json_safely(text: str) -> Any | None:
        if not text:
            return None
        cleaned = text.strip()
        if cleaned.startswith("```"):
            lines = cleaned.splitlines()
            if len(lines) >= 3:
                cleaned = "\n".join(lines[1:-1]).strip()
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            start = cleaned.find("{")
            end = cleaned.rfind("}")
            if start != -1 and end != -1 and end > start:
                try:
                    return json.loads(cleaned[start : end + 1])
                except json.JSONDecodeError:
                    return None
            return None
