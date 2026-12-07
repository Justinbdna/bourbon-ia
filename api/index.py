"""
api/index.py — Point d'entrée FastAPI modulaire de Bourbon.IA
===============================================================
Assemble l'application FastAPI, les middlewares de transport/CORS et les
routeurs spécialisés (`api/routers/*`), tout en conservant les ré-exports
de compatibilité pour `api/mcp_server.py` et la suite de tests.
"""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

try:
    from api.config import (
        APP_DESCRIPTION,
        APP_TITLE,
        APP_VERSION,
        CORS_ALLOW_ORIGINS,
        CORS_ALLOW_ORIGIN_REGEX,
        GROQ_DEMO_MODEL_DEFAUT,
        GROQ_ENDPOINT,
        GZIP_MINIMUM_SIZE,
        MAX_AMENDEMENTS_LIMIT,
        _LOCAL_LLM_SEMAPHORE,
        _cle_groq_serveur,
        _est_llm_local,
        _modele_llm,
        _nettoyer_cle_api,
        _parametres_llm,
    )
    from api.legal_helpers import (
        clean_html_text,
        extract_dispositif_raw,
        extract_expose_sommaire,
        format_article_title,
        strip_html_for_display,
    )
    from api.routers import (
        classification_router,
        compliance_router,
        dossiers_router,
        health_router,
        jobs_router,
    )
    from api.routers.compliance import get_surtransposition_checker
    from api.schemas import (
        AnalyzeRequest,
        AnalyzeResult,
        ResumeRequest,
        V2AnalyzeRequest,
        V2AnalyzeSingleRequest,
    )
    from api.services.amendment_mapper import (
        _build_enriched,
        _enrichir_a_import,
        _inject_textes_reference,
        _nettoyer_html,
        _resoudre_commission,
        _to_frontend,
        normaliser_amendement,
    )
    from api.transport import DecompressionRequetes, ReseauPriveAutorise
except ModuleNotFoundError:
    from config import (
        APP_DESCRIPTION,
        APP_TITLE,
        APP_VERSION,
        CORS_ALLOW_ORIGINS,
        CORS_ALLOW_ORIGIN_REGEX,
        GROQ_DEMO_MODEL_DEFAUT,
        GROQ_ENDPOINT,
        GZIP_MINIMUM_SIZE,
        MAX_AMENDEMENTS_LIMIT,
        _LOCAL_LLM_SEMAPHORE,
        _cle_groq_serveur,
        _est_llm_local,
        _modele_llm,
        _nettoyer_cle_api,
        _parametres_llm,
    )
    from legal_helpers import (
        clean_html_text,
        extract_dispositif_raw,
        extract_expose_sommaire,
        format_article_title,
        strip_html_for_display,
    )
    from routers import (
        classification_router,
        compliance_router,
        dossiers_router,
        health_router,
        jobs_router,
    )
    from routers.compliance import get_surtransposition_checker
    from schemas import (
        AnalyzeRequest,
        AnalyzeResult,
        ResumeRequest,
        V2AnalyzeRequest,
        V2AnalyzeSingleRequest,
    )
    from services.amendment_mapper import (
        _build_enriched,
        _enrichir_a_import,
        _inject_textes_reference,
        _nettoyer_html,
        _resoudre_commission,
        _to_frontend,
        normaliser_amendement,
    )
    from transport import DecompressionRequetes, ReseauPriveAutorise

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

app = FastAPI(title=APP_TITLE, description=APP_DESCRIPTION, version=APP_VERSION)

# Ordre Starlette : le dernier middleware ajouté est le plus externe.
# Vercel limite requêtes et réponses à 4,5 Mo : les gros échanges d'amendements
# voyagent compressés dans les deux sens (cf. api/transport.py).
app.add_middleware(DecompressionRequetes)
app.add_middleware(GZipMiddleware, minimum_size=GZIP_MINIMUM_SIZE)
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=CORS_ALLOW_ORIGIN_REGEX,
    allow_origins=CORS_ALLOW_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(ReseauPriveAutorise)

app.include_router(health_router)
app.include_router(dossiers_router)
app.include_router(classification_router)
app.include_router(compliance_router)
app.include_router(jobs_router)


def _mount_frontend_dist(target_app: FastAPI, dist_dir: Path) -> bool:
    index_html = dist_dir / "index.html"
    if not dist_dir.is_dir() or not index_html.is_file():
        return False
    dist_root = dist_dir.resolve()
    assets_dir = dist_dir / "assets"
    if assets_dir.is_dir():
        target_app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="frontend_assets")
    @target_app.get("/{full_path:path}", include_in_schema=False)
    async def _serve_spa(full_path: str):
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not Found")
        if full_path:
            candidate = (dist_dir / full_path).resolve()
            if candidate.is_file() and candidate.is_relative_to(dist_root):
                return FileResponse(candidate)
        return FileResponse(index_html)
    return True

_mount_frontend_dist(app, Path(__file__).resolve().parent.parent / "dist")
__all__ = [
    "app",
    "AnalyzeRequest",
    "AnalyzeResult",
    "V2AnalyzeRequest",
    "V2AnalyzeSingleRequest",
    "ResumeRequest",
    "MAX_AMENDEMENTS_LIMIT",
    "GROQ_ENDPOINT",
    "GROQ_DEMO_MODEL_DEFAUT",
    "_LOCAL_LLM_SEMAPHORE",
    "_cle_groq_serveur",
    "_est_llm_local",
    "_modele_llm",
    "_nettoyer_cle_api",
    "_parametres_llm",
    "clean_html_text",
    "strip_html_for_display",
    "extract_dispositif_raw",
    "extract_expose_sommaire",
    "format_article_title",
    "_nettoyer_html",
    "_enrichir_a_import",
    "normaliser_amendement",
    "_inject_textes_reference",
    "_resoudre_commission",
    "_build_enriched",
    "_to_frontend",
    "get_surtransposition_checker",
]
