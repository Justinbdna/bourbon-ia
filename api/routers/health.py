"""
api/routers/health.py — Routes de santé de l'API et des services GPU Bourbon.IA
"""

from __future__ import annotations

import re
import time
from typing import Any, Optional

import httpx
from fastapi import APIRouter

try:
    from api.config import (
        DEFAULT_LOCAL_LLM_ENDPOINT,
        get_embedding_api_key,
        get_gpu_endpoint,
        get_llm_api_key,
        get_llm_concurrency,
        get_reranker_api_key,
        get_reranker_endpoint,
        get_reranker_model,
        get_tei_endpoint,
    )
    from api.llm_semantic_engine import (
        build_auth_headers,
        mask_endpoint_credentials,
        normalize_openai_base_url,
        sanitize_log_message,
        validate_endpoint_url,
    )
except ModuleNotFoundError:
    from config import (  # type: ignore
        DEFAULT_LOCAL_LLM_ENDPOINT,
        get_embedding_api_key,
        get_gpu_endpoint,
        get_llm_api_key,
        get_llm_concurrency,
        get_reranker_api_key,
        get_reranker_endpoint,
        get_reranker_model,
        get_tei_endpoint,
    )
    from llm_semantic_engine import (  # type: ignore
        build_auth_headers,
        mask_endpoint_credentials,
        normalize_openai_base_url,
        sanitize_log_message,
        validate_endpoint_url,
    )

router = APIRouter(tags=["health"])

DEFAULT_HEALTH_PROBE_TIMEOUT: float = 2.5
MAX_HEALTH_PROBE_TIMEOUT: float = 3.0


def _clamp_probe_timeout(timeout: Optional[float]) -> float:
    try:
        val = float(timeout if timeout is not None else DEFAULT_HEALTH_PROBE_TIMEOUT)
    except (TypeError, ValueError):
        val = DEFAULT_HEALTH_PROBE_TIMEOUT
    return min(MAX_HEALTH_PROBE_TIMEOUT, max(0.2, val))


def _extract_model_ids(payload: Any) -> list[str]:
    models: list[str] = []
    if not isinstance(payload, dict):
        return models
    items = payload.get("data") if isinstance(payload.get("data"), list) else payload.get("models")
    if not isinstance(items, list):
        return models
    for item in items:
        if isinstance(item, dict):
            mid = item.get("id") or item.get("name") or item.get("model")
            if mid:
                models.append(str(mid))
        elif isinstance(item, str) and item.strip():
            models.append(item.strip())
    return models


async def _probe_llm_service(
    client: httpx.AsyncClient,
    raw_endpoint: str,
) -> dict[str, Any]:
    api_key = get_llm_api_key()
    headers = build_auth_headers(purpose="llm")
    auth_configured = "Authorization" in headers

    try:
        base_url = normalize_openai_base_url(raw_endpoint)
    except ValueError as exc:
        return {
            "status": "offline",
            "endpoint": mask_endpoint_credentials(raw_endpoint),
            "latency_ms": None,
            "models": [],
            "model_count": 0,
            "auth_configured": auth_configured,
            "error": sanitize_log_message(str(exc), api_key),
        }

    masked = mask_endpoint_credentials(base_url)
    probe_url = f"{base_url}/models"
    t0 = time.perf_counter()
    try:
        resp = await client.get(probe_url, headers=headers)
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        if 200 <= resp.status_code < 300:
            try:
                data = resp.json()
            except ValueError:
                data = {}
            models = _extract_model_ids(data)
            return {
                "status": "ok",
                "endpoint": masked,
                "latency_ms": latency_ms,
                "models": models,
                "model_count": len(models),
                "auth_configured": auth_configured,
                "error": None,
            }
        return {
            "status": "degraded",
            "endpoint": masked,
            "latency_ms": latency_ms,
            "models": [],
            "model_count": 0,
            "auth_configured": auth_configured,
            "error": sanitize_log_message(f"HTTP {resp.status_code}", api_key),
        }
    except Exception as exc:
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return {
            "status": "offline",
            "endpoint": masked,
            "latency_ms": latency_ms,
            "models": [],
            "model_count": 0,
            "auth_configured": auth_configured,
            "error": sanitize_log_message(f"{type(exc).__name__}: {exc}", api_key)[:200],
        }


