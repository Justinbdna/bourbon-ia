"""
tests/test_api_routes_regression.py — Tests de non-régression de la modularisation API (Ref #12)
==================================================================================================
Valide :
  1. La présence de toutes les routes `/api/*` et `/api/v2/*` attendues et leurs méthodes HTTP.
  2. Le fonctionnement de `POST /api/v2/surtransposition` (plat, unitaire, batch) sans appel cassé
     type `get_cached_result` sur `SurtranspositionChecker`.
  3. L'application de `MAX_AMENDEMENTS_LIMIT` par Pydantic sur les routes (y compris `/api/v2/rules/evaluate`).
  4. La compacité de `api/index.py` (< 200 lignes) et la présence des ré-exports de compatibilité.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import api.index as api_index
from api import config as api_config
from api.index import app
from api.services.analysis.surtransposition_checker import SurtranspositionChecker

client = TestClient(app)


EXPECTED_ROUTES: set[tuple[str, str]] = {
    ("GET", "/api/health"),
    ("POST", "/api/normalize"),
    ("POST", "/api/v2/normaliser"),
    ("GET", "/api/participants"),
    ("GET", "/api/v2/dossiers"),
    ("GET", "/api/v2/dossiers/{dossier_uid}/liasses"),
    ("GET", "/api/v2/dossiers/{dossier_uid}/amendements"),
    ("POST", "/api/v2/mecanique"),
    ("POST", "/api/v2/analyser"),
    ("POST", "/api/v2/analyser-llm"),
    ("POST", "/api/v2/resumer"),
    ("POST", "/api/v2/surtransposition"),
    ("GET", "/api/v2/rag/status"),
    ("POST", "/api/v2/rag/ingest"),
    ("POST", "/api/v2/rag/query"),
    ("GET", "/api/v2/export-prejaune"),
    ("POST", "/api/v2/export-prejaune"),
    ("POST", "/api/v2/classer-regles"),
    ("POST", "/api/v2/rules/ingest"),
    ("POST", "/api/v2/rules/evaluate"),
    ("POST", "/api/v2/hatvp/ingest"),
    ("POST", "/api/v2/hatvp/check-influence"),
    ("POST", "/api/v2/debunker/ingest"),
    ("POST", "/api/v2/debunker/check-history"),
    ("POST", "/api/v2/jobs/submit"),
    ("GET", "/api/v2/jobs/{job_id}"),
}


def _collect_api_routes(routes) -> set[tuple[str, str]]:
    registered: set[tuple[str, str]] = set()
    for route in routes:
        if isinstance(route, APIRoute):
            for method in route.methods or ():
                if method not in ("HEAD", "OPTIONS"):
                    registered.add((method, route.path))
        elif hasattr(route, "original_router") and hasattr(route.original_router, "routes"):
            registered.update(_collect_api_routes(route.original_router.routes))
        elif hasattr(route, "routes"):
            registered.update(_collect_api_routes(route.routes))
    return registered


def test_all_expected_api_routes_registered():
    registered = _collect_api_routes(app.routes)

    missing = EXPECTED_ROUTES - registered
    assert not missing, f"Routes manquantes après modularisation : {sorted(missing)}"

    # Vérifie également l'exposition dans le schéma OpenAPI
    openapi_paths = app.openapi().get("paths", {})
    for method, path in EXPECTED_ROUTES:
        assert path in openapi_paths, f"Chemin absent d'OpenAPI : {path}"
        assert method.lower() in openapi_paths[path], f"Méthode {method} absente pour {path}"


def test_api_index_under_200_lines_and_compat_exports():
    index_path = Path(__file__).resolve().parent.parent / "api" / "index.py"
    lines = index_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) < 200, f"api/index.py trop long : {len(lines)} lignes (objectif < 200)"

    for symbol in (
        "app",
        "_build_enriched",
        "_inject_textes_reference",
        "_to_frontend",
        "normaliser_amendement",
        "clean_html_text",
        "strip_html_for_display",
        "extract_dispositif_raw",
        "extract_expose_sommaire",
        "format_article_title",
    ):
        assert hasattr(api_index, symbol), f"Symbole de compatibilité manquant dans api.index : {symbol}"


def test_surtransposition_endpoint_and_checker_no_broken_cache_method():
    assert not hasattr(SurtranspositionChecker, "get_cached_result")

    # Cas 1 : à plat
    r_flat = client.post(
        "/api/v2/surtransposition",
        json={
            "amendement_uid": "AM-SURT-1",
            "dispositif": "Une sanction pénale de 5 millions d'euros est instituée.",
            "article_vise": "Article 1er",
        },
    )
    assert r_flat.status_code == 200
    assert r_flat.json()["status"] == "SURTRANSPOSITION_ALERT"
    assert r_flat.json()["amendement_uid"] == "AM-SURT-1"

    # Cas 2 : unitaire via `amendement`
    r_single = client.post(
        "/api/v2/surtransposition",
        json={
            "amendement": {
                "uid": "AM-SURT-2",
                "dispositif": "<p>Un décret en conseil d'état précise les modalités d'application.</p>",
                "article": "Article 2",
            }
        },
    )
    assert r_single.status_code == 200
    assert r_single.json()["status"] == "NATIONAL_ADDITION"
    assert r_single.json()["amendement_uid"] == "AM-SURT-2"


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/v2/rules/evaluate", {"amendements": [{"uid": "A"}] * (api_config.MAX_AMENDEMENTS_LIMIT + 1)}),
        ("/api/v2/classer-regles", {"amendements": [{"uid": "A"}] * (api_config.MAX_AMENDEMENTS_LIMIT + 1)}),
        ("/api/v2/jobs/submit", {"amendements": [{"uid": "A"}] * (api_config.MAX_AMENDEMENTS_LIMIT + 1)}),
    ],
)
def test_pydantic_enforces_max_amendements_limit(path: str, body: dict):
    resp = client.post(path, json=body)
    assert resp.status_code == 422
