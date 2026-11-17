"""Pluggable Zero-Dependency BYOK LLM Provider Layer with Live Model Validation.

Supports BYOK & Local Providers (Zero Offline Demo Fallbacks, Zero Hardcoded Model Rot):
  - Google (`gemini` — Gemini / Google Hydrogen / Generative Language API)
  - Anthropic (`anthropic` — Claude Messages API)
  - OpenAI (`openai` — Chat Completions API)
  - Local Ollama / OpenAI-compatible localhost (`local`)
"""

from __future__ import annotations
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import ssl
import time
from typing import Callable, Dict, List, Literal, Optional, Tuple
import urllib.error
import urllib.request

from .workspace import atomic_write_json

ProviderName = Literal["auto", "anthropic", "gemini", "openai", "local"]
TaskTier = Literal["deep", "fast"]

VALID_PROVIDERS = ("anthropic", "gemini", "openai", "local")


class BYOKRequiredError(RuntimeError):
    """Raised when an editorial pass is requested before a BYOK API key and model ID are configured."""


class LLMProviderError(RuntimeError):
    """Raised when a configured LLM provider returns an HTTP/network error or invalid JSON."""


@dataclass
class LLMConfig:
    provider: ProviderName = "auto"
    model: Optional[str] = None
    api_key: Optional[str] = None
    local_url: str = "http://127.0.0.1:11434/v1/chat/completions"
    timeout: float = 120.0

    def resolved_provider(self) -> str:
        """Determines the active BYOK provider from explicit config or environment variables."""
        if self.provider in VALID_PROVIDERS:
            return self.provider
        env_prov = os.environ.get("STUDIO_LLM_PROVIDER", "").strip().lower()
        if env_prov in VALID_PROVIDERS:
            return env_prov
        if self.api_key:
            key = self.api_key.strip()
            if key.startswith("sk-ant-"):
                return "anthropic"
            if key.startswith("sk-"):
                return "openai"
            return "gemini"
        if os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
            return "gemini"
        if os.environ.get("ANTHROPIC_API_KEY"):
            return "anthropic"
        if os.environ.get("OPENAI_API_KEY"):
            return "openai"
        if os.environ.get("STUDIO_LOCAL_LLM_URL"):
            return "local"
        return "gemini"

    def resolved_model(self, task_tier: TaskTier = "deep") -> str:
        """Returns the exact model ID configured by the writer (never silently substitutes a different model)."""
        _ = task_tier
        configured = (self.model or "").strip() or os.environ.get("STUDIO_LLM_MODEL", "").strip()
        return configured

    def resolved_api_key(self) -> Optional[str]:
        if self.api_key and self.api_key.strip():
            return self.api_key.strip()
        prov = self.resolved_provider()
        if prov == "anthropic":
            return os.environ.get("ANTHROPIC_API_KEY")
        if prov == "gemini":
            return os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if prov == "openai":
            return os.environ.get("OPENAI_API_KEY")
        return None

    def is_configured(self) -> bool:
        """Returns True if both a Model ID and a valid BYOK key (or local endpoint) are configured."""
        if not self.resolved_model():
            return False
        prov = self.resolved_provider()
        if prov == "local":
            return bool(
                self.provider == "local"
                or os.environ.get("STUDIO_LLM_PROVIDER", "").strip().lower() == "local"
                or os.environ.get("STUDIO_LOCAL_LLM_URL")
            )
        return bool(self.resolved_api_key())

    def to_public_dict(self) -> dict:
        prov = self.resolved_provider()
        key = self.resolved_api_key()
        configured = self.is_configured()
        active_model = self.resolved_model("deep")
        return {
            "configured_provider": self.provider,
            "configured_model": self.model or "",
            "active_provider": prov,
            "model": active_model,
            "active_model": active_model,
            "fast_tier_model": active_model,
            "is_configured": configured,
            "has_api_key": bool(key),
            "masked_api_key": (f"{key[:4]}…{key[-4:]}" if key and len(key) > 8 else ("***" if key else None)),
            "local_url": self.local_url,
            "available_providers": list(VALID_PROVIDERS),
        }


