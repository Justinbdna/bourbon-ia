"""
api/index.py — Point d'entrée FastAPI modulaire de Bourbon.IA
===============================================================
Assemble l'application FastAPI, les middlewares de transport/CORS et les
routeurs spécialisés (`api/routers/*`), tout en conservant les ré-exports
de compatibilité pour `api/mcp_server.py` et la suite de tests.
"""

from __future__ import annotations

import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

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

app = FastAPI(
    title=APP_TITLE,
    description=APP_DESCRIPTION,
    version=APP_VERSION,
)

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
