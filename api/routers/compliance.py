"""
api/routers/compliance.py — Conformité UE (Surtransposition), RAG, Règles 384, HATVP & Debunker
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional, Union

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

try:
    from api.config import (
        GROQ_ENDPOINT,
        LOCAL_LLM_SEMAPHORE,
        cle_groq_serveur,
        est_llm_local,
        get_gpu_endpoint,
        get_llm_api_key,
        modele_groq_serveur,
        nettoyer_cle_api,
    )
    from api.legal_helpers import extract_dispositif_raw, extract_expose_sommaire
    from api.llm_semantic_engine import sanitize_log_message
    from api.schemas import (
        DebunkerCheckRequest,
        DebunkerIngestPayload,
        DebunkerIngestRequest,
        HATVPCheckRequest,
        HATVPIngestPayload,
        HATVPIngestRequest,
        RAGIngestRequest,
        RAGQueryRequest,
        RulesEvaluatePayload,
        RulesEvaluateRequest,
        RulesIngestPayload,
        RulesIngestRequest,
        SurtranspositionRequest,
    )
except ModuleNotFoundError:
    from config import (
        GROQ_ENDPOINT,
        LOCAL_LLM_SEMAPHORE,
        cle_groq_serveur,
        est_llm_local,
        get_gpu_endpoint,
        get_llm_api_key,
        modele_groq_serveur,
        nettoyer_cle_api,
    )
    from legal_helpers import extract_dispositif_raw, extract_expose_sommaire
    from llm_semantic_engine import sanitize_log_message
    from schemas import (
        DebunkerCheckRequest,
        DebunkerIngestPayload,
        DebunkerIngestRequest,
        HATVPCheckRequest,
        HATVPIngestPayload,
        HATVPIngestRequest,
        RAGIngestRequest,
        RAGQueryRequest,
        RulesEvaluatePayload,
        RulesEvaluateRequest,
        RulesIngestPayload,
        RulesIngestRequest,
        SurtranspositionRequest,
    )

router = APIRouter(tags=["compliance"])

_SURTRANSPOSITION_CHECKER: Optional[Any] = None


def get_surtransposition_checker():
    global _SURTRANSPOSITION_CHECKER
    if _SURTRANSPOSITION_CHECKER is None:
        try:
            from api.services.analysis.surtransposition_checker import SurtranspositionChecker
            from api.services.rag_store import get_default_rag_store
        except ModuleNotFoundError:
            from services.analysis.surtransposition_checker import SurtranspositionChecker
            from services.rag_store import get_default_rag_store
        store = get_default_rag_store()
        _SURTRANSPOSITION_CHECKER = SurtranspositionChecker(rag_store=store)
    return _SURTRANSPOSITION_CHECKER


@router.post("/api/v2/surtransposition")
async def v2_surtransposition(payload: SurtranspositionRequest):
    """
    Analyse de conformité européenne et détection de surtransposition.
    Effectue une comparaison RAG en local contre le Vector Store SQLite persistant
    (`bourbon_rag.db`) avec détection heuristique et évaluation LLM.
    """
    api_key: Optional[str] = None
    try:
        checker = get_surtransposition_checker()
        llm_endpoint = None
        model_name = payload.model
        if payload.provider == "groq_auto" and cle_groq_serveur():
            llm_endpoint = GROQ_ENDPOINT
            api_key = cle_groq_serveur()
            model_name = modele_groq_serveur()
        elif payload.llm_endpoint and payload.llm_endpoint.strip():
            llm_endpoint = payload.llm_endpoint.strip()
            api_key = nettoyer_cle_api(payload.api_key) or get_llm_api_key() or None
        elif get_gpu_endpoint():
            llm_endpoint = get_gpu_endpoint()
            api_key = nettoyer_cle_api(payload.api_key) or get_llm_api_key() or None

        est_local = est_llm_local(payload.provider, llm_endpoint)

        async def _executer_surtransposition(full_text: str, target_article: Optional[str], celex: Optional[str]):
            if est_local:
                async with LOCAL_LLM_SEMAPHORE:
                    return await asyncio.to_thread(
                        checker.analyze_amendment,
                        amendment_text=full_text,
                        target_article=target_article,
                        celex_id=celex,
                        timeout=120,
                        llm_endpoint=llm_endpoint,
                        model_name=model_name,
                        api_key=api_key,
                    )
            return await asyncio.to_thread(
                checker.analyze_amendment,
                amendment_text=full_text,
                target_article=target_article,
                celex_id=celex,
                timeout=120,
                llm_endpoint=llm_endpoint,
                model_name=model_name,
                api_key=api_key,
            )

        if payload.amendements:
            results = []
            for am in payload.amendements:
                disp = extract_dispositif_raw(am) or am.get("dispositif") or ""
                expose = extract_expose_sommaire(am) or am.get("expose_sommaire") or am.get("exposeSommaire") or ""
                full_text = f"{disp}\n{expose}".strip()
                art = am.get("article_vise") or am.get("article") or ""
                celex = am.get("celex_id")

                res = await _executer_surtransposition(full_text, art, celex)
                res_dict = res.model_dump()
                res_dict["amendement_uid"] = am.get("uid") or am.get("id") or am.get("amendement_uid")
                results.append(res_dict)
            return results

        if payload.amendement:
            am = payload.amendement
            disp = extract_dispositif_raw(am) or am.get("dispositif") or ""
            expose = extract_expose_sommaire(am) or am.get("expose_sommaire") or am.get("exposeSommaire") or ""
            full_text = f"{disp}\n{expose}".strip()
            art = am.get("article_vise") or am.get("article") or ""
            celex = am.get("celex_id")

            res = await _executer_surtransposition(full_text, art, celex)
            res_dict = res.model_dump()
            res_dict["amendement_uid"] = am.get("uid") or am.get("id") or am.get("amendement_uid")
            return res_dict

        full_text = f"{payload.dispositif or ''}\n{payload.expose_sommaire or ''}".strip()
        res = await _executer_surtransposition(full_text, payload.article_vise, payload.celex_id)
        res_dict = res.model_dump()
        if payload.amendement_uid:
            res_dict["amendement_uid"] = payload.amendement_uid
        return res_dict

    except HTTPException:
        raise
    except Exception as exc:
        clean_msg = sanitize_log_message(str(exc), api_key)
        logging.error(f"❌ Erreur surtransposition : {clean_msg}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Erreur d'analyse de surtransposition : {clean_msg}")


@router.get("/api/v2/rag/status")
async def v2_rag_status():
    """Retourne l'état du store vectoriel SQLite persistant (nombre de chunks et documents)."""
    try:
        try:
            from api.services.rag_store import get_default_rag_store
        except ModuleNotFoundError:
            from services.rag_store import get_default_rag_store
        store = get_default_rag_store()
        return {"status": "ok", **store.list_sources_summary()}
    except Exception as exc:
        logging.error(f"❌ Erreur /api/v2/rag/status : {exc}")
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/api/v2/rag/ingest")
async def v2_rag_ingest(payload: RAGIngestRequest):
    """Ingère des documents, directives ou règles d'irrecevabilité dans `data/bourbon_rag.db`."""
    try:
        try:
            from api.services.rag_store import get_default_rag_store
        except ModuleNotFoundError:
            from services.rag_store import get_default_rag_store
        store = get_default_rag_store()
        inserted = await asyncio.to_thread(
            store.ingest_documents,
            payload.documents,
            payload.try_remote_embedding,
        )
        return {
            "status": "ok",
            "inserted_chunks": inserted,
            **store.list_sources_summary(),
        }
    except Exception as exc:
        logging.error(f"❌ Erreur /api/v2/rag/ingest : {exc}")
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/api/v2/rag/query")
async def v2_rag_query(payload: RAGQueryRequest):
    """Interroge le store RAG persistant avec grounding strict (seuil 0.45 par défaut)."""
    try:
        try:
            from api.services.rag_store import query_rag
        except ModuleNotFoundError:
            from services.rag_store import query_rag
        return await asyncio.to_thread(
            query_rag,
            question=payload.question,
            top_k=payload.top_k,
            min_score=payload.min_score,
            source_type=payload.source_type,
            doc_id=payload.doc_id,
            try_remote_embedding=payload.try_remote_embedding,
        )
    except Exception as exc:
        logging.error(f"❌ Erreur /api/v2/rag/query : {exc}")
        raise HTTPException(status_code=500, detail=str(exc))


