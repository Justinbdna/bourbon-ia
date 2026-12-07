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
APP_VERSION: str = "2.1.0"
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
DEFAULT_RERANKER_MODEL: str = "BAAI/bge-reranker-v2-m3"
DEFAULT_LLM_CONCURRENCY: int = 1
DEFAULT_LLM_TIMEOUT: float = 120.0

TRICOTEUSES_DEFAULT_URL: str = "https://parlement.tricoteuses.fr"
TRICOTEUSES_DEFAULT_TIMEOUT: float = 30.0


def _parse_csv_env(*var_names: str) -> list[str]:
    """Fusionne et déduplique des variables d'environnement séparées par virgules."""
    items: list[str] = []
    seen: set[str] = set()
    for name in var_names:
        raw = os.getenv(name, "")
        for part in raw.split(","):
            val = part.strip()
            if val and val not in seen:
                seen.add(val)
                items.append(val)
    return items


def get_llm_allowlist() -> list[str]:
    """Retourne la liste des hôtes, wildcards, IP ou CIDR VPN autorisés pour les endpoints IA."""
    return _parse_csv_env(
        "BOURBON_LLM_ALLOWLIST",
        "BOURBON_LLM_ALLOWLIST_HOSTS",
        "BOURBON_LLM_ALLOWLIST_CIDRS",
    )


def get_llm_concurrency() -> int:
    """Retourne la concurrence maximale des appels LLM (bornée >= 1)."""
    raw = os.getenv("BOURBON_LLM_CONCURRENCY", str(DEFAULT_LLM_CONCURRENCY)).strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return DEFAULT_LLM_CONCURRENCY


def get_llm_timeout() -> float:
    """Retourne le timeout HTTP par défaut pour les appels LLM (en secondes)."""
    raw = os.getenv("BOURBON_LLM_TIMEOUT", str(DEFAULT_LLM_TIMEOUT)).strip()
    try:
        val = float(raw)
        return val if val > 0 else DEFAULT_LLM_TIMEOUT
    except ValueError:
        return DEFAULT_LLM_TIMEOUT


# Sémaphore global partagé : sérialise (ou borne selon BOURBON_LLM_CONCURRENCY) les appels
# vers le serveur LLM afin d'éviter les files d'attente concurrentes et les coupures.
_INITIAL_LLM_CONCURRENCY: int = get_llm_concurrency()
LOCAL_LLM_SEMAPHORE: asyncio.Semaphore = asyncio.Semaphore(_INITIAL_LLM_CONCURRENCY)
_LOCAL_LLM_SEMAPHORE = LOCAL_LLM_SEMAPHORE
_LLM_SEMAPHORES: dict[tuple[str, int], asyncio.Semaphore] = {}


def get_llm_semaphore(endpoint: Optional[str] = None) -> asyncio.Semaphore:
    """Retourne un sémaphore asyncio dimensionné par `get_llm_concurrency()`."""
    concurrency = get_llm_concurrency()
    key = (str(endpoint).strip().rstrip("/").lower() if endpoint else "") or "__default__"
    if key == "__default__" and concurrency == _INITIAL_LLM_CONCURRENCY:
        return LOCAL_LLM_SEMAPHORE
    cache_key = (key, concurrency)
    sem = _LLM_SEMAPHORES.get(cache_key)
    if sem is None:
        sem = asyncio.Semaphore(concurrency)
        _LLM_SEMAPHORES[cache_key] = sem
    return sem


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
    val = os.getenv("BOURBON_EMBEDDING_ENDPOINT", "").strip()
    return val or None


def get_embedding_model() -> str:
    return os.getenv("BOURBON_EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL).strip() or DEFAULT_EMBEDDING_MODEL


def get_gpu_endpoint() -> Optional[str]:
    """Retourne l'endpoint du serveur GPU (vLLM / LiteLLM) configuré côté serveur."""
    val = (os.getenv("BOURBON_GPU_ENDPOINT") or os.getenv("LLM_API_URL") or "").strip()
    return val or None


def get_tei_endpoint() -> Optional[str]:
    """Retourne l'endpoint TEI / Embeddings configuré côté serveur."""
    val = (os.getenv("BOURBON_TEI_ENDPOINT") or os.getenv("BOURBON_EMBEDDING_ENDPOINT") or "").strip()
    return val or None


def get_reranker_endpoint() -> Optional[str]:
    """Retourne l'endpoint du service Reranker configuré côté serveur."""
    val = os.getenv("BOURBON_RERANKER_ENDPOINT", "").strip()
    return val or None


def get_reranker_model() -> str:
    """Retourne le modèle Reranker configuré côté serveur."""
    return os.getenv("BOURBON_RERANKER_MODEL", DEFAULT_RERANKER_MODEL).strip() or DEFAULT_RERANKER_MODEL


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


def get_llm_api_key() -> str:
    """Retourne la clé API du serveur GPU / LLM (BOURBON_LLM_API_KEY), nettoyée."""
    return nettoyer_cle_api(os.getenv("BOURBON_LLM_API_KEY"))


def get_embedding_api_key() -> str:
    """Retourne la clé API TEI / Embeddings (fallback sur BOURBON_LLM_API_KEY)."""
    return nettoyer_cle_api(os.getenv("BOURBON_EMBEDDING_API_KEY") or os.getenv("BOURBON_LLM_API_KEY"))


def get_reranker_api_key() -> str:
    """Retourne la clé API Reranker (fallback sur BOURBON_LLM_API_KEY)."""
    return nettoyer_cle_api(os.getenv("BOURBON_RERANKER_API_KEY") or os.getenv("BOURBON_LLM_API_KEY"))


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
    explicit_endpoint = getattr(payload, "llm_endpoint", None) or getattr(payload, "base_url", None)
    if isinstance(explicit_endpoint, str):
        explicit_endpoint = explicit_endpoint.strip() or None
    endpoint = explicit_endpoint or get_gpu_endpoint() or DEFAULT_LOCAL_LLM_ENDPOINT

    raw_key = getattr(payload, "api_key", None)
    cleaned_key = nettoyer_cle_api(raw_key) or (raw_key or "")
    if not cleaned_key or cleaned_key == "local-key":
        env_key = get_llm_api_key()
        if env_key:
            cleaned_key = env_key
    return endpoint, cleaned_key


# Alias rétrocompatibilité interne
_nettoyer_cle_api = nettoyer_cle_api
_cle_groq_serveur = cle_groq_serveur
_est_llm_local = est_llm_local
_modele_llm = modele_llm
_parametres_llm = parametres_llm
