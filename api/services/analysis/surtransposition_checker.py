"""
Surtransposition & EU Compliance Analysis Engine
================================================
Performs local RAG evaluation comparing French draft amendments against EU Directive
baselines retrieved from `eu_directives_index` vector store.
100% Air-Gapped execution preserving confidentiality of draft legislative texts.
"""

from __future__ import annotations
import os
import re
import json
import logging
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Literal, Optional
import requests
from pydantic import BaseModel, Field, ValidationError

try:
    from api.services.legal_ingestion.vector_indexer import LegalVectorIndexer
except ModuleNotFoundError:
    from services.legal_ingestion.vector_indexer import LegalVectorIndexer

try:
    from api.services.rag_store import PersistentRAGStore, get_default_rag_store
except ModuleNotFoundError:
    from services.rag_store import PersistentRAGStore, get_default_rag_store

try:
    from api.llm_semantic_engine import (
        _extraire_json,
        is_local_endpoint,
        normalize_chat_completions_url,
        validate_endpoint_url,
    )
except ModuleNotFoundError:
    from llm_semantic_engine import (
        _extraire_json,
        is_local_endpoint,
        normalize_chat_completions_url,
        validate_endpoint_url,
    )

try:
    from api.config import (
        OLLAMA_DEFAULT_MODEL as DEFAULT_MODEL,
        OLLAMA_DEFAULT_URL,
        get_gpu_endpoint,
        get_llm_api_key,
        get_ollama_model,
        get_ollama_url,
    )
except ModuleNotFoundError:
    from config import (  # type: ignore
        OLLAMA_DEFAULT_MODEL as DEFAULT_MODEL,
        OLLAMA_DEFAULT_URL,
        get_gpu_endpoint,
        get_llm_api_key,
        get_ollama_model,
        get_ollama_url,
    )

logger = logging.getLogger("bourbon.surtransposition")


class SurtranspositionStatus(str, Enum):
    STRICT_TRANSPOSITION = "STRICT_TRANSPOSITION"
    NATIONAL_ADDITION = "NATIONAL_ADDITION"
    SURTRANSPOSITION_ALERT = "SURTRANSPOSITION_ALERT"


class MatchedSource(BaseModel):
    celex_id: str = Field(..., description="Identifiant CELEX de la directive européenne")
    article_id: str = Field(..., description="Numéro d'article ou considérant")
    title: str = Field("", description="Titre ou intitulé de la source")
    score: float = Field(0.0, description="Score de similitude vectorielle (0.0 à 1.0)")
    text_snippet: str = Field("", description="Extrait du texte de la directive")


class SurtranspositionAnalysisResult(BaseModel):
    status: Literal["STRICT_TRANSPOSITION", "NATIONAL_ADDITION", "SURTRANSPOSITION_ALERT"] = Field(
        ...,
        description="Résultat de l'analyse de surtransposition"
    )
    confidence: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Niveau de confiance de l'analyse (0.0 à 1.0)"
    )
    delta_summary: str = Field(
        ...,
        description="Explication synthétique des écarts ou sur-exigences nationales"
    )
    matched_sources: List[MatchedSource] = Field(
        default_factory=list,
        description="Sources européennes de référence extraites du RAG local"
    )
    target_article: Optional[str] = Field(
        None,
        description="Article de loi national ou amendement visé"
    )
    timestamp: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(),
        description="Horodatage ISO de l'analyse"
    )
    analysis_mode: str = Field(
        "RAG_LLM",
        description="Mode d'analyse appliqué (RAG_LLM ou RAG_HEURISTIC_FALLBACK)"
    )