class CitationVerificationItem(BaseModel):
    citation_text: str = Field(..., max_length=50_000)
    doc_id: Optional[str] = Field(None, max_length=200)
    article_ref: Optional[str] = Field(None, max_length=200)


class RAGVerifyCitationsRequest(BaseModel):
    citations: Optional[list[Union[str, CitationVerificationItem]]] = Field(None, max_length=200)
    citation_text: Optional[str] = Field(None, max_length=50_000)
    doc_id: Optional[str] = Field(None, max_length=200)
    article_ref: Optional[str] = Field(None, max_length=200)
    chunks: Optional[list[dict[str, Any]]] = Field(None, max_length=1000)


@router.post("/api/v2/rag/verify-citations")
async def v2_rag_verify_citations(payload: RAGVerifyCitationsRequest):
    """Vérifie de manière déterministe (< 5 ms) les citations contre les chunks sources."""
    try:
        try:
            from api.services.citation_verifier import verify_citation, verify_citations
            from api.services.rag_store import get_default_rag_store
        except ModuleNotFoundError:
            from services.citation_verifier import verify_citation, verify_citations
            from services.rag_store import get_default_rag_store

        if payload.chunks is not None:
            target_chunks = payload.chunks
        else:
            store = get_default_rag_store()
            target_chunks = await asyncio.to_thread(store.list_all_chunks, payload.doc_id)

        if payload.citations is not None:
            items = [
                item.model_dump() if isinstance(item, CitationVerificationItem) else item
                for item in payload.citations
            ]
            return verify_citations(items, target_chunks)

        if payload.citation_text is not None:
            return verify_citation(
                payload.citation_text,
                target_chunks,
                doc_id=payload.doc_id,
                article_ref=payload.article_ref,
            )

        return verify_citations([], target_chunks)
    except Exception as exc:
        logging.error(f"❌ Erreur /api/v2/rag/verify-citations : {exc}")
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/api/v2/rules/ingest")
async def v2_rules_ingest(payload: RulesIngestPayload):
    """Importe en masse un catalogue de règles d'irrecevabilité (JSON, CSV ou Markdown)."""
    try:
        from api.services.rules_engine import get_default_rules_engine
    except ModuleNotFoundError:
        from services.rules_engine import get_default_rules_engine

    engine = get_default_rules_engine()
    if isinstance(payload, RulesIngestRequest):
        rules_payload = payload.rules if payload.rules is not None else payload.model_dump(exclude_none=True)
    else:
        rules_payload = payload
    inserted = await asyncio.to_thread(engine.ingest_rules, rules_payload)
    return {
        "status": "ok",
        "inserted_rules": inserted,
        "total_rules": engine.count_rules(),
    }