def load_llm_config(workspace_dir: Optional[Path] = None) -> LLMConfig:
    """Loads persisted LLMConfig from `<workspace>/studio-config.json` merged with environment variables."""
    cfg = LLMConfig(
        local_url=os.environ.get("STUDIO_LOCAL_LLM_URL", "http://127.0.0.1:11434/v1/chat/completions")
    )
    if workspace_dir:
        cfg_path = Path(workspace_dir) / "studio-config.json"
        if cfg_path.exists():
            try:
                raw = json.loads(cfg_path.read_text(encoding="utf-8"))
                llm_raw = raw.get("llm", raw)
                if llm_raw.get("provider") in ("auto", "anthropic", "gemini", "openai", "local"):
                    cfg.provider = llm_raw["provider"]
                if llm_raw.get("model") is not None:
                    cfg.model = str(llm_raw["model"]).strip() or None
                if llm_raw.get("api_key"):
                    cfg.api_key = str(llm_raw["api_key"]).strip()
                if llm_raw.get("local_url"):
                    cfg.local_url = str(llm_raw["local_url"]).strip()
            except Exception:
                pass
    return cfg


def save_llm_config(workspace_dir: Path, config: LLMConfig) -> LLMConfig:
    """Saves LLMConfig to `<workspace>/studio-config.json` atomically with restricted 0600 permissions."""
    cfg_path = Path(workspace_dir) / "studio-config.json"
    existing: dict = {}
    if cfg_path.exists():
        try:
            existing = json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
    existing["llm"] = {
        "provider": config.provider,
        "model": config.model,
        "local_url": config.local_url,
    }
    if config.api_key:
        existing["llm"]["api_key"] = config.api_key
    atomic_write_json(cfg_path, existing)
    try:
        os.chmod(cfg_path, 0o600)
    except OSError:
        pass
    return config


def extract_json_object(raw_text: str) -> Optional[dict]:
    """Extracts a JSON object from an LLM completion string, trying direct parse before stripping fences."""
    if not raw_text:
        return None
    cleaned = raw_text.strip()
    try:
        direct = json.loads(cleaned)
        if isinstance(direct, dict):
            return direct
    except Exception:
        pass
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, re.DOTALL)
    if fence_match:
        cleaned = fence_match.group(1)
    else:
        first_brace = cleaned.find("{")
        last_brace = cleaned.rfind("}")
        if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
            cleaned = cleaned[first_brace : last_brace + 1]
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _http_get_json(
    url: str,
    headers: Dict[str, str],
    timeout: float = 10.0,
) -> Tuple[Optional[dict], Optional[str], int]:
    req = urllib.request.Request(url, headers=headers, method="GET")
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            body = resp.read().decode("utf-8")
            return json.loads(body), None, resp.status
    except urllib.error.HTTPError as e:
        err_body = ""
        try:
            err_body = e.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        return None, f"HTTP {e.code}: {err_body or e.reason}", e.code
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as e:
        return None, str(e), 0


def _http_post_json(
    url: str,
    headers: Dict[str, str],
    payload: dict,
    timeout: float,
) -> Tuple[Optional[dict], Optional[str]]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            body = resp.read().decode("utf-8")
            return json.loads(body), None
    except urllib.error.HTTPError as e:
        err_body = ""
        try:
            err_body = e.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        return None, f"HTTP {e.code}: {err_body or e.reason}"
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as e:
        return None, str(e)


