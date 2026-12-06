"""
api/services/citation_verifier.py — Vérificateur déterministe de citations (< 5 ms)
===================================================================================
Garantit l'absence d'hallucinations et de fausses attributions dans les réponses RAG :
  - Normalisation rapide : accents (`strip_accents_unicode`), casse, guillemets
    typographiques (`«»“”‘’`), tirets, espaces insécables/multiples, ponctuation de bord.
  - Vérification textuelle exacte dans les chunks sources + concordance `doc_id` / `article_ref`.
  - Statuts retournés :
      * `VERIFIED` : passage présent dans un chunk concordant (`doc_id` & `article_ref`).
      * `HALLUCINATED_CITATION` : passage introuvable dans les chunks fournis.
      * `WRONG_ATTRIBUTION` : passage présent mais attribué à un mauvais `doc_id` ou `article_ref`.
      * `HORS_SOURCE_INSUFFISANTE` : aucun chunk source ou citation vide/insuffisante.
"""

from __future__ import annotations

import re
import time
from typing import Any, Optional

try:
    from api.legal_helpers import strip_accents_unicode
except ModuleNotFoundError:
    from legal_helpers import strip_accents_unicode  # type: ignore

STATUS_VERIFIED = "VERIFIED"
STATUS_HALLUCINATED = "HALLUCINATED_CITATION"
STATUS_WRONG_ATTRIBUTION = "WRONG_ATTRIBUTION"
STATUS_INSUFFICIENT_SOURCE = "HORS_SOURCE_INSUFFISANTE"

_QUOTES_OPEN_FR_RE = re.compile(r"«\s*")
_QUOTES_CLOSE_FR_RE = re.compile(r"\s*»")
_QUOTES_DOUBLE_RE = re.compile(r"[“”„‟]")
_QUOTES_SINGLE_RE = re.compile(r"[‘’‚‛`´]")
_DASHES_RE = re.compile(r"[–—‑−‐]")
_SPACES_RE = re.compile(r"[\s\xa0\u202f\u2009]+")
_ART_ABBR_RE = re.compile(r"\bart\.?\s+", re.IGNORECASE)
_BRACKET_HEADER_RE = re.compile(r"(?m)^\[([^\]]+)\]\s*")

_EDGE_STRIP_CHARS = " \t\n\r.,;:!?()[]{}-–—"


def normalize_for_citation_match(text: str) -> str:
    """
    Normalise un texte juridique pour la correspondance exacte de citation (< 1 ms) :
      - suppression des diacritiques/accents
      - mise en minuscules
      - unification des guillemets typographiques (sans espaces internes aux « »), tirets et espaces insécables
      - nettoyage de la ponctuation de bord
    """
    if not text:
        return ""
    s = strip_accents_unicode(str(text), form="NFD").lower()
    s = _SPACES_RE.sub(" ", s)
    s = _QUOTES_OPEN_FR_RE.sub('"', s)
    s = _QUOTES_CLOSE_FR_RE.sub('"', s)
    s = _QUOTES_DOUBLE_RE.sub('"', s)
    s = _QUOTES_SINGLE_RE.sub("'", s)
    s = _DASHES_RE.sub("-", s)
    s = s.strip(_EDGE_STRIP_CHARS)
    if len(s) >= 2 and s.startswith('"') and s.endswith('"') and s.count('"') == 2:
        s = s[1:-1].strip(_EDGE_STRIP_CHARS)
    elif len(s) >= 2 and s.startswith("'") and s.endswith("'") and s.count("'") == 2:
        s = s[1:-1].strip(_EDGE_STRIP_CHARS)
    return s


def _normalize_ref(ref: Optional[str]) -> str:
    if not ref:
        return ""
    norm = normalize_for_citation_match(ref)
    norm = _ART_ABBR_RE.sub("article ", norm)
    return _SPACES_RE.sub(" ", norm).strip()