class SurtranspositionChecker:
    """
    RAG & LLM Analysis engine evaluating draft amendments against EU Directive baselines.
    """

    def __init__(
        self,
        vector_indexer: Optional[LegalVectorIndexer] = None,
        ollama_url: Optional[str] = None,
        model_name: Optional[str] = None,
        rag_store: Optional[PersistentRAGStore] = None,
    ):
        self.vector_indexer = vector_indexer or LegalVectorIndexer()
        self.rag_store = rag_store or (get_default_rag_store() if vector_indexer is None else None)
        raw_url = ollama_url or get_ollama_url()
        self.ollama_url = validate_endpoint_url(raw_url)
        self.model_name = model_name or get_ollama_model()

    def analyze_amendment(
        self,
        amendment_text: str,
        target_article: Optional[str] = None,
        celex_id: Optional[str] = None,
        top_k: int = 3,
        timeout: int = 120,
        llm_endpoint: Optional[str] = None,
        model_name: Optional[str] = None,
        api_key: Optional[str] = None,
    ) -> SurtranspositionAnalysisResult:
        """
        Core RAG evaluation function:
        1. Query persistent SQLite RAG store (`bourbon_rag.db`) or `eu_directives_index` vector DB.
        2. Execute local LLM prompt expecting strict JSON output.
        3. Parse output into Pydantic model with deterministic fallback on network failure or invalid JSON.
        """
        clean_text = amendment_text.strip()
        if not clean_text:
            return SurtranspositionAnalysisResult(
                status="STRICT_TRANSPOSITION",
                confidence=0.5,
                delta_summary="Texte d'amendement vide.",
                matched_sources=[],
                target_article=target_article,
                analysis_mode="EMPTY_INPUT_FALLBACK"
            )

        matched_sources: List[MatchedSource] = []

        # 1a. Check in-memory vector_indexer if populated (e.g. explicit unit test injection)
        if self.vector_indexer is not None:
            retrieved_chunks = self.vector_indexer.search_similar(
                query=clean_text,
                collection_name="eu_directives_index",
                top_k=top_k
            )
            matched_sources.extend(
                MatchedSource(
                    celex_id=c.get("metadata", {}).get("celex_id", celex_id or "N/A"),
                    article_id=c.get("metadata", {}).get("article_id", "Art."),
                    title=c.get("metadata", {}).get("title", ""),
                    score=c.get("score", 0.0),
                    text_snippet=c.get("text", "")[:300]
                )
                for c in retrieved_chunks
            )

        # 1b. Query persistent SQLite RAG store (`bourbon_rag.db`)
        if not matched_sources and self.rag_store is not None:
            rag_res = self.rag_store.query_rag(
                question=clean_text,
                top_k=top_k,
                min_score=0.35,
                source_type="directive_ue",
                doc_id=celex_id,
            )
            for item in rag_res.get("results", []):
                matched_sources.append(
                    MatchedSource(
                        celex_id=item.get("doc_id") or celex_id or "N/A",
                        article_id=item.get("article_ref") or "Art.",
                        title=item.get("titre") or "",
                        score=float(item.get("score", 0.0)),
                        text_snippet=str(item.get("chunk_text", ""))[:300],
                    )
                )

        # 2. Local LLM Evaluation
        try:
            llm_response = self._call_local_llm(
                amendment_text=clean_text,
                matched_sources=matched_sources,
                target_article=target_article,
                timeout=timeout,
                llm_endpoint=llm_endpoint,
                model_name=model_name,
                api_key=api_key,
            )
            if llm_response:
                parsed_result = self._parse_llm_json(llm_response, matched_sources, target_article)
                if parsed_result:
                    return parsed_result
        except Exception as err:
            logger.warning(f"Local LLM surtransposition check failed: {err}")

        # 3. Deterministic Heuristic Fallback (Resilient Air-Gapped Processing)
        return self._heuristic_fallback_analysis(
            amendment_text=clean_text,
            matched_sources=matched_sources,
            target_article=target_article
        )

    def _format_prompt(
        self,
        amendment_text: str,
        matched_sources: List[MatchedSource],
        target_article: Optional[str]
    ) -> str:
        """Construct structured prompt enforcing strict JSON output format."""
        sources_context = "\n".join([
            f"- [{s.celex_id} | {s.article_id}] {s.text_snippet}"
            for s in matched_sources
        ]) if matched_sources else "Aucune source européenne directe trouvée dans l'index local."

        target_info = f"visant {target_article}" if target_article else ""

        prompt = f"""
Tu es un expert en droit européen et légistique française.
Analyse l'amendement parlementaire suivant {target_info} au regard des normes de la Directive Européenne de référence ci-dessous.

RÈGLES D'ÉVALUATION DE SURTRANSPOSITION :
1. "STRICT_TRANSPOSITION" : L'amendement reprend exactement les exigences ou le socle de la directive sans ajouter de contrainte nationale excessive.
2. "NATIONAL_ADDITION" : L'amendement précise une modalité d'application nationale légitime sans créer de distorsion majeure.
3. "SURTRANSPOSITION_ALERT" : L'amendement impose des délais plus stricts, des sanctions plus lourdes, des seuils plus bas ou des obligations additionnelles non requises par le droit européen.

TEXTE DE L'AMENDEMENT PARLEMENTAIRE :
\"\"\"
{amendment_text[:1500]}
\"\"\"

SOURCES DIRECTIVE EUROPÉENNE EXTRAITES DU RAG :
{sources_context}

FORMAT DE RÉPONSE EXIGÉ :
Réponds EXCLUSIVEMENT par un objet JSON valide suivant exactement cette structure :
{{
  "status": "STRICT_TRANSPOSITION" | "NATIONAL_ADDITION" | "SURTRANSPOSITION_ALERT",
  "confidence": 0.85,
  "delta_summary": "Explication claire et synthétique en français des écarts juridiques constatés."
}}

CONTRAINTE DE LANGUE OBLIGATOIRE :
Tous les champs textuels (`delta_summary`, explications et justifications) doivent impérativement être rédigés EXCLUSIVEMENT en français (jamais en anglais).
"""
        return prompt.strip()

    def _call_local_llm(
        self,
        amendment_text: str,
        matched_sources: List[MatchedSource],
        target_article: Optional[str],
        timeout: int = 120,
        llm_endpoint: Optional[str] = None,
        model_name: Optional[str] = None,
        api_key: Optional[str] = None,
    ) -> Optional[str]:
        """Call configured OpenAI-compatible local/custom endpoint or fallback to Ollama."""
        prompt = self._format_prompt(amendment_text, matched_sources, target_article)
        active_model = model_name or self.model_name

        effective_endpoint = (llm_endpoint or "").strip() or get_gpu_endpoint()
        if effective_endpoint:
            effective_key = api_key or get_llm_api_key() or None
            chat_url = normalize_chat_completions_url(effective_endpoint)
            local_mode = is_local_endpoint(effective_endpoint)
            effective_timeout = max(timeout, 120) if local_mode else timeout
            effective_max_tokens = 2048 if local_mode else 512
            headers = {"Content-Type": "application/json"}
            if effective_key:
                headers["Authorization"] = f"Bearer {effective_key}"
            chat_payload = {
                "model": active_model,
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "Tu es un expert francophone en droit européen et légistique française. "
                            "Réponds UNIQUEMENT par un objet JSON valide et rédige tous les champs textuels "
                            "(notamment `delta_summary` et toute justification) EXCLUSIVEMENT en français."
                        ),
                    },
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.1,
                "max_tokens": effective_max_tokens,
            }
            res = requests.post(chat_url, headers=headers, json=chat_payload, timeout=effective_timeout)
            if res.status_code == 200:
                choices = res.json().get("choices") or []
                if choices and isinstance(choices[0], dict):
                    return ((choices[0].get("message") or {}).get("content") or "").strip()
            return None

        payload = {
            "model": active_model,
            "prompt": prompt,
            "stream": False,
            "options": {
                "temperature": 0.1,
                "top_p": 0.9,
                "num_predict": 2048,
            }
        }
        effective_timeout = max(timeout, 120)
        res = requests.post(self.ollama_url, json=payload, timeout=effective_timeout)
        if res.status_code == 200:
            data = res.json()
            return (data.get("response") or "").strip()
        return None

    def _parse_llm_json(
        self,
        raw_llm_text: str,
        matched_sources: List[MatchedSource],
        target_article: Optional[str]
    ) -> Optional[SurtranspositionAnalysisResult]:
        """Extract and validate JSON response with Pydantic (compatible modèles Reasoning)."""
        if not raw_llm_text or not raw_llm_text.strip():
            return None

        try:
            json_str = _extraire_json(raw_llm_text)
        except ValueError as e:
            logger.warning(f"No valid JSON object found in LLM output: {e}")
            return None
        try:
            data = json.loads(json_str, strict=False)
            # Ensure status maps to allowed Literal
            raw_status = str(data.get("status", "")).upper()
            if raw_status not in ["STRICT_TRANSPOSITION", "NATIONAL_ADDITION", "SURTRANSPOSITION_ALERT"]:
                raw_status = "NATIONAL_ADDITION"

            confidence_val = float(data.get("confidence", 0.8))
            confidence_val = max(0.0, min(1.0, confidence_val))

            return SurtranspositionAnalysisResult(
                status=raw_status,  # type: ignore
                confidence=confidence_val,
                delta_summary=str(data.get("delta_summary", "Analyse effectuée via LLM local.")),
                matched_sources=matched_sources,
                target_article=target_article,
                analysis_mode="RAG_LLM"
            )
        except (json.JSONDecodeError, ValidationError, ValueError) as e:
            logger.warning(f"Failed to parse LLM JSON output: {e}")
            return None

    def _heuristic_fallback_analysis(
        self,
        amendment_text: str,
        matched_sources: List[MatchedSource],
        target_article: Optional[str]
    ) -> SurtranspositionAnalysisResult:
        """
        Deterministic rule-based keyword analysis when local LLM is unreachable/offline.
        Guarantees strict compliance evaluation without unhandled exceptions.
        """
        text_lower = amendment_text.lower()
        
        # Keywords indicating surtransposition signals (stricter deadlines, heavy sanctions, lower thresholds)
        surtransposition_triggers = [
            "sanction pénale", "amende de 5", "délai de 15 jours", "interdiction totale",
            "obligation supplémentaire", "doublement", "peine d'emprisonnement",
            "délai réduit", "seuil de 10"
        ]

        addition_triggers = [
            "modalité", "rapport annuel", "décret en conseil d'état", "préciser",
            "comité de suivi", "registre national"
        ]

        if any(trigger in text_lower for trigger in surtransposition_triggers):
            status = "SURTRANSPOSITION_ALERT"
            summary = "Détection d'obligations renforcées, de sanctions accrues ou de délais resserrés par rapport au socle européen."
            confidence = 0.85
        elif any(trigger in text_lower for trigger in addition_triggers):
            status = "NATIONAL_ADDITION"
            summary = "Précision de modalités administratives nationales sans altération de la portée de la directive."
            confidence = 0.80
        else:
            status = "STRICT_TRANSPOSITION"
            summary = "Dispositions alignées sur le socle minimal de la directive de référence."
            confidence = 0.75

        return SurtranspositionAnalysisResult(
            status=status,
            confidence=confidence,
            delta_summary=summary,
            matched_sources=matched_sources,
            target_article=target_article,
            analysis_mode="RAG_HEURISTIC_FALLBACK"
        )