def fetch_provider_models(config: LLMConfig) -> Tuple[List[str], Optional[str], int]:
    """Queries the active provider's live `/models` endpoint to list available model IDs on the user's key."""
    prov = config.resolved_provider()
    api_key = config.resolved_api_key()

    if prov == "gemini":
        if not api_key:
            return [], "Paste your Google / Gemini API key first to fetch live models.", 400
        url = f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}"
        resp, err, code = _http_get_json(url, headers={})
        if not resp:
            return [], err or "Could not query Google Generative Language models endpoint.", code
        models: List[str] = []
        for m in resp.get("models") or []:
            if not isinstance(m, dict):
                continue
            methods = m.get("supportedGenerationMethods") or []
            if methods and "generateContent" not in methods:
                continue
            name = str(m.get("name", "")).strip()
            if name.startswith("models/"):
                name = name[len("models/") :]
            if name:
                models.append(name)
        return models, None, 200

    if prov == "anthropic":
        if not api_key:
            return [], "Paste your Anthropic API key first to fetch live models.", 400
        resp, err, code = _http_get_json(
            "https://api.anthropic.com/v1/models",
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
            },
        )
        if not resp:
            return [], err or "Could not query Anthropic models endpoint.", code
        models = [
            str(m.get("id", "")).strip()
            for m in (resp.get("data") or [])
            if isinstance(m, dict) and m.get("id")
        ]
        return models, None, 200

    if prov == "openai":
        if not api_key:
            return [], "Paste your OpenAI API key first to fetch live models.", 400
        resp, err, code = _http_get_json(
            "https://api.openai.com/v1/models",
            headers={"Authorization": f"Bearer {api_key}"},
        )
        if not resp:
            return [], err or "Could not query OpenAI models endpoint.", code
        models = sorted(
            str(m.get("id", "")).strip()
            for m in (resp.get("data") or [])
            if isinstance(m, dict) and m.get("id")
        )
        return models, None, 200

    if prov == "local":
        base = config.local_url.split("/v1/")[0].rstrip("/")
        resp, err, code = _http_get_json(f"{base}/v1/models", headers={}, timeout=3.0)
        if resp and isinstance(resp.get("data"), list):
            models = [
                str(m.get("id", "")).strip()
                for m in resp["data"]
                if isinstance(m, dict) and m.get("id")
            ]
            return models, None, 200
        resp_tags, err_tags, code_tags = _http_get_json(f"{base}/api/tags", headers={}, timeout=3.0)
        if resp_tags and isinstance(resp_tags.get("models"), list):
            models = [
                str(m.get("name", "")).strip()
                for m in resp_tags["models"]
                if isinstance(m, dict) and m.get("name")
            ]
            return models, None, 200
        return [], err or err_tags or "Local Ollama server not reachable at 127.0.0.1:11434.", code or code_tags

    return [], f"Unsupported provider: {prov}", 400


def validate_provider_model(config: LLMConfig) -> dict:
    """Validates `config.model` and `config.api_key` against the provider's live `/models` catalog when reachable."""
    model_id = config.resolved_model()
    prov = config.resolved_provider()
    if not model_id:
        return {
            "valid": False,
            "verified": False,
            "models": [],
            "error": "Enter a Model ID (or click 'fetch live models ↺' to list models on your key).",
        }
    models, err, http_code = fetch_provider_models(config)
    if err:
        # If the API key itself was rejected (HTTP 400/401/403), surface the auth error immediately
        if http_code in (400, 401, 403):
            return {
                "valid": False,
                "verified": True,
                "models": [],
                "error": f"{prov} rejected the API key or request ({err}).",
            }
        # If offline or custom endpoint doesn't expose /models, allow saving unverified
        return {
            "valid": True,
            "verified": False,
            "models": [],
            "message": f"✓ saved {prov} · {model_id}",
        }

    normalized = model_id[len("models/") :] if model_id.startswith("models/") else model_id
    if models and normalized not in models and model_id not in models:
        return {
            "valid": False,
            "verified": True,
            "models": models,
            "error": f"Model '{model_id}' does not exist on your {prov} account ({len(models)} models available — pick one from the list).",
        }

    return {
        "valid": True,
        "verified": True,
        "models": models,
        "message": f"✓ verified & saved {prov} · {normalized}",
    }