def _normalize_doc_id(doc_id: Optional[str]) -> str:
    if not doc_id:
        return ""
    return _SPACES_RE.sub(" ", strip_accents_unicode(str(doc_id), form="NFD").lower()).strip()


def verify_citation(
    citation_text: str,
    chunks: list[dict[str, Any]],
    doc_id: Optional[str] = None,
    article_ref: Optional[str] = None,
    *,
    _pre_normalized_chunks: Optional[list[tuple[dict[str, Any], str]]] = None,
) -> dict[str, Any]:
    """
    Vérifie qu'une citation figure exactement (après normalisation) dans `chunks`
    et concorde avec `doc_id` et `article_ref` s'ils sont spécifiés.
    """
    t0 = time.perf_counter()

    def _finish(
        status: str,
        *,
        verified: bool,
        norm_cit: str = "",
        matched_chunk: Optional[dict[str, Any]] = None,
        reason: str = "",
    ) -> dict[str, Any]:
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 4)
        return {
            "status": status,
            "verified": verified,
            "citation_text": citation_text,
            "normalized_citation": norm_cit,
            "expected_doc_id": doc_id,
            "expected_article_ref": article_ref,
            "matched_doc_id": matched_chunk.get("doc_id") if matched_chunk else None,
            "matched_article_ref": matched_chunk.get("article_ref") if matched_chunk else None,
            "matched_chunk_id": matched_chunk.get("chunk_id") if matched_chunk else None,
            "reason": reason,
            "latency_ms": elapsed_ms,
        }

    if not chunks:
        return _finish(
            STATUS_INSUFFICIENT_SOURCE,
            verified=False,
            reason="Aucun chunk source disponible pour vérifier la citation.",
        )

    norm_cit = normalize_for_citation_match(citation_text)
    if not norm_cit or len(norm_cit) < 3:
        return _finish(
            STATUS_INSUFFICIENT_SOURCE,
            verified=False,
            norm_cit=norm_cit,
            reason="Citation vide ou trop courte pour une vérification déterministe.",
        )

    if _pre_normalized_chunks is not None:
        indexed_chunks = _pre_normalized_chunks
    else:
        indexed_chunks = [
            (ch, normalize_for_citation_match(str(ch.get("chunk_text") or "")))
            for ch in chunks
            if isinstance(ch, dict)
        ]

    matches = [ch for ch, norm_body in indexed_chunks if norm_body and norm_cit in norm_body]
    if not matches:
        return _finish(
            STATUS_HALLUCINATED,
            verified=False,
            norm_cit=norm_cit,
            reason="Passage cité absent des chunks sources.",
        )

    exp_doc = _normalize_doc_id(doc_id)
    exp_art = _normalize_ref(article_ref)

    for cand in matches:
        cand_doc = _normalize_doc_id(cand.get("doc_id"))
        cand_art = _normalize_ref(cand.get("article_ref"))

        doc_ok = not exp_doc or (exp_doc == cand_doc)
        art_ok = not exp_art or (exp_art == cand_art)
        if doc_ok and art_ok:
            return _finish(
                STATUS_VERIFIED,
                verified=True,
                norm_cit=norm_cit,
                matched_chunk=cand,
                reason="Citation vérifiée dans la source et la référence attendues.",
            )

    first_match = matches[0]
    return _finish(
        STATUS_WRONG_ATTRIBUTION,
        verified=False,
        norm_cit=norm_cit,
        matched_chunk=first_match,
        reason=(
            f"Attribution erronée : passage présent dans "
            f"[{first_match.get('doc_id')} · {first_match.get('article_ref') or 'sans article'}], "
            f"mais attribué à [{doc_id or '*'} · {article_ref or '*'}]."
        ),
    )


