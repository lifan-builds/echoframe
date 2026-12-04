# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
"""Shared OpenAI-compatible HTTP client and API-key isolation helpers."""

from __future__ import annotations

import base64
from collections.abc import Callable, Mapping
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
import urllib.error
from urllib.parse import urlsplit
import urllib.request

import numpy as np

OPENAI_DEFAULT_BASE_URL = "https://api.openai.com/v1"
EMBEDDING_MODEL = "text-embedding-3-large"
EMBEDDING_DIMENSIONS = 3072


def is_openai_api_url(url: str) -> bool:
    """Return True iff `url` targets OpenAI's official API host."""
    host = (urlsplit(str(url or "").strip()).hostname or "").lower()
    return host == "api.openai.com"


def url_origin(url: str) -> Tuple[str, str, Optional[int]]:
    """Return normalized (scheme, host, port) origin tuple for URL comparisons."""
    parts = urlsplit(str(url or "").strip())
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    port = parts.port
    if port is None:
        port = 443 if scheme == "https" else (80 if scheme == "http" else None)
    return (scheme, host, port)


def is_openai_embedding_model(model: str) -> bool:
    """Return True if `model` is an OpenAI embeddings model name."""
    name = str(model or "").strip().lower()
    return (
        name.startswith("text-embedding-")
        or name.startswith("text-similarity-")
        or name.startswith("text-search-")
    )


def resolve_api_key_for_url(
    base_url: str,
    *,
    explicit_api_key: Optional[str] = None,
    backend: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    profile: Optional[Mapping[str, Any]] = None,
    allow_openai_key_for_custom_base: bool = False,
) -> str:
    """Resolve the Bearer token for `base_url` without cross-leaking OpenAI and Colab keys."""
    if explicit_api_key is not None:
        return str(explicit_api_key)

    env_map = os.environ if env is None else env
    prof = {} if profile is None else profile
    openai_key = str(env_map.get("OPENAI_API_KEY") or prof.get("openai_api_key") or "")
    colab_key = str(env_map.get("COLAB_API_KEY") or prof.get("colab_api_key") or "")

    if is_openai_api_url(base_url):
        return openai_key
    if backend == "colab":
        return colab_key
    if allow_openai_key_for_custom_base:
        return openai_key
    return colab_key


def resolve_serve_gateway_config(
    gateway_url: Optional[str] = None,
    api_key: Optional[str] = None,
    *,
    env: Optional[Mapping[str, str]] = None,
    profile: Optional[Mapping[str, Any]] = None,
) -> Tuple[str, str]:
    """Resolve (gateway_url, api_key) for live embedding queries with strict key isolation."""
    env_map = os.environ if env is None else env
    prof = {} if profile is None else profile

    colab_or_embed_override = (
        env_map.get("EMBED_BASE_URL")
        or env_map.get("COLAB_EMBED_BASE_URL")
        or env_map.get("COLAB_BASE_URL")
        or prof.get("embed_base_url")
        or prof.get("colab_base_url")
    )
    openai_base = env_map.get("OPENAI_BASE_URL") or prof.get("openai_base_url")

    if gateway_url is not None:
        effective_url = str(gateway_url).strip()
    else:
        effective_url = str(colab_or_embed_override or openai_base or OPENAI_DEFAULT_BASE_URL).strip()

    allow_openai_custom = False
    if openai_base and not is_openai_api_url(effective_url):
        if url_origin(effective_url) == url_origin(str(openai_base)):
            if not colab_or_embed_override or url_origin(str(colab_or_embed_override)) != url_origin(effective_url):
                allow_openai_custom = True

    effective_key = resolve_api_key_for_url(
        effective_url,
        explicit_api_key=api_key,
        env=env_map,
        profile=prof,
        allow_openai_key_for_custom_base=allow_openai_custom,
    )
    return effective_url.rstrip("/"), effective_key


