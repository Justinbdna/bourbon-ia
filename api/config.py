"""
api/config.py — Configuration centralisée de Bourbon.IA
=======================================================
Centralise les variables d'environnement, constantes LLM/Groq/CORS,
plafonds Pydantic (`MAX_AMENDEMENTS_LIMIT`) et le sémaphore de sérialisation locale.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Optional

from dotenv import load_dotenv

load_dotenv()

# ── Métadonnées & Middlewares FastAPI ──
APP_TITLE: str = "Bourbon.IA"
APP_DESCRIPTION: str = "Assistant législatif 100% local — API du hackathon AN 2026"
APP_VERSION: str = "0.1.0"
GZIP_MINIMUM_SIZE: int = 1024

CORS_ALLOW_ORIGIN_REGEX: str = r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$"
CORS_ALLOW_ORIGINS: list[str] = [
    "https://bourbon-ia.vercel.app",
    "http://localhost:5173",
    "http://localhost:3000",
    "http://127.0.0.1:5173",
]

# ── Limites de validation Pydantic ──
MAX_AMENDEMENTS_LIMIT: int = int(os.getenv("BOURBON_MAX_AMENDEMENTS", "25000"))

# ── Constantes LLM / Groq / Ollama / Embeddings ──
GROQ_ENDPOINT: str = "https://api.groq.com/openai/v1"
# Modèle de la démo publique (groq_auto). llama-3.3-70b-versatile renvoie une
# erreur 404 (NotFoundError) avec la clé du projet : GROQ_MODEL permet d'en changer.
GROQ_DEMO_MODEL_DEFAUT: str = "openai/gpt-oss-20b"

DEFAULT_LOCAL_LLM_ENDPOINT: str = "http://localhost:1234/v1"
DEFAULT_LOCAL_MODEL: str = "local-model"
OLLAMA_DEFAULT_URL: str = "http://localhost:11434/api/generate"
OLLAMA_DEFAULT_MODEL: str = "mistral"

DEFAULT_EMBEDDING_ENDPOINT: str = "http://localhost:1234/v1"
DEFAULT_EMBEDDING_MODEL: str = "text-embedding-nomic-embed-text-v1.5"

TRICOTEUSES_DEFAULT_URL: str = "https://parlement.tricoteuses.fr"
TRICOTEUSES_DEFAULT_TIMEOUT: float = 30.0

# Sémaphore global partagé : sérialise tous les appels vers un serveur LLM local
# (LM Studio / Ollama configuré en Parallel: 1) afin d'éviter les files d'attente
# concurrentes et les coupures « Client disconnected ».
LOCAL_LLM_SEMAPHORE: asyncio.Semaphore = asyncio.Semaphore(1)
_LOCAL_LLM_SEMAPHORE = LOCAL_LLM_SEMAPHORE


def is_cloud_vercel() -> bool:
    """Retourne True lorsque l'application s'exécute dans l'environnement Vercel."""
    return os.environ.get("VERCEL") == "1"


def textes_distants_actifs(default: str = "1") -> bool:
    """Indique si les appels réseau distants (Tricoteuses / textes AN) sont autorisés."""
    return os.getenv("BOURBON_TEXTES_DISTANTS", default).strip().lower() not in (
        "0",
        "false",
        "non",
        "off",
    )


def rag_distant_actif() -> bool:
    """Indique si l'enrichissement RAG distant par amendement est activé (opt-in strict)."""
    return os.getenv("BOURBON_TEXTES_DISTANTS", "0").strip() == "1"


def get_tricoteuses_url() -> str:
    return os.environ.get("TRICOTEUSES_API_URL", TRICOTEUSES_DEFAULT_URL).rstrip("/")


def get_tricoteuses_timeout() -> float:
    return float(os.environ.get("TRICOTEUSES_TIMEOUT", str(TRICOTEUSES_DEFAULT_TIMEOUT)))


def get_ollama_url() -> str:
    return os.getenv("OLLAMA_URL", OLLAMA_DEFAULT_URL)


def get_ollama_model() -> str:
    return os.getenv("OLLAMA_MODEL", OLLAMA_DEFAULT_MODEL)


def get_embedding_endpoint() -> Optional[str]:
    return os.getenv("BOURBON_EMBEDDING_ENDPOINT")


def get_embedding_model() -> str:
    return os.getenv("BOURBON_EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL)


def nettoyer_cle_api(brute: Optional[str]) -> str:
    """
    Retire ce qu'un copier-coller ajoute souvent autour d'une clé (guillemets,
    espaces, retour à la ligne, « Bearer », « GROQ_API_KEY= »).
    """
    if brute is None:
        return ""
    s = str(brute).strip().strip("\"'` \t\r\n")
    if s.lower().startswith("bearer "):
        s = s[7:].strip().strip("\"'` \t\r\n")
    if s.startswith("GROQ_API_KEY="):
        s = s[len("GROQ_API_KEY="):].strip().strip("\"'` \t\r\n")
    return s


def cle_groq_serveur() -> str:
    """Clé Groq de la démo : GROQ_API_KEY (ou VITE_GROQ_API_KEY / GROQ_KEY), nettoyée."""
    return nettoyer_cle_api(
        os.getenv("GROQ_API_KEY") or os.getenv("VITE_GROQ_API_KEY") or os.getenv("GROQ_KEY")
    )


def modele_groq_serveur() -> str:
    """Modèle Groq de la démo publique."""
    return os.getenv("GROQ_MODEL", "").strip() or GROQ_DEMO_MODEL_DEFAUT


def est_llm_local(provider: Optional[str], endpoint: Optional[str]) -> bool:
    """Retourne True si l'appel cible un serveur LLM local."""
    prov = (provider or "").strip().lower()
    if prov == "local":
        return True
    if prov in ("groq", "groq_auto"):
        return False
    try:
        from api.llm_semantic_engine import is_local_endpoint
    except ModuleNotFoundError:
        from llm_semantic_engine import is_local_endpoint
    return is_local_endpoint(endpoint)


def modele_llm(payload: Any) -> str:
    """Modèle effectivement appelé : imposé par le serveur en mode groq_auto."""
    if getattr(payload, "provider", None) == "groq_auto":
        return modele_groq_serveur()
    return getattr(payload, "model", None) or DEFAULT_LOCAL_MODEL


def parametres_llm(payload: Any) -> tuple[str, str]:
    """
    Renvoie (endpoint, clé API) pour l'appel LLM.

    Mode « groq_auto » (démo publique) : la clé est lue dans la variable
    d'environnement GROQ_API_KEY du serveur — jamais dans le code ni envoyée
    au navigateur. L'endpoint est alors FORCÉ sur Groq.
    """
    if getattr(payload, "provider", None) == "groq_auto":
        cle = cle_groq_serveur()
        if not cle:
            logging.warning(
                "Mode groq_auto demandé mais GROQ_API_KEY absente de l'environnement serveur."
            )
        return GROQ_ENDPOINT, cle or "cle-absente"
    endpoint = getattr(payload, "llm_endpoint", None) or getattr(
        payload, "base_url", DEFAULT_LOCAL_LLM_ENDPOINT
    )
    raw_key = getattr(payload, "api_key", None)
    return endpoint, nettoyer_cle_api(raw_key) or (raw_key or "")


# Alias rétrocompatibilité interne
_nettoyer_cle_api = nettoyer_cle_api
_cle_groq_serveur = cle_groq_serveur
_est_llm_local = est_llm_local
_modele_llm = modele_llm
_parametres_llm = parametres_llm