def verify_citations(
    citations: list[dict[str, Any] | str],
    chunks: list[dict[str, Any]],
) -> dict[str, Any]:
    """
    Vérifie un lot de citations (chaînes ou dicts `{citation_text, doc_id, article_ref}`)
    contre `chunks` en une seule passe normalisée.
    """
    t0 = time.perf_counter()

    if not chunks or not citations:
        return {
            "status": STATUS_INSUFFICIENT_SOURCE,
            "all_verified": False,
            "total": len(citations or []),
            "verified_count": 0,
            "rejected_count": len(citations or []),
            "results": [],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 4),
        }

    pre_norm = [
        (ch, normalize_for_citation_match(str(ch.get("chunk_text") or "")))
        for ch in chunks
        if isinstance(ch, dict)
    ]

    results: list[dict[str, Any]] = []
    for item in citations:
        if isinstance(item, str):
            c_text = item
            c_doc = None
            c_art = None
        elif isinstance(item, dict):
            c_text = str(item.get("citation_text") or item.get("text") or item.get("quote") or "")
            c_doc = item.get("doc_id")
            c_art = item.get("article_ref")
        else:
            continue

        results.append(
            verify_citation(
                c_text,
                chunks,
                doc_id=c_doc,
                article_ref=c_art,
                _pre_normalized_chunks=pre_norm,
            )
        )

    verified_count = sum(1 for r in results if r["verified"])
    rejected_count = len(results) - verified_count
    all_verified = len(results) > 0 and rejected_count == 0

    if not results:
        overall_status = STATUS_INSUFFICIENT_SOURCE
    elif all_verified:
        overall_status = STATUS_VERIFIED
    elif any(r["status"] == STATUS_WRONG_ATTRIBUTION for r in results):
        overall_status = STATUS_WRONG_ATTRIBUTION
    elif any(r["status"] == STATUS_HALLUCINATED for r in results):
        overall_status = STATUS_HALLUCINATED
    else:
        overall_status = STATUS_INSUFFICIENT_SOURCE

    return {
        "status": overall_status,
        "all_verified": all_verified,
        "total": len(results),
        "verified_count": verified_count,
        "rejected_count": rejected_count,
        "results": results,
        "latency_ms": round((time.perf_counter() - t0) * 1000.0, 4),
    }


def verify_rag_answer_citations(rag_result: dict[str, Any]) -> dict[str, Any]:
    """
    Extrait les citations formatées `[doc_id · article_ref] passage` depuis le retour
    de `query_rag()` et les vérifie de façon déterministe contre `rag_result["results"]`.
    """
    t0 = time.perf_counter()
    if not isinstance(rag_result, dict) or rag_result.get("status") == "no_source":
        return {
            "status": STATUS_INSUFFICIENT_SOURCE,
            "all_verified": False,
            "total": 0,
            "verified_count": 0,
            "rejected_count": 0,
            "results": [],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 4),
        }

    chunks = rag_result.get("results") or rag_result.get("sources") or []
    answer = str(rag_result.get("answer") or "").strip()
    if not chunks or not answer:
        return {
            "status": STATUS_INSUFFICIENT_SOURCE,
            "all_verified": False,
            "total": 0,
            "verified_count": 0,
            "rejected_count": 0,
            "results": [],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 4),
        }

    extracted: list[dict[str, Any]] = []
    matches = list(_BRACKET_HEADER_RE.finditer(answer))
    if matches:
        for idx, m in enumerate(matches):
            header = m.group(1).strip()
            body_start = m.end()
            body_end = matches[idx + 1].start() if idx + 1 < len(matches) else len(answer)
            body = answer[body_start:body_end].strip()
            if " · " in header:
                doc_part, art_part = header.split(" · ", 1)
            else:
                doc_part, art_part = header, None
            extracted.append({
                "citation_text": body,
                "doc_id": doc_part.strip(),
                "article_ref": art_part.strip() if art_part else None,
            })
    else:
        extracted.append({"citation_text": answer})

    return verify_citations(extracted, chunks)