def extract_message_text(content: Any) -> str:
    """Normalize string or OpenAI/VLM content-block list into a single text string."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
                elif isinstance(block.get("content"), str):
                    parts.append(block["content"])
        return "\n".join(p for p in parts if p)
    return "" if content is None else str(content)


def parse_json_object(raw_text: Any) -> Dict[str, Any]:
    """Parse a JSON object from model output, tolerating list content blocks and markdown fences."""
    txt = extract_message_text(raw_text).strip()
    try:
        parsed = json.loads(txt)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    fenced = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt, flags=re.IGNORECASE | re.DOTALL).strip()
    try:
        parsed = json.loads(fenced)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    start = fenced.find("{")
    end = fenced.rfind("}")
    if start != -1 and end > start:
        parsed = json.loads(fenced[start : end + 1])
        if isinstance(parsed, dict):
            return parsed
    raise ValueError(f"Expected JSON object from vision model, got: {txt[:200]!r}")


class NoEmbeddingAccounts(RuntimeError):
    """The local gateway has no eligible Platform API account for embeddings."""


class LocalGateway:
    """OpenAI-compatible client supporting OpenAI, local gateways, and $0 Colab GPU endpoints."""

    def __init__(
        self,
        base_url: str = OPENAI_DEFAULT_BASE_URL,
        token: Optional[str] = None,
        timeout: int = 75,
        *,
        embed_base_url: Optional[str] = None,
        embed_token: Optional[str] = None,
        backend: str = "openai",
        system_prompt: Optional[str] = None,
        meta_hint_builder: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
        user_prompt_builder: Optional[Callable[[Dict[str, Any]], str]] = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.embed_base_url = (embed_base_url or base_url).rstrip("/")
        self.backend = backend
        self.token = resolve_api_key_for_url(self.base_url, explicit_api_key=token, backend=backend)
        if embed_token is not None:
            self.embed_token = str(embed_token)
        elif url_origin(self.embed_base_url) == url_origin(self.base_url):
            self.embed_token = self.token
        else:
            self.embed_token = resolve_api_key_for_url(self.embed_base_url, backend=backend)
        self.timeout = timeout
        self._system_prompt = system_prompt
        self._meta_hint_builder = meta_hint_builder
        self._user_prompt_builder = user_prompt_builder
        self.lock = threading.Lock()
        self.usage_stats = {
            "vision_calls": 0,
            "vision_cached_hits": 0,
            "vision_prompt_tokens": 0,
            "vision_completion_tokens": 0,
            "embedding_calls": 0,
            "embedding_inputs": 0,
            "embedding_tokens": 0,
        }

    def post_json(
        self,
        path: str,
        payload: Dict[str, Any],
        retries: int = 3,
        *,
        base_url: Optional[str] = None,
        token: Optional[str] = None,
    ) -> Dict[str, Any]:
        raw_body = json.dumps(payload).encode("utf-8")
        effective_base = (base_url or self.base_url).rstrip("/")
        effective_token = self.token if token is None else token
        headers = {"Content-Type": "application/json"}
        if effective_token:
            headers["Authorization"] = f"Bearer {effective_token}"
        last_err: Optional[Exception] = None
        for attempt in range(retries):
            req = urllib.request.Request(
                f"{effective_base}{path}",
                data=raw_body,
                headers=headers,
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "ignore")
                last_err = RuntimeError(f"HTTP {exc.code} on {path}: {detail[:320]}")
                if path == "/embeddings" and exc.code == 503:
                    try:
                        error_code = json.loads(detail)["error"]["code"]
                    except (ValueError, KeyError, TypeError):
                        error_code = None
                    if error_code == "no_api_key_accounts":
                        raise NoEmbeddingAccounts(detail) from exc
                if exc.code in (429, 500, 502, 503, 504) and attempt + 1 < retries:
                    time.sleep(1.4 * (attempt + 1))
                    continue
                raise last_err from exc
            except Exception as exc:
                last_err = exc
                if attempt + 1 < retries:
                    time.sleep(1.4 * (attempt + 1))
                    continue
                raise
        raise RuntimeError(f"Gateway request failed on {path}: {last_err}")

    def evaluate_ambient_photo(self, item: Dict[str, Any], model: Optional[str] = None) -> Dict[str, Any]:
        from echoframe import extract_iphone_album as _eia

        effective_model = model or _eia.DEFAULT_VISION_MODEL
        system_prompt = self._system_prompt if self._system_prompt is not None else _eia.AMBIENT_SYSTEM_PROMPT
        meta_builder = self._meta_hint_builder or _eia.build_vision_meta_hint
        prompt_builder = self._user_prompt_builder or _eia.build_vision_user_prompt

        thumb_path = Path(item["thumb_path"])
        b64 = base64.b64encode(thumb_path.read_bytes()).decode("ascii")
        meta_hint = meta_builder(item)
        payload: Dict[str, Any] = {
            "model": effective_model,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt_builder(meta_hint)},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/jpeg;base64,{b64}", "detail": "low"},
                        },
                    ],
                },
            ],
        }
        if self.backend == "openai":
            payload["store"] = False
        resp = self.post_json("/chat/completions", payload)
        usage = resp.get("usage") or {}
        with self.lock:
            self.usage_stats["vision_calls"] += 1
            self.usage_stats["vision_prompt_tokens"] += int(usage.get("prompt_tokens") or 0)
            self.usage_stats["vision_completion_tokens"] += int(usage.get("completion_tokens") or 0)
        content = extract_message_text(resp["choices"][0]["message"].get("content"))
        parsed = parse_json_object(content)
        parsed["_usage"] = {
            "prompt_tokens": int(usage.get("prompt_tokens") or 0),
            "completion_tokens": int(usage.get("completion_tokens") or 0),
        }
        return parsed

    def embed_texts(
        self,
        texts: List[str],
        model: str = EMBEDDING_MODEL,
        batch_size: int = 64,
        default_dim: int = EMBEDDING_DIMENSIONS,
    ) -> np.ndarray:
        if not texts:
            return np.empty((0, default_dim), dtype=np.float32)
        all_vecs = []
        for start in range(0, len(texts), batch_size):
            chunk = texts[start : start + batch_size]
            resp = self.post_json(
                "/embeddings",
                {"model": model, "input": chunk},
                base_url=self.embed_base_url,
                token=self.embed_token,
            )
            usage = resp.get("usage") or {}
            with self.lock:
                self.usage_stats["embedding_calls"] += 1
                self.usage_stats["embedding_inputs"] += len(chunk)
                self.usage_stats["embedding_tokens"] += int(usage.get("total_tokens") or usage.get("prompt_tokens") or 0)
            rows = sorted(resp["data"], key=lambda r: r["index"])
            all_vecs.extend(row["embedding"] for row in rows)
        arr = np.asarray(all_vecs, dtype=np.float32)
        norms = np.linalg.norm(arr, axis=1, keepdims=True)
        norms = np.where(norms == 0, 1.0, norms)
        return arr / norms