async def _probe_auxiliary_service(
    client: httpx.AsyncClient,
    raw_endpoint: str,
    *,
    purpose: str,
    api_key: str,
    extra: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    headers = build_auth_headers(purpose=purpose)
    auth_configured = "Authorization" in headers

    try:
        validated = validate_endpoint_url(raw_endpoint).rstrip("/")
    except ValueError as exc:
        result: dict[str, Any] = {
            "status": "offline",
            "endpoint": mask_endpoint_credentials(raw_endpoint),
            "latency_ms": None,
            "auth_configured": auth_configured,
            "error": sanitize_log_message(str(exc), api_key),
        }
        if extra:
            result.update(extra)
        return result

    stripped = re.sub(r"/(?:embeddings|models|rerank|health)$", "", validated, flags=re.IGNORECASE).rstrip("/")
    if re.search(r"/v1$", stripped, flags=re.IGNORECASE):
        candidates = [f"{stripped}/models", f"{stripped[:-3].rstrip('/')}/health"]
    else:
        candidates = [f"{stripped}/health", f"{stripped}/v1/models"]

    masked = mask_endpoint_credentials(validated)
    t0 = time.perf_counter()
    last_status: Optional[int] = None
    try:
        for idx, probe_url in enumerate(candidates):
            resp = await client.get(probe_url, headers=headers)
            last_status = resp.status_code
            if 200 <= resp.status_code < 300:
                latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                result = {
                    "status": "ok",
                    "endpoint": masked,
                    "latency_ms": latency_ms,
                    "auth_configured": auth_configured,
                    "error": None,
                }
                if extra:
                    result.update(extra)
                return result
            if resp.status_code != 404 or idx == len(candidates) - 1:
                break

        latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        result = {
            "status": "degraded",
            "endpoint": masked,
            "latency_ms": latency_ms,
            "auth_configured": auth_configured,
            "error": f"HTTP {last_status}",
        }
    except Exception as exc:
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        result = {
            "status": "offline",
            "endpoint": masked,
            "latency_ms": latency_ms,
            "auth_configured": auth_configured,
            "error": sanitize_log_message(f"{type(exc).__name__}: {exc}", api_key)[:200],
        }
    if extra:
        result.update(extra)
    return result


@router.get("/api/health")
def health():
    return {"status": "ok"}


@router.get("/api/health/llm")
@router.get("/api/v2/health/llm")
async def health_llm(endpoint: Optional[str] = None, timeout: float = DEFAULT_HEALTH_PROBE_TIMEOUT):
    """
    Sonde de santé non-bloquante (<= 3.0s) du serveur GPU / LLM et des
    services optionnels TEI / Reranker, protégée contre le SSRF et sans fuite de clé.
    """
    probe_timeout = _clamp_probe_timeout(timeout)
    raw_llm_endpoint = (
        (endpoint.strip() if endpoint and endpoint.strip() else None)
        or get_gpu_endpoint()
        or DEFAULT_LOCAL_LLM_ENDPOINT
    )
    tei_endpoint = get_tei_endpoint()
    reranker_endpoint = get_reranker_endpoint()

    async with httpx.AsyncClient(timeout=probe_timeout, follow_redirects=False) as client:
        llm_res = await _probe_llm_service(client, raw_llm_endpoint)
        services: dict[str, Any] = {"llm": llm_res}

        if tei_endpoint:
            services["tei"] = await _probe_auxiliary_service(
                client,
                tei_endpoint,
                purpose="tei",
                api_key=get_embedding_api_key(),
            )
        if reranker_endpoint:
            services["reranker"] = await _probe_auxiliary_service(
                client,
                reranker_endpoint,
                purpose="reranker",
                api_key=get_reranker_api_key(),
                extra={"model": get_reranker_model()},
            )

    overall_status = llm_res["status"]
    overall_error = llm_res["error"]

    if overall_status == "ok":
        unhealthy = [
            name
            for name in ("tei", "reranker")
            if name in services and services[name].get("status") != "ok"
        ]
        if unhealthy:
            overall_status = "degraded"
            overall_error = overall_error or f"Service(s) auxiliaire(s) indisponible(s) : {', '.join(unhealthy)}"

    return {
        "status": overall_status,
        "endpoint": llm_res["endpoint"],
        "latency_ms": llm_res["latency_ms"],
        "models": llm_res["models"],
        "model_count": llm_res["model_count"],
        "auth_configured": llm_res["auth_configured"],
        "concurrency": get_llm_concurrency(),
        "error": overall_error,
        "services": services,
    }