@router.post("/api/v2/rules/evaluate")
async def v2_rules_evaluate(payload: RulesEvaluatePayload):
    """Évalue un amendement ou une liasse contre le catalogue des 384 règles (Art. 40, Art. 45, Art. 98)."""
    try:
        from api.services.rag_store import get_default_rag_store
        from api.services.rules_engine import get_default_rules_engine
    except ModuleNotFoundError:
        from services.rag_store import get_default_rag_store
        from services.rules_engine import get_default_rules_engine

    engine = get_default_rules_engine()
    rag_store = get_default_rag_store()

    if isinstance(payload, list):
        evals = [
            await asyncio.to_thread(engine.evaluate_amendment, am, None, rag_store)
            for am in payload
        ]
        return {"status": "ok", "total": len(evals), "evaluations": evals}

    texte_loi_global = payload.texte_loi_global
    if payload.amendements is not None:
        evals = [
            await asyncio.to_thread(engine.evaluate_amendment, am, texte_loi_global, rag_store)
            for am in payload.amendements
        ]
        return {"status": "ok", "total": len(evals), "evaluations": evals}

    target_am = (
        payload.amendement
        if payload.amendement is not None
        else payload.model_dump(exclude={"amendements", "amendement", "texte_loi_global"}, exclude_none=True)
    )
    res = await asyncio.to_thread(engine.evaluate_amendment, target_am, texte_loi_global, rag_store)
    return {"status": "ok", **res}


