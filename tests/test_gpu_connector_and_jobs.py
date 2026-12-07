"""
tests/test_gpu_connector_and_jobs.py — Connecteur GPU, Santé LLM & File Batch SQLite (Issue #15)
==================================================================================================
Valide sans appel réseau réel :
  1. Getters `api/config.py` (allowlist VPN, clés Bearer, concurrence, timeouts, `parametres_llm`).
  2. Normalisation `/v1`, masquage URL, en-têtes Bearer et retries exponentiels (429/503) + 401/403.
  3. Routes de santé `/api/health`, `/api/health/llm` et `/api/v2/health/llm` (ok / degraded / offline).
  4. Persistance SQLite de `BatchJobManager` sur deux instances distinctes (redémarrage simulé),
     `get_default_job_manager()`, annulation, purge TTL et routes `/api/v2/jobs*`.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
import types
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import api.config as cfg
import api.llm_semantic_engine as engine
from api.index import app
from api.services.batch_job_queue import BatchJobManager, get_default_job_manager

client = TestClient(app)


# ──────────────────────────────────────────────────────────────────────────
# 1. Configuration GPU, Allowlist VPN & parametres_llm
# ──────────────────────────────────────────────────────────────────────────

def test_config_gpu_getters_and_fallbacks(monkeypatch):
    monkeypatch.setenv("BOURBON_LLM_ALLOWLIST", "gpu1.vpn, *.internal.gouv")
    monkeypatch.setenv("BOURBON_LLM_ALLOWLIST_HOSTS", "gpu2.vpn, gpu1.vpn")
    monkeypatch.setenv("BOURBON_LLM_ALLOWLIST_CIDRS", "100.64.0.0/10,10.8.0.0/24")

    allowlist = cfg.get_llm_allowlist()
    assert allowlist == ["gpu1.vpn", "*.internal.gouv", "gpu2.vpn", "100.64.0.0/10", "10.8.0.0/24"]

    monkeypatch.setenv("BOURBON_LLM_API_KEY", ' "Bearer vllm-key-abc123" ')
    monkeypatch.delenv("BOURBON_EMBEDDING_API_KEY", raising=False)
    monkeypatch.delenv("BOURBON_RERANKER_API_KEY", raising=False)
    assert cfg.get_llm_api_key() == "vllm-key-abc123"
    assert cfg.get_embedding_api_key() == "vllm-key-abc123"
    assert cfg.get_reranker_api_key() == "vllm-key-abc123"

    monkeypatch.setenv("BOURBON_EMBEDDING_API_KEY", "tei-dedicated-key")
    monkeypatch.setenv("BOURBON_RERANKER_API_KEY", "rerank-dedicated-key")
    assert cfg.get_embedding_api_key() == "tei-dedicated-key"
    assert cfg.get_reranker_api_key() == "rerank-dedicated-key"

    monkeypatch.setenv("BOURBON_GPU_ENDPOINT", "https://100.64.1.2:8000/v1")
    monkeypatch.setenv("BOURBON_TEI_ENDPOINT", "http://100.64.1.3:8080")
    monkeypatch.setenv("BOURBON_RERANKER_ENDPOINT", "http://100.64.1.4:8081")
    monkeypatch.setenv("BOURBON_RERANKER_MODEL", "BAAI/bge-reranker-large")
    assert cfg.get_gpu_endpoint() == "https://100.64.1.2:8000/v1"
    assert cfg.get_tei_endpoint() == "http://100.64.1.3:8080"
    assert cfg.get_reranker_endpoint() == "http://100.64.1.4:8081"
    assert cfg.get_reranker_model() == "BAAI/bge-reranker-large"

    monkeypatch.setenv("BOURBON_LLM_CONCURRENCY", "0")
    assert cfg.get_llm_concurrency() == 1
    monkeypatch.setenv("BOURBON_LLM_CONCURRENCY", "4")
    assert cfg.get_llm_concurrency() == 4
    monkeypatch.setenv("BOURBON_LLM_TIMEOUT", "45.5")
    assert cfg.get_llm_timeout() == 45.5

    sem = cfg.get_llm_semaphore("https://100.64.1.2:8000/v1")
    assert sem._value == 4


def test_parametres_llm_gpu_defaults_and_overrides(monkeypatch):
    monkeypatch.setenv("BOURBON_GPU_ENDPOINT", "https://100.64.2.10:8000/v1")
    monkeypatch.setenv("BOURBON_LLM_API_KEY", "vllm-prod-secret-999")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_demo_secret_123456789012345")

    # 1. Endpoint absent + api_key="local-key" -> fallback serveur GPU + clé serveur
    p_default = types.SimpleNamespace(provider="local", llm_endpoint=None, api_key="local-key")
    ep, key = cfg.parametres_llm(p_default)
    assert ep == "https://100.64.2.10:8000/v1"
    assert key == "vllm-prod-secret-999"

    # 2. Valeurs explicites préservées
    p_explicit = types.SimpleNamespace(
        provider="local",
        llm_endpoint="http://localhost:11434/v1",
        api_key="explicit-user-key",
    )
    ep2, key2 = cfg.parametres_llm(p_explicit)
    assert ep2 == "http://localhost:11434/v1"
    assert key2 == "explicit-user-key"

    # 3. Mode groq_auto préservé
    p_groq = types.SimpleNamespace(
        provider="groq_auto",
        llm_endpoint="https://evil.example/v1",
        api_key="ignored",
    )
    ep3, key3 = cfg.parametres_llm(p_groq)
    assert ep3 == cfg.GROQ_ENDPOINT
    assert key3 == "gsk_demo_secret_123456789012345"


# ──────────────────────────────────────────────────────────────────────────
# 2. Normalisation OpenAI/vLLM/TEI, Bearer, Masquage & Retries
# ──────────────────────────────────────────────────────────────────────────

def test_normalize_url_masking_and_auth_headers(monkeypatch):
    monkeypatch.delenv("VERCEL", raising=False)
    assert engine.normalize_openai_base_url("http://localhost:8000") == "http://localhost:8000/v1"
    assert engine.normalize_openai_base_url("http://localhost:8000/v1/embeddings") == "http://localhost:8000/v1"
    assert engine.normalize_openai_base_url("http://localhost:8000/models/") == "http://localhost:8000/v1"
    assert engine.normalize_openai_base_url("http://localhost:8000/v1/v1/chat/completions") == "http://localhost:8000/v1"

    masked = engine.mask_endpoint_credentials(
        "https://admin:superpass@gpu.example.fr:8000/v1?api_key=sk-1234567890abcdef&foo=bar"
    )
    assert "superpass" not in masked
    assert "sk-1234567890abcdef" not in masked
    assert "foo=bar" in masked

    monkeypatch.setenv("BOURBON_LLM_API_KEY", "vllm-master-key-12345")
    monkeypatch.delenv("BOURBON_EMBEDDING_API_KEY", raising=False)
    assert engine.build_auth_headers(purpose="llm") == {"Authorization": "Bearer vllm-master-key-12345"}
    assert engine.build_auth_headers(purpose="tei") == {"Authorization": "Bearer vllm-master-key-12345"}
    assert engine.build_auth_headers(api_key="explicit-tok", purpose="llm") == {"Authorization": "Bearer explicit-tok"}

    monkeypatch.delenv("BOURBON_LLM_API_KEY", raising=False)
    assert engine.build_auth_headers(api_key="local-key", purpose="llm") == {}


def test_evaluate_similitude_retries_429_503_and_masks_401_403(monkeypatch):
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.setenv("BOURBON_LLM_API_KEY", "vllm-secret-token-xyz")
    monkeypatch.setattr(time, "sleep", lambda *_args, **_kwargs: None)

    class _StatusErr(Exception):
        def __init__(self, status_code: int, message: str):
            super().__init__(message)
            self.status_code = status_code

    attempts = {"count": 0}
    seen_keys: list[str] = []
    verdict_json = json.dumps({
        "analyse_intention": "Suppression de l'article 1.",
        "analyse_politique": "Convergence.",
        "statut": "Discussion commune",
        "id_discussion_cible": "CAND-1",
        "niveau_confiance": 0.91,
    })

    class _RetryClient:
        def __init__(self, base_url=None, api_key=None, timeout=None):
            seen_keys.append(api_key)
            self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self._create))

        def _create(self, **_kwargs):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise _StatusErr(429, "Rate limit for key vllm-secret-token-xyz")
            if attempts["count"] == 2:
                raise _StatusErr(503, "Service unavailable")
            msg = types.SimpleNamespace(content=verdict_json)
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])

    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=_RetryClient))

    amend = {"uid": "AM-1", "dispositif": "Supprimer cet article."}
    cands = [{"id_discussion": "CAND-1", "amendement": {"dispositif": "Supprimer cet article."}}]
    res = engine.evaluate_similitude(amend, cands, llm_endpoint="http://localhost:8000/v1", api_key="local-key")

    assert attempts["count"] == 3
    assert seen_keys[0] == "vllm-secret-token-xyz"
    assert res.statut == "Discussion commune"
    assert res.id_discussion_cible == "CAND-1"

    # Test 403 -> repli propre sans fuite de clé
    class _ForbiddenClient:
        def __init__(self, base_url=None, api_key=None, timeout=None):
            self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self._create))

        def _create(self, **_kwargs):
            raise _StatusErr(403, "Forbidden for vllm-secret-token-xyz")

    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=_ForbiddenClient))
    res_403 = engine.evaluate_similitude(amend, cands, llm_endpoint="http://localhost:8000/v1", api_key="local-key")
    assert res_403.statut == "NOUVEAU"
    assert res_403.niveau_confiance == 0.0
    assert "403" in res_403.analyse_intention
    assert "vllm-secret-token-xyz" not in res_403.analyse_intention

    # Test resumer_amendement avec retry 503 -> succès + fallback BOURBON_LLM_API_KEY
    resume_attempts = {"count": 0}

    class _ResumeRetryClient:
        def __init__(self, base_url=None, api_key=None, timeout=None):
            assert api_key == "vllm-secret-token-xyz"
            self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self._create))

        def _create(self, **_kwargs):
            resume_attempts["count"] += 1
            if resume_attempts["count"] == 1:
                raise _StatusErr(503, "Model loading")
            msg = types.SimpleNamespace(content="Supprime l'article 1er.")
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])

    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=_ResumeRetryClient))
    resume_txt = engine.resumer_amendement(
        "Supprimer cet article.",
        llm_endpoint="http://localhost:8000/v1",
        api_key="local-key",
    )
    assert resume_attempts["count"] == 2
    assert resume_txt == "Supprime l'article 1er."


# ──────────────────────────────────────────────────────────────────────────
# 3. Routes de santé /api/health, /api/health/llm & /api/v2/health/llm
# ──────────────────────────────────────────────────────────────────────────

def _patch_async_httpx(monkeypatch, handler):
    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            self.timeout = kwargs.get("timeout")

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url, headers=None):
            return handler(url, headers or {}, self.timeout)

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)


def test_health_llm_online_degraded_and_offline(monkeypatch):
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.setenv("BOURBON_LLM_ALLOWLIST_CIDRS", "100.64.0.0/10")
    monkeypatch.setenv("BOURBON_GPU_ENDPOINT", "https://100.64.10.2:8000/v1")
    monkeypatch.setenv("BOURBON_LLM_API_KEY", "vllm-health-secret-777")
    monkeypatch.setenv("BOURBON_LLM_CONCURRENCY", "3")
    monkeypatch.setenv("BOURBON_TEI_ENDPOINT", "http://100.64.10.3:8080")
    monkeypatch.setenv("BOURBON_RERANKER_ENDPOINT", "http://100.64.10.4:8081")

    assert client.get("/api/health").json() == {"status": "ok"}

    # 1. Online (LLM + TEI + Reranker OK)
    captured_headers = {}

    def _ok_handler(url, headers, timeout):
        assert timeout <= 3.0
        captured_headers[url] = headers
        if url.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "mistral-nemo-12b"}, {"id": "bge-m3"}]})
        return httpx.Response(200, json={"status": "ok"})

    _patch_async_httpx(monkeypatch, _ok_handler)
    for route in ("/api/health/llm", "/api/v2/health/llm"):
        r = client.get(route)
        assert r.status_code == 200
        data = r.json()
        assert data["status"] == "ok"
        assert data["endpoint"] == "https://100.64.10.2:8000/v1"
        assert data["models"] == ["mistral-nemo-12b", "bge-m3"]
        assert data["model_count"] == 2
        assert data["auth_configured"] is True
        assert data["concurrency"] == 3
        assert data["error"] is None
        assert data["services"]["llm"]["status"] == "ok"
        assert data["services"]["tei"]["status"] == "ok"
        assert data["services"]["reranker"]["status"] == "ok"
        assert "vllm-health-secret-777" not in json.dumps(data)

    assert captured_headers["https://100.64.10.2:8000/v1/models"]["Authorization"] == "Bearer vllm-health-secret-777"

    # 2. Degraded (LLM OK mais TEI 503)
    def _degraded_tei(url, headers, _timeout):
        if "100.64.10.3" in url:
            return httpx.Response(503, text="loading")
        if url.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "qwen2.5-32b"}]})
        return httpx.Response(200, json={"status": "ok"})

    _patch_async_httpx(monkeypatch, _degraded_tei)
    r_deg = client.get("/api/v2/health/llm")
    assert r_deg.status_code == 200
    assert r_deg.json()["status"] == "degraded"
    assert r_deg.json()["services"]["tei"]["status"] == "degraded"

    # 3. Offline (ConnectError avec fuite potentielle de clé dans l'exception)
    def _offline_handler(url, headers, _timeout):
        raise httpx.ConnectError("Connection refused Bearer vllm-health-secret-777")

    _patch_async_httpx(monkeypatch, _offline_handler)
    r_off = client.get("/api/health/llm")
    assert r_off.status_code == 200
    off_data = r_off.json()
    assert off_data["status"] == "offline"
    assert "vllm-health-secret-777" not in (off_data["error"] or "")
    assert "vllm-health-secret-777" not in json.dumps(off_data)

    # 4. SSRF bloqué -> offline propre sans crash HTTP 500
    r_ssrf = client.get("/api/v2/health/llm", params={"endpoint": "http://169.254.169.254/latest/meta-data/"})
    assert r_ssrf.status_code == 200
    assert r_ssrf.json()["status"] == "offline"
    assert "SSRF" in (r_ssrf.json()["error"] or "")


# ──────────────────────────────────────────────────────────────────────────
# 4. Persistance SQLite de BatchJobManager + routes /api/v2/jobs*
# ──────────────────────────────────────────────────────────────────────────

def test_batch_job_manager_sqlite_persistence_across_restarts(tmp_path: Path):
    db_file = tmp_path / "jobs_persist.db"
    liasse = [
        {"id": "JOB-1", "numero": "1", "article": "Article 1er", "dispositif": "Supprimer cet article."},
        {"id": "JOB-2", "numero": "2", "article": "Article 1er", "dispositif": "Rédiger ainsi cet article : ..."},
    ]

    mgr1 = BatchJobManager(db_path=db_file)
    job_id = mgr1.submit_job(liasse, evaluer_regles=True, run_async=False)

    # Deuxième instance pointant sur la même base SQLite (redémarrage simulé)
    mgr2 = BatchJobManager(db_path=db_file)
    restored = mgr2.get_job(job_id)
    assert restored is not None
    assert restored["job_id"] == job_id
    assert restored["status"] == "completed"
    assert restored["processed_count"] == 2
    assert restored["total_count"] == 2
    assert len(restored["results"]) == 2

    listed = mgr2.list_jobs(limit=10, status="completed")
    assert any(j["job_id"] == job_id for j in listed)


def test_default_job_manager_recreates_when_db_path_changes(tmp_path: Path, monkeypatch):
    db_a = tmp_path / "jobs_a.db"
    db_b = tmp_path / "jobs_b.db"

    monkeypatch.setenv("BOURBON_DB_PATH", str(db_a))
    mgr_a = get_default_job_manager()
    assert Path(mgr_a.db_path) == db_a

    monkeypatch.setenv("BOURBON_DB_PATH", str(db_b))
    mgr_b = get_default_job_manager()
    assert Path(mgr_b.db_path) == db_b
    assert mgr_b is not mgr_a


def test_batch_job_cancel_and_purge_ttl(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "jobs_cancel_purge.db"
    monkeypatch.setenv("BOURBON_DB_PATH", str(db_file))

    mgr = get_default_job_manager()

    # Simule un job asynchrone lent pour tester l'annulation
    import api.services.batch_job_queue as bjq

    class _SlowRulesEngine:
        def evaluate_amendment(self, item, texte_loi_global=None):
            time.sleep(0.05)
            return {"status": "ok"}

    monkeypatch.setattr(bjq, "get_default_rules_engine", lambda: _SlowRulesEngine())
    liasse_lente = [
        {"id": f"AM-{i}", "numero": str(i), "article": "Article 1er", "dispositif": f"Modifier alinéa {i}."}
        for i in range(1, 20)
    ]

    submit_resp = client.post(
        "/api/v2/jobs/submit",
        json={"amendements": liasse_lente, "evaluer_regles": True, "run_async": True},
    )
    assert submit_resp.status_code == 200
    async_job_id = submit_resp.json()["job_id"]

    cancel_resp = client.post(f"/api/v2/jobs/{async_job_id}/cancel")
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == "cancelled"

    # Attendre la fin propre du worker dans l'executor puis réinitialiser le singleton
    mgr._executor.shutdown(wait=True)
    bjq._DEFAULT_JOB_MANAGER = None
    # Recréer un manager propre pour lire le statut persisté après annulation
    mgr_check = BatchJobManager(db_path=db_file)
    final_job = mgr_check.get_job(async_job_id)
    assert final_job is not None
    assert final_job["status"] == "cancelled"

    # Liste & 404 sur cancel inconnu
    list_resp = client.get("/api/v2/jobs")
    assert list_resp.status_code == 200
    assert list_resp.json()["count"] >= 1
    assert client.post("/api/v2/jobs/job-inexistant/cancel").status_code == 404

    # Purge TTL : insère un job expiré et vérifie que seul l'expiré est purgé
    old_iso = (datetime.now(timezone.utc) - timedelta(hours=48)).isoformat()
    with closing(sqlite3.connect(str(db_file))) as conn:
        with conn:
            conn.execute(
                """
                INSERT INTO batch_jobs (
                    job_id, status, processed_count, total_count,
                    created_at, updated_at, duree_ms, statistiques_json, results_json, error
                ) VALUES (?, 'completed', 1, 1, ?, ?, 5, '{}', '[]', NULL)
                """,
                ("job-old-expired", old_iso, old_iso),
            )

    purged = mgr_check.purge_expired_jobs(ttl_seconds=3600)
    assert purged == 1
    assert mgr_check.get_job("job-old-expired") is None
    assert mgr_check.get_job(async_job_id) is not None