def call_llm_json(
    system_prompt: str,
    user_prompt: str,
    config: Optional[LLMConfig] = None,
    custom_caller: Optional[Callable[[str, str], Optional[dict]]] = None,
    task_tier: TaskTier = "deep",
    raise_on_error: bool = False,
) -> Optional[dict]:
    """Executes a structured JSON call against the active BYOK LLM provider using the writer's exact Model ID."""
    if custom_caller is not None:
        try:
            return custom_caller(system_prompt, user_prompt)
        except Exception as e:
            if raise_on_error:
                raise LLMProviderError(f"Custom LLM caller failed: {e}") from e
            return None

    cfg = config or load_llm_config()
    if not cfg.is_configured():
        if raise_on_error:
            raise BYOKRequiredError(
                "Configure your Provider, Model ID, and API key in the bottom-right reader menu before running a reading."
            )
        return None

    prov = cfg.resolved_provider()
    model = cfg.resolved_model(task_tier=task_tier)
    if model.startswith("models/") and prov == "gemini":
        model = model[len("models/") :]
    api_key = cfg.resolved_api_key()

    if prov == "anthropic":
        if not api_key:
            if raise_on_error:
                raise BYOKRequiredError("Anthropic API key is required.")
            return None
        payload: dict = {
            "model": model,
            "max_tokens": 2800 if task_tier == "deep" else 1000,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        resp, err = _http_post_json(
            "https://api.anthropic.com/v1/messages",
            headers={
                "Content-Type": "application/json",
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
            },
            payload=payload,
            timeout=cfg.timeout,
        )
        if not resp:
            if raise_on_error:
                raise LLMProviderError(
                    f"Anthropic model '{model}' failed — {err or 'no response'}. Verify the Model ID in the reader key menu."
                )
            return None
        blocks = resp.get("content", [])
        text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict))
        parsed = extract_json_object(text)
        if parsed is None and raise_on_error:
            raise LLMProviderError(f"Anthropic ({model}) returned non-JSON output.")
        return parsed

    if prov == "gemini":
        if not api_key:
            if raise_on_error:
                raise BYOKRequiredError("Google / Gemini API key is required.")
            return None
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        gen_config: dict = {
            "responseMimeType": "application/json",
            "maxOutputTokens": 16384,
        }
        if task_tier == "fast":
            if "gemini-4" in model.lower() or "gemini-3" in model.lower():
                gen_config["thinkingConfig"] = {"thinkingLevel": "LOW"}
        call_timeout = min(cfg.timeout, 45.0) if task_tier == "fast" else cfg.timeout
        gemini_payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": gen_config,
        }
        resp, err = None, None
        retry_delays = (1.5, 3.0)
        for attempt in range(len(retry_delays) + 1):
            resp, err = _http_post_json(
                url,
                headers={"Content-Type": "application/json"},
                payload=gemini_payload,
                timeout=call_timeout,
            )
            if resp:
                break
            low_try = (err or "").lower()
            is_transient_busy = ("http 503" in low_try) or ("high demand" in low_try) or ("unavailable" in low_try)
            if is_transient_busy and attempt < len(retry_delays):
                time.sleep(retry_delays[attempt])
                continue
            break
        if not resp:
            if raise_on_error:
                low_err = (err or "").lower()
                if "timed out" in low_err:
                    raise LLMProviderError(
                        f"Google / Gemini model '{model}' took longer than {int(call_timeout)}s to reply (timed out). Switch to a faster model (e.g. gemini-3.5-flash-lite) in the bottom-right ai key menu, or click try again."
                    )
                if "http 503" in low_err or "high demand" in low_err or "unavailable" in low_err:
                    raise LLMProviderError(
                        f"Google / Gemini model '{model}' is currently busy (high demand on Google's servers). Pick another model in the key menu or try again shortly."
                    )
                raise LLMProviderError(
                    f"Google / Gemini model '{model}' failed — {err or 'no response'}. Check that '{model}' exists on your API key."
                )
            return None
        try:
            cand = resp["candidates"][0]
            finish_reason = str(cand.get("finishReason") or "").upper()
            parts = (cand.get("content") or {}).get("parts") or []
            text = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought"))
            parsed = extract_json_object(text)
            if parsed is None and raise_on_error:
                if finish_reason == "MAX_TOKENS":
                    raise LLMProviderError(
                        f"Google / Gemini ({model}) ran out of reply room before finishing (MAX_TOKENS). Click try again or switch to a lighter model in the key menu."
                    )
                reason_hint = f" (finishReason: {finish_reason})" if finish_reason and finish_reason != "STOP" else ""
                raise LLMProviderError(f"Google / Gemini ({model}) returned non-JSON output{reason_hint}.")
            return parsed
        except (KeyError, IndexError, TypeError) as e:
            if raise_on_error:
                raise LLMProviderError(f"Google / Gemini ({model}) response parse error: {e}") from e
            return None

    if prov in ("openai", "local"):
        if prov == "openai" and not api_key:
            if raise_on_error:
                raise BYOKRequiredError("OpenAI API key is required.")
            return None
        url = "https://api.openai.com/v1/chat/completions" if prov == "openai" else cfg.local_url
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        oa_payload: dict = {
            "model": model,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        resp, err = _http_post_json(
            url,
            headers=headers,
            payload=oa_payload,
            timeout=cfg.timeout,
        )
        if not resp:
            if raise_on_error:
                raise LLMProviderError(
                    f"{prov.title()} model '{model}' failed — {err or 'no response'}. Check that '{model}' is available."
                )
            return None
        try:
            text = resp["choices"][0]["message"]["content"]
            parsed = extract_json_object(text)
            if parsed is None and raise_on_error:
                raise LLMProviderError(f"{prov.title()} ({model}) returned non-JSON output.")
            return parsed
        except (KeyError, IndexError, TypeError) as e:
            if raise_on_error:
                raise LLMProviderError(f"{prov.title()} ({model}) response parse error: {e}") from e
            return None

    return None