@router.post("/api/v2/hatvp/ingest")
async def v2_hatvp_ingest(payload: HATVPIngestPayload):
    """Ingère des déclarations Open Data HATVP dans la base SQLite locale."""
    try:
        from api.services.hatvp_graph import get_default_hatvp_store
    except ModuleNotFoundError:
        from services.hatvp_graph import get_default_hatvp_store

    store = get_default_hatvp_store()
    if isinstance(payload, HATVPIngestRequest):
        declarations = payload.declarations if payload.declarations is not None else payload.model_dump(exclude_none=True)
    else:
        declarations = payload
    inserted = await asyncio.to_thread(store.ingest_declarations, declarations)
    return {
        "status": "ok",
        "inserted_declarations": inserted,
        "total_declarations": store.count_declarations(),
    }


@router.post("/api/v2/hatvp/check-influence")
async def v2_hatvp_check_influence(payload: HATVPCheckRequest):
    """Croise un amendement avec le graphe local des déclarations HATVP."""
    try:
        from api.services.hatvp_graph import get_default_hatvp_store
    except ModuleNotFoundError:
        from services.hatvp_graph import get_default_hatvp_store

    store = get_default_hatvp_store()
    target_am = (
        payload.amendement
        if payload.amendement is not None
        else payload.model_dump(exclude={"amendement"}, exclude_none=True)
    )
    res = await asyncio.to_thread(store.check_influence, target_am)
    return {"status": "ok", **res}


@router.post("/api/v2/debunker/ingest")
async def v2_debunker_ingest(payload: DebunkerIngestPayload):
    """Ingère un historique de scrutins et interventions parlementaires en base SQLite locale."""
    try:
        from api.services.chrono_debunker import get_default_debunker_store
    except ModuleNotFoundError:
        from services.chrono_debunker import get_default_debunker_store

    store = get_default_debunker_store()
    if isinstance(payload, DebunkerIngestRequest):
        entries = payload.entries if payload.entries is not None else payload.model_dump(exclude_none=True)
    else:
        entries = payload
    inserted = await asyncio.to_thread(store.ingest_history, entries)
    return {
        "status": "ok",
        "inserted_entries": inserted,
        "total_entries": store.count_entries(),
    }


@router.post("/api/v2/debunker/check-history")
async def v2_debunker_check_history(payload: DebunkerCheckRequest):
    """Vérifie la cohérence chronologique des positions de l'auteur ou de son groupe sur le sujet."""
    try:
        from api.services.chrono_debunker import get_default_debunker_store
    except ModuleNotFoundError:
        from services.chrono_debunker import get_default_debunker_store

    store = get_default_debunker_store()
    target_am = (
        payload.amendement
        if payload.amendement is not None
        else payload.model_dump(exclude={"amendement"}, exclude_none=True)
    )
    return await asyncio.to_thread(store.check_chronology, target_am)
