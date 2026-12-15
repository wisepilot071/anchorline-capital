"""LLM providers: Anthropic Messages API (primary), OpenAI-compatible chat completions (secondary).

LLMs are analytical components only. They receive no tools; nothing they return is executed.
"""
from __future__ import annotations

import json
import re
import time

import httpx

from anchorline.core.resilience import ErrorClass, ProviderError
from anchorline.providers.base import HttpProvider, LLMProvider, LLMResult, ProviderStatus

_JSON_BLOCK = re.compile(r"\{.*\}", re.S)


def extract_json(text: str) -> dict:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?", "", text).rstrip("`").strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = _JSON_BLOCK.search(text)
        if not m:
            raise ValueError("no JSON object in model output")
        return json.loads(m.group(0))



def _cred_names(name: str, api_key: str, model: str) -> dict:
    """Report missing credentials by their real environment-variable names (never their values)."""
    prefix = {"primary_llm": "PRIMARY_LLM", "secondary_llm": "SECONDARY_LLM"}.get(name, name.upper())
    return {f"{prefix}_API_KEY": api_key, f"{prefix}_MODEL": model}

class AnthropicLLM(HttpProvider, LLMProvider):
    mode = "GENUINE"
    kind = "llm"

    def __init__(self, api_key: str, model: str, name: str = "anthropic", client: httpx.Client | None = None):
        super().__init__(name, _cred_names(name, api_key, model), client or httpx.Client(timeout=httpx.Timeout(90.0, connect=10.0)))
        self.key = api_key
        self.model = model
        self._send_temperature = True

    def complete_json(self, system: str, user: str, *, max_tokens: int = 2000, task: str = "") -> LLMResult:
        body = {"model": self.model, "max_tokens": max_tokens, "system": system,
                "messages": [{"role": "user", "content": user}]}
        if self._send_temperature:
            body["temperature"] = 0
        t0 = time.perf_counter()
        headers = {"x-api-key": self.key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
        try:
            r = self._request("POST", "https://api.anthropic.com/v1/messages", headers=headers, json=body)
        except ProviderError as exc:
            if exc.error_class == ErrorClass.INVALID_INPUT and "temperature" in str(exc):
                self._send_temperature = False
                body.pop("temperature", None)
                r = self._request("POST", "https://api.anthropic.com/v1/messages", headers=headers, json=body)
            else:
                raise
        js = r.json()
        text = "".join(b.get("text", "") for b in js.get("content", []) if b.get("type") == "text")
        u = js.get("usage", {})
        return LLMResult(text=text, provider=self.name, model=js.get("model", self.model),
                         input_tokens=int(u.get("input_tokens", 0)), output_tokens=int(u.get("output_tokens", 0)),
                         latency_ms=int((time.perf_counter() - t0) * 1000), request_id=js.get("id"))

    def health_check(self) -> ProviderStatus:
        try:
            self.complete_json("Reply with JSON only.", '{"ping": true} -> reply {"ok": true}', max_tokens=20)
            self.status.connection_verified = True
        except Exception:  # noqa: BLE001
            self.status.connection_verified = False
        return self.status


class OpenAICompatibleLLM(HttpProvider, LLMProvider):
    mode = "GENUINE"
    kind = "llm"

    def __init__(self, api_key: str, model: str, base_url: str, name: str = "openai_compatible",
                 client: httpx.Client | None = None):
        super().__init__(name, _cred_names(name, api_key, model), client or httpx.Client(timeout=httpx.Timeout(90.0, connect=10.0)))
        self.key, self.model, self.base = api_key, model, base_url.rstrip("/")

    def complete_json(self, system: str, user: str, *, max_tokens: int = 2000, task: str = "") -> LLMResult:
        t0 = time.perf_counter()
        js = self._request("POST", f"{self.base}/chat/completions", headers={"Authorization": f"Bearer {self.key}"},
                           json={"model": self.model, "max_tokens": max_tokens, "temperature": 0,
                                 "response_format": {"type": "json_object"},
                                 "messages": [{"role": "system", "content": system},
                                              {"role": "user", "content": user}]}).json()
        u = js.get("usage", {})
        return LLMResult(text=js["choices"][0]["message"]["content"], provider=self.name,
                         model=js.get("model", self.model), input_tokens=int(u.get("prompt_tokens", 0)),
                         output_tokens=int(u.get("completion_tokens", 0)),
                         latency_ms=int((time.perf_counter() - t0) * 1000), request_id=js.get("id"))

    def health_check(self) -> ProviderStatus:
        try:
            result = self.complete_json("Reply with a JSON object.", 'Return {"ok": true}', max_tokens=512)
            if json.loads(result.text).get("ok") is not True:
                raise ValueError("Invalid JSON health response")
            self.status.connection_verified = True
        except Exception:  # noqa: BLE001
            self.status.connection_verified = False
        return self.status
