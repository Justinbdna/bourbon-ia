"""
Unit Tests for Surtransposition & Compliance Analysis Engine
============================================================
Tests Pydantic validation, RAG vector retrieval integration, local LLM parsing,
and deterministic fallback mechanisms.
"""

import sys
import os
import pytest
from pydantic import ValidationError

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from api.services.legal_ingestion.vector_indexer import LegalVectorIndexer
from api.services.analysis.surtransposition_checker import (
    SurtranspositionChecker,
    SurtranspositionAnalysisResult,
    SurtranspositionStatus,
    MatchedSource
)


def test_surtransposition_result_pydantic_validation():
    # Valid Pydantic model creation
    result = SurtranspositionAnalysisResult(
        status="SURTRANSPOSITION_ALERT",
        confidence=0.9,
        delta_summary="Sanction pénale nationale non prévue par la directive.",
        matched_sources=[
            MatchedSource(
                celex_id="32019L1937",
                article_id="Article 3",
                title="Interdiction des représailles",
                score=0.88,
                text_snippet="Toute forme de représailles est interdite."
            )
        ],
        target_article="Article 11"
    )

    assert result.status == "SURTRANSPOSITION_ALERT"
    assert result.confidence == 0.9
    assert len(result.matched_sources) == 1
    assert result.matched_sources[0].celex_id == "32019L1937"


def test_surtransposition_result_invalid_confidence_raises():
    with pytest.raises(ValidationError):
        SurtranspositionAnalysisResult(
            status="STRICT_TRANSPOSITION",
            confidence=1.5,  # Invalid: > 1.0
            delta_summary="Test invalid confidence"
        )


def test_surtransposition_checker_heuristic_alert():
    checker = SurtranspositionChecker()
    amendment_text = "Le présent amendement prévoit une amende de 5 millions d'euros et une sanction pénale renforcée."
    res = checker.analyze_amendment(amendment_text, target_article="Article 4")

    assert res.status == "SURTRANSPOSITION_ALERT"
    assert res.confidence >= 0.8
    assert "sanction" in res.delta_summary.lower() or "renforcée" in res.delta_summary.lower()
    assert res.target_article == "Article 4"


def test_surtransposition_checker_heuristic_addition():
    checker = SurtranspositionChecker()
    amendment_text = "Un décret en conseil d'état précise les modalités d'application du comité de suivi."
    res = checker.analyze_amendment(amendment_text, target_article="Article 2")

    assert res.status == "NATIONAL_ADDITION"
    assert res.confidence >= 0.75


def test_surtransposition_checker_rag_integration():
    # Setup vector indexer with mock directive content
    indexer = LegalVectorIndexer(collection_name="eu_directives_index", embedding_dim=128, force_fallback_embedder=True)
    indexer.index_directive({
        "celex_id": "32019L1937",
        "title": "Directive Whistleblowers",
        "articles": [
            {
                "article_id": "Article 3",
                "title": "Interdiction des représailles",
                "content": "Interdiction de toute mesure de représailles directe ou indirecte."
            }
        ]
    })

    checker = SurtranspositionChecker(vector_indexer=indexer)
    amendment = "Interdiction des mesures de représailles envers les signalants."
    res = checker.analyze_amendment(amendment, celex_id="32019L1937")

    assert len(res.matched_sources) > 0
    assert res.matched_sources[0].celex_id == "32019L1937"
    assert res.matched_sources[0].article_id == "Article 3"


def test_surtransposition_checker_llm_json_parsing():
    checker = SurtranspositionChecker()
    raw_llm_output = """
    Voici mon analyse :
    ```json
    {
      "status": "SURTRANSPOSITION_ALERT",
      "confidence": 0.92,
      "delta_summary": "Délai de notification réduit à 15 jours au lieu du délai européen de 3 mois."
    }
    ```
    """
    sources = [
        MatchedSource(celex_id="32019L1937", article_id="Article 9", score=0.85)
    ]
    parsed = checker._parse_llm_json(raw_llm_output, sources, target_article="Article 5")

    assert parsed is not None
    assert parsed.status == "SURTRANSPOSITION_ALERT"
    assert parsed.confidence == 0.92
    assert "15 jours" in parsed.delta_summary
    assert parsed.target_article == "Article 5"
    assert parsed.analysis_mode == "RAG_LLM"


def test_surtransposition_checker_uses_gpu_endpoint_before_ollama(monkeypatch):
    import requests as req_mod

    monkeypatch.setenv("BOURBON_GPU_ENDPOINT", "http://127.0.0.1:1234/v1")
    monkeypatch.setenv("BOURBON_LLM_API_KEY", "gpu-secret-token")

    captured = {}

    class _FakeResp:
        status_code = 200

        def json(self):
            return {
                "choices": [
                    {
                        "message": {
                            "content": '{"status": "NATIONAL_ADDITION", "confidence": 0.87, "delta_summary": "Précision nationale via GPU endpoint."}'
                        }
                    }
                ]
            }

    def _fake_post(url, headers=None, json=None, timeout=None):
        captured["url"] = url
        captured["headers"] = headers or {}
        captured["json"] = json or {}
        return _FakeResp()

    monkeypatch.setattr(req_mod, "post", _fake_post)

    checker = SurtranspositionChecker()
    res = checker.analyze_amendment(
        "Un comité de suivi est institué par décret.",
        target_article="Article 3",
    )

    assert captured["url"] == "http://127.0.0.1:1234/v1/chat/completions"
    assert captured["headers"].get("Authorization") == "Bearer gpu-secret-token"
    assert res.analysis_mode == "RAG_LLM"
    assert res.status == "NATIONAL_ADDITION"
    assert res.confidence == 0.87


def test_surtransposition_route_passes_gpu_endpoint_when_omitted(monkeypatch):
    from fastapi.testclient import TestClient
    import api.routers.compliance as compliance_mod
    from api.index import app

    monkeypatch.setenv("BOURBON_GPU_ENDPOINT", "http://127.0.0.1:1234/v1")
    monkeypatch.setenv("BOURBON_LLM_API_KEY", "route-gpu-key")

    seen = {}

    class _FakeChecker:
        def analyze_amendment(self, **kwargs):
            seen.update(kwargs)
            return SurtranspositionAnalysisResult(
                status="STRICT_TRANSPOSITION",
                confidence=0.91,
                delta_summary="Routage GPU OK.",
                target_article=kwargs.get("target_article"),
                analysis_mode="RAG_LLM",
            )

    monkeypatch.setattr(compliance_mod, "get_surtransposition_checker", lambda: _FakeChecker())

    client = TestClient(app)
    resp = client.post(
        "/api/v2/surtransposition",
        json={
            "amendement_uid": "AM-GPU-1",
            "dispositif": "Transposition conforme à la directive.",
            "article_vise": "Article 1er",
        },
    )
    assert resp.status_code == 200
    assert seen["llm_endpoint"] == "http://127.0.0.1:1234/v1"
    assert seen["api_key"] == "route-gpu-key"
    assert resp.json()["analysis_mode"] == "RAG_LLM"
