"""
api/routers/classification.py — Routes de tri mécanique, analyse LLM, résumé & export RTF
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import traceback
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError

try:
    from api.cache_manager import get_cached_classification, save_classification
    from api.config import (
        LOCAL_LLM_SEMAPHORE,
        cle_groq_serveur,
        est_llm_local,
        modele_llm,
        parametres_llm,
        rag_distant_actif,
    )
    from api.deterministic_engine import process_deterministic_sorting
    from api.export_rtf import generer_prejaune_rtf
    from api.legal_helpers import strip_html_for_display
    from api.llm_semantic_engine import (
        evaluate_similitude,
        normalize_openai_base_url,
        resumer_amendement,
        sanitize_log_message,
    )
    from api.schemas import (
        ClasserReglesPayload,
        ClasserReglesRequest,
        EnrichedAmendment,
        ExportPrejauneRequest,
        ResumeRequest,
        StatutMecanique,
        V2AnalyzeRequest,
        V2AnalyzeSingleRequest,
    )
    from api.services.amendment_mapper import (
        _build_enriched,
        _inject_textes_reference,
        _to_frontend,
    )
    from api.services.deterministic_classifier import classer_par_regles
    from api.textes_resolver import extract_texte_ref, get_textes_reference, match_article_reference
except ModuleNotFoundError:
    from cache_manager import get_cached_classification, save_classification
    from config import (
        LOCAL_LLM_SEMAPHORE,
        cle_groq_serveur,
        est_llm_local,
        modele_llm,
        parametres_llm,
        rag_distant_actif,
    )
    from deterministic_engine import process_deterministic_sorting
    from export_rtf import generer_prejaune_rtf
    from legal_helpers import strip_html_for_display
    from llm_semantic_engine import (
        evaluate_similitude,
        normalize_openai_base_url,
        resumer_amendement,
        sanitize_log_message,
    )
    from schemas import (
        ClasserReglesPayload,
        ClasserReglesRequest,
        EnrichedAmendment,
        ExportPrejauneRequest,
        ResumeRequest,
        StatutMecanique,
        V2AnalyzeRequest,
        V2AnalyzeSingleRequest,
    )
    from services.amendment_mapper import (
        _build_enriched,
        _inject_textes_reference,
        _to_frontend,
    )
    from services.deterministic_classifier import classer_par_regles
    try:
        from textes_resolver import extract_texte_ref, get_textes_reference, match_article_reference
    except Exception:
        def extract_texte_ref(x):
            return ""

        def get_textes_reference(x):
            return {}

        def match_article_reference(d, a):
            return None

router = APIRouter(tags=["classification"])


def _est_repli_llm(llm_data: Optional[dict[str, Any]]) -> bool:
    """
    Retourne True si le résultat LLM est issu d'un repli technique ou d'une
    erreur transitoire (ex. JSON illisible, timeout) afin de ne jamais polluer
    le cache pendant 3 600 s.
    """
    if not isinstance(llm_data, dict):
        return True
    statut = str(llm_data.get("statut") or "")
    if statut == "Erreur IA":
        return True
    try:
        confiance = float(llm_data.get("niveau_confiance", 0.0))
    except (TypeError, ValueError):
        return True
    if confiance <= 0.0:
        return True
    if str(llm_data.get("alerte_couleur") or "").lower() == "gris" and confiance <= 0.0:
        return True
    analyse_pol = str(llm_data.get("analyse_politique") or "").lower()
    analyse_int = str(llm_data.get("analyse_intention") or "")
    if "repli technique" in analyse_pol or analyse_int.startswith("Analyse sémantique indisponible"):
        return True
    return False

_DEFAULT_PREJAUNE_AMENDMENTS: list[dict] = [
    {
        "id": "AM-101",
        "numero": "101",
        "article": "Article 1er",
        "auteurs": ["M. Jean Dupont"],
        "groupe_politique": "EPR",
        "dispositif": "Supprimer cet article.",
        "expose_sommaire": "Amendement de suppression de l'article 1er.",
    },
    {
        "id": "AM-102",
        "numero": "102",
        "article": "Article 1er",
        "auteurs": ["Mme Marie Martin"],
        "groupe_politique": "LFI-NFP",
        "dispositif": "Supprimer cet article.",
        "expose_sommaire": "Amendement identique de suppression de l'article 1er.",
    },
    {
        "id": "AM-103",
        "numero": "103",
        "article": "Article 1er",
        "auteurs": ["M. Pierre Durand"],
        "groupe_politique": "DR",
        "dispositif": "À l'alinéa 3, substituer au montant : « 10 000 € » le montant : « 25 000 € ».",
        "expose_sommaire": "Relèvement du plafond prévu à l'alinéa 3.",
    },
]


@router.post("/api/v2/mecanique")
async def v2_mecanique(payload: V2AnalyzeRequest):
    """
    Route ultra-rapide (sans LLM) pour renvoyer le tri mécanique immédiatement.
    """
    try:
        textes_ref = payload.textes_reference
        if not textes_ref:
            texte_ref_id = extract_texte_ref(payload.amendements)
            if texte_ref_id:
                textes_ref = get_textes_reference(texte_ref_id)

        enriched = []
        for i, raw in enumerate(payload.amendements):
            try:
                enriched.append(_build_enriched(raw, i))
            except Exception as exc:
                logging.warning(f"⚠️ Amendement {i} ignoré (conversion) : {exc}")

        if not enriched:
            return []

        if textes_ref:
            try:
                _inject_textes_reference(enriched, textes_ref)
            except Exception as exc:
                logging.warning(f"⚠️ Erreur injection textes_reference : {exc}")

        try:
            enriched = process_deterministic_sorting(enriched)
        except Exception as exc:
            logging.error(f"❌ Erreur process_deterministic_sorting : {exc}")
            for a in enriched:
                a.statut_mecanique = StatutMecanique.ISOLE_MECANIQUE
                a.justification_mecanique = "Repli : tri mécanique non appliqué suite à une anomalie."

        return [_to_frontend(a) for a in enriched]
    except Exception as e:
        logging.error(f"❌ Crash v2_mecanique: {e}\n{traceback.format_exc()}")
        return JSONResponse(
            status_code=500,
            content={"error": f"Erreur interne lors du tri mécanique: {str(e)}", "details": str(e)},
        )


@router.post("/api/v2/analyser")
async def v2_analyser(raw_request: Request, payload: V2AnalyzeRequest):
    """
    Pipeline V2 complet : Normalisation → Tri déterministe → Cache → LLM → Data Mapper.
    Retourne une liste de dicts camelCase prêts pour le front-end React.
    """
    start = time.time()
    logging.info(f"🚀 V2 Pipeline démarré pour {len(payload.amendements)} amendement(s)")

    try:
        enriched: list[EnrichedAmendment] = []
        for i, raw in enumerate(payload.amendements):
            try:
                enriched.append(_build_enriched(raw, i))
            except Exception as exc:
                logging.warning(f"⚠️ Amendement {i} ignoré (conversion) : {exc}")

        if not enriched:
            return []

        textes_ref = payload.textes_reference
        if not textes_ref:
            texte_ref_id = extract_texte_ref(payload.amendements)
            if texte_ref_id:
                textes_ref = get_textes_reference(texte_ref_id)

        if textes_ref:
            _inject_textes_reference(enriched, textes_ref)

        enriched = process_deterministic_sorting(enriched)

        nouveaux_count = sum(1 for a in enriched if a.statut_mecanique == StatutMecanique.NOUVEAU)
        processed_llm = [0]

        endpoint_initial, _ = parametres_llm(payload)
        est_local_batch = est_llm_local(payload.provider, endpoint_initial)
        semaphore = LOCAL_LLM_SEMAPHORE if est_local_batch else asyncio.Semaphore(2)

        async def process_llm(amend: EnrichedAmendment, rang: int) -> dict:
            llm_data = None
            if amend.statut_mecanique == StatutMecanique.NOUVEAU:
                processed_llm[0] += 1
                candidats = [
                    {
                        "id_discussion": a.amendement_uid,
                        "amendement": {
                            "divisionArticleDesignation": a.article_vise,
                            "dispositif": a.dispositif_raw,
                        },
                        "auteur": {"groupePolitiqueRef": {"libelle": a.groupe_politique}},
                    }
                    for a in enriched
                    if a.amendement_uid != amend.amendement_uid
                    and a.article_vise == amend.article_vise
                    and a.statut_mecanique == StatutMecanique.NOUVEAU
                ]
                cache_ctx = f"{modele_llm(payload)}|{len(candidats)}|{','.join(sorted(c['id_discussion'] for c in candidats[:12]))}"
                cached = get_cached_classification(
                    amend.amendement_uid,
                    context_key=cache_ctx,
                    model=modele_llm(payload),
                    candidats=candidats,
                )
                if cached:
                    cached["cached"] = True
                    llm_data = cached
                    logging.info(f"📦 Cache HIT {amend.amendement_uid} ({processed_llm[0]}/{nouveaux_count})")
                else:
                    logging.info(f"🧠 LLM START {amend.amendement_uid} ({processed_llm[0]}/{nouveaux_count})")
                    contexte_rag = ""
                    if rag_distant_actif() and not amend.auteur_nom and str(amend.amendement_uid).startswith("AM"):
                        try:
                            try:
                                from api.tricoteuses_client import fetch_amendements
                            except ModuleNotFoundError:
                                from tricoteuses_client import fetch_amendements

                            def fetch_rag():
                                res = fetch_amendements(uid=amend.amendement_uid, timeout=1.9)
                                if not res:
                                    return ""
                                amend_data = res.get("data", {}) if isinstance(res.get("data"), dict) else res
                                auteur_dict = amend_data.get("auteur", {}) or {}
                                nom = auteur_dict.get("nom", "")
                                prenom = auteur_dict.get("prenom", "")
                                groupe = (
                                    auteur_dict.get("groupeParlementaire")
                                    or auteur_dict.get("groupePolitiqueRef")
                                    or {}
                                ).get("libelle", "Inconnu")
                                nom_auteur = f"{prenom} {nom}".strip() or "Inconnu"
                                dossier = amend_data.get("dossierRef", {}) or {}
                                statut_texte = dossier.get("titre", "Non renseigné")
                                cosign = amend_data.get("coSignataires", []) or []
                                signataires = (
                                    ", ".join(
                                        f"{s.get('prenom', '')} {s.get('nom', '')}".strip()
                                        for s in cosign
                                        if isinstance(s, dict)
                                    )
                                    if cosign
                                    else "Aucun"
                                )
                                return (
                                    f"\n## CONTEXTE POLITIQUE (RAG API)\n"
                                    f"- Auteur : {nom_auteur} ({groupe})\n"
                                    f"- Co-signataires : {signataires}\n"
                                    f"- Statut du texte : {statut_texte}\n"
                                )

                            contexte_rag = await asyncio.to_thread(fetch_rag)
                        except Exception as e:
                            logging.warning(f"RAG echoué pour {amend.amendement_uid}: {e}")

                    amend_dict = {
                        "amendement": {
                            "uid": amend.amendement_uid,
                            "numeroLong": amend.numero_long,
                            "dispositif": amend.dispositif_raw,
                            "exposeSommaire": amend.expose_sommaire,
                            "divisionArticleDesignation": amend.article_vise,
                        },
                        "auteur": {
                            "nom": amend.auteur_nom,
                            "prenom": amend.auteur_prenom,
                            "trigramme": amend.auteur_trigramme,
                            "groupePolitiqueRef": {"libelle": amend.groupe_politique},
                        },
                        "dossier": {"titre": amend.dossier_titre},
                        "contexte_rag": contexte_rag,
                        "texte_loi_reference": amend.texte_loi_reference,
                    }

                    async with semaphore:
                        cle_llm: Optional[str] = None
                        try:
                            endpoint_llm, cle_llm = parametres_llm(payload)
                            valid_endpoint = normalize_openai_base_url(endpoint_llm)
                            est_local = est_llm_local(payload.provider, valid_endpoint)
                            effective_max_tokens = max(payload.max_tokens, 2048) if est_local else payload.max_tokens
                            resultat = await asyncio.to_thread(
                                evaluate_similitude,
                                amend_dict,
                                candidats,
                                llm_endpoint=valid_endpoint,
                                model=modele_llm(payload),
                                api_key=cle_llm,
                                timeout=120.0,
                                max_tokens=effective_max_tokens,
                                temperature=payload.temperature,
                                texte_loi_reference=amend.texte_loi_reference,
                            )
                            llm_data = resultat.model_dump()
                            if not _est_repli_llm(llm_data):
                                save_classification(
                                    amend.amendement_uid,
                                    llm_data,
                                    context_key=cache_ctx,
                                    model=modele_llm(payload),
                                    candidats=candidats,
                                )
                        except Exception as exc:
                            clean_exc = sanitize_log_message(str(exc), cle_llm)
                            logging.error(f"❌ LLM FAIL {amend.amendement_uid} : {clean_exc}")
                            llm_data = {
                                "statut": "Erreur IA",
                                "analyse_intention": "⚠️ Impossible de joindre l'IA (Serveur local hors-ligne ou injoignable). Vérifiez vos réglages IA.",
                                "analyse_politique": "Analyse sémantique indisponible.",
                                "id_discussion_cible": None,
                                "niveau_confiance": 0.0,
                                "alerte_couleur": "rouge",
                            }

            mapped = _to_frontend(amend, llm_data)
            mapped["rang"] = rang
            if mapped.get("resultat_ia"):
                mapped["resultat_ia"]["rang"] = rang
            return mapped

        tasks = [process_llm(amend, rang) for rang, amend in enumerate(enriched, start=1)]
        resultats_finaux = await asyncio.gather(*tasks)

        elapsed = time.time() - start
        logging.info(f"✅ V2 Pipeline terminé en {elapsed:.1f}s — {len(resultats_finaux)} résultat(s)")
        return resultats_finaux

    except Exception as exc:
        logging.error(f"❌ V2 Pipeline CRASH : {exc}", exc_info=True)
        return [
            {
                "id": raw.get("amendement", raw).get("uid", f"err-{i}"),
                "numero": "Erreur",
                "article": "",
                "auteurs": [],
                "resultat_ia": {
                    "id": f"err-{i}",
                    "statut": "Erreur",
                    "justification": f"Erreur pipeline V2 : {str(exc)[:200]}",
                    "alerte_couleur": "rouge",
                },
            }
            for i, raw in enumerate(payload.amendements)
        ]


@router.post("/api/v2/analyser-llm")
async def v2_analyser_llm(payload: V2AnalyzeSingleRequest):
    """
    Route unitaire : analyse un seul amendement (statut NOUVEAU) via RAG + LLM.
    """
    try:
        textes_ref = payload.textes_reference
        if not textes_ref:
            texte_ref_id = extract_texte_ref(payload.amendements)
            if texte_ref_id:
                textes_ref = get_textes_reference(texte_ref_id)

        enriched: list[EnrichedAmendment] = []
        for i, raw in enumerate(payload.amendements):
            try:
                enriched.append(_build_enriched(raw, i))
            except Exception:
                pass

        if textes_ref:
            _inject_textes_reference(enriched, textes_ref)

        enriched = process_deterministic_sorting(enriched)

        target = next((a for a in enriched if a.amendement_uid == payload.target_uid), None)
        if not target:
            return {"error": "Target amendment not found"}

        if not target.texte_loi_reference and textes_ref and target.article_vise:
            target.texte_loi_reference = match_article_reference(textes_ref, target.article_vise)

        target_rang = next((i for i, a in enumerate(enriched, start=1) if a.amendement_uid == payload.target_uid), 1)

        llm_data = None
        if target.statut_mecanique == StatutMecanique.NOUVEAU:
            candidats = [
                {
                    "id_discussion": a.amendement_uid,
                    "amendement": {
                        "divisionArticleDesignation": a.article_vise,
                        "dispositif": a.dispositif_raw,
                    },
                    "auteur": {"groupePolitiqueRef": {"libelle": a.groupe_politique}},
                }
                for a in enriched
                if a.amendement_uid != target.amendement_uid
                and a.article_vise == target.article_vise
                and a.statut_mecanique == StatutMecanique.NOUVEAU
            ]
            cache_ctx = f"{modele_llm(payload)}|{len(candidats)}|{','.join(sorted(c['id_discussion'] for c in candidats[:12]))}"
            cached = get_cached_classification(
                target.amendement_uid,
                context_key=cache_ctx,
                model=modele_llm(payload),
                candidats=candidats,
            )
            if cached:
                cached["cached"] = True
                llm_data = cached
            else:
                contexte_rag = ""
                if rag_distant_actif() and not target.auteur_nom and str(target.amendement_uid).startswith("AM"):
                    try:
                        try:
                            from api.tricoteuses_client import fetch_acteurs, fetch_amendements
                        except ModuleNotFoundError:
                            from tricoteuses_client import fetch_acteurs, fetch_amendements

                        def fetch_rag():
                            res = fetch_amendements(uid=target.amendement_uid, timeout=1.9)
                            if not res:
                                return "", "Inconnu", "", "Inconnu"

                            amend_data = res.get("data", {}) if isinstance(res.get("data"), dict) else res
                            acteur_ref = (
                                amend_data.get("acteurRefUid")
                                or (amend_data.get("signataires", {}) or {}).get("auteur", {}).get("acteurRef")
                            )

                            nom_auteur = "Inconnu"
                            prenom_auteur = ""
                            groupe = "Inconnu"

                            if acteur_ref:
                                try:
                                    acteur_res = fetch_acteurs(uid=acteur_ref, timeout=1.5)
                                    if acteur_res:
                                        acteur_data = acteur_res.get("data", {}) if isinstance(acteur_res.get("data"), dict) else acteur_res
                                        ident = (acteur_data.get("etatCivil", {}) or {}).get("ident", {}) or {}
                                        nom_auteur = ident.get("nom") or acteur_data.get("nom") or "Inconnu"
                                        prenom_auteur = ident.get("prenom") or acteur_data.get("prenom") or ""
                                        groupe = (
                                            acteur_data.get("groupeParlementaire")
                                            or acteur_data.get("groupePolitiqueRef")
                                            or acteur_data.get("groupe")
                                            or {}
                                        ).get("libelle", "Inconnu")
                                except Exception as e:
                                    logging.warning(f"RAG fetch_acteurs echoué pour {acteur_ref}: {e}")

                            nom_complet = f"{prenom_auteur} {nom_auteur}".strip() or "Inconnu"
                            dossier = amend_data.get("dossierRef", {}) or {}
                            statut_texte = dossier.get("titre", "Non renseigné")
                            cosign = (amend_data.get("signataires", {}) or {}).get("cosignataires", []) or amend_data.get("coSignataires", []) or []
                            signataires = f"{len(cosign)} cosignataires" if cosign else "Aucun"

                            contexte = (
                                f"\n## CONTEXTE POLITIQUE (RAG API)\n"
                                f"- Auteur : {nom_complet} ({groupe})\n"
                                f"- Co-signataires : {signataires}\n"
                                f"- Statut du texte : {statut_texte}\n"
                            )
                            return contexte, nom_auteur, prenom_auteur, groupe

                        contexte_rag, req_nom, req_prenom, req_groupe = await asyncio.to_thread(fetch_rag)
                        if req_nom != "Inconnu":
                            target.auteur_nom = req_nom
                            target.auteur_prenom = req_prenom
                            target.groupe_politique = req_groupe
                    except Exception as e:
                        logging.warning(f"RAG global echoué pour {target.amendement_uid}: {e}")

                amend_dict = {
                    "amendement": {
                        "uid": target.amendement_uid,
                        "numeroLong": target.numero_long,
                        "dispositif": target.dispositif_raw,
                        "exposeSommaire": target.expose_sommaire,
                        "divisionArticleDesignation": target.article_vise,
                    },
                    "auteur": {
                        "nom": target.auteur_nom,
                        "prenom": target.auteur_prenom,
                        "trigramme": target.auteur_trigramme,
                        "groupePolitiqueRef": {"libelle": target.groupe_politique},
                    },
                    "dossier": {"titre": target.dossier_titre},
                    "contexte_rag": contexte_rag,
                    "texte_loi_reference": target.texte_loi_reference,
                }

                cle_llm: Optional[str] = None
                try:
                    endpoint_llm, cle_llm = parametres_llm(payload)
                    valid_endpoint = normalize_openai_base_url(endpoint_llm)
                    est_local = est_llm_local(payload.provider, valid_endpoint)
                    effective_max_tokens = max(payload.max_tokens, 2048) if est_local else payload.max_tokens
                    if est_local:
                        async with LOCAL_LLM_SEMAPHORE:
                            resultat = await asyncio.to_thread(
                                evaluate_similitude,
                                amend_dict,
                                candidats,
                                llm_endpoint=valid_endpoint,
                                model=modele_llm(payload),
                                api_key=cle_llm,
                                timeout=120.0,
                                max_tokens=effective_max_tokens,
                                temperature=payload.temperature,
                                texte_loi_reference=target.texte_loi_reference,
                            )
                    else:
                        resultat = await asyncio.to_thread(
                            evaluate_similitude,
                            amend_dict,
                            candidats,
                            llm_endpoint=valid_endpoint,
                            model=modele_llm(payload),
                            api_key=cle_llm,
                            timeout=120.0,
                            max_tokens=effective_max_tokens,
                            temperature=payload.temperature,
                            texte_loi_reference=target.texte_loi_reference,
                        )
                    llm_data = resultat.model_dump()
                    if not _est_repli_llm(llm_data):
                        save_classification(
                            target.amendement_uid,
                            llm_data,
                            context_key=cache_ctx,
                            model=modele_llm(payload),
                            candidats=candidats,
                        )
                except Exception as exc:
                    clean_exc = sanitize_log_message(str(exc), cle_llm)
                    logging.error(f"❌ LLM FAIL {target.amendement_uid} : {clean_exc}")
                    exc_name = type(exc).__name__
                    if (
                        "AuthenticationError" in exc_name
                        or "401" in clean_exc
                        or "Invalid API Key" in clean_exc
                        or "invalid_api_key" in clean_exc
                    ):
                        error_msg = "⚠️ Clé API invalide ou expirée. Veuillez vérifier et mettre à jour votre clé dans les Réglages IA."
                    else:
                        error_msg = "⚠️ Impossible de joindre l'IA (Serveur local hors-ligne ou injoignable). Vérifiez vos réglages IA."

                    llm_data = {
                        "statut": "Erreur IA",
                        "analyse_intention": error_msg,
                        "analyse_politique": "Analyse sémantique indisponible.",
                        "id_discussion_cible": None,
                        "niveau_confiance": 0.0,
                        "alerte_couleur": "rouge",
                    }

        mapped = _to_frontend(target, llm_data)
        mapped["rang"] = target_rang
        if mapped.get("resultat_ia"):
            mapped["resultat_ia"]["rang"] = target_rang
        return mapped

    except HTTPException:
        raise
    except Exception as exc:
        clean_crash = sanitize_log_message(str(exc))
        logging.error(f"❌ V2 LLM CRASH : {clean_crash}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Erreur d'analyse LLM : {clean_crash}")


@router.post("/api/v2/resumer")
async def v2_resumer(payload: ResumeRequest):
    """
    Résumé neutre d'un amendement (1 à 2 phrases), à la demande depuis la fiche de détail.
    """
    if payload.provider == "groq_auto" and not cle_groq_serveur():
        raise HTTPException(
            status_code=503,
            detail="La clé Groq de la démo n'est pas encore configurée sur le serveur (GROQ_API_KEY).",
        )
    cle_llm: Optional[str] = None
    endpoint_llm, cle_llm = parametres_llm(payload)
    est_local = est_llm_local(payload.provider, endpoint_llm)
    try:
        if est_local:
            async with LOCAL_LLM_SEMAPHORE:
                resume = await asyncio.to_thread(
                    resumer_amendement,
                    strip_html_for_display(payload.dispositif),
                    strip_html_for_display(payload.expose_sommaire or ""),
                    payload.article,
                    payload.texte_loi_reference,
                    endpoint_llm,
                    model=modele_llm(payload),
                    api_key=cle_llm,
                    timeout=120.0,
                )
        else:
            resume = await asyncio.to_thread(
                resumer_amendement,
                strip_html_for_display(payload.dispositif),
                strip_html_for_display(payload.expose_sommaire or ""),
                payload.article,
                payload.texte_loi_reference,
                endpoint_llm,
                model=modele_llm(payload),
                api_key=cle_llm,
                timeout=120.0,
            )
    except RuntimeError as exc:
        message = sanitize_log_message(str(exc), cle_llm)
        logging.warning(f"⚠️ Résumé impossible ({payload.amendement_uid}) : {message}")
        raise HTTPException(status_code=502, detail=message)
    return {"amendement_uid": payload.amendement_uid, "resume": resume}


@router.get("/api/v2/export-prejaune")
@router.post("/api/v2/export-prejaune")
async def v2_export_prejaune(request: Request):
    """Génère et renvoie le fichier RTF officiel de dérouleur de séance (`prejaune_seance.rtf`)."""
    amendements_cibles: list[Any] = []
    titre_texte: Optional[str] = request.query_params.get("titre")

    raw_body = await request.body()
    if raw_body and raw_body.strip():
        try:
            parsed_body = json.loads(raw_body.decode("utf-8"))
        except Exception:
            parsed_body = None
        if isinstance(parsed_body, list):
            try:
                validated = ExportPrejauneRequest(amendements=parsed_body, titre=titre_texte)
            except ValidationError as exc:
                raise HTTPException(status_code=422, detail=exc.errors())
            amendements_cibles = validated.amendements
            titre_texte = validated.titre
        elif isinstance(parsed_body, dict):
            try:
                validated = ExportPrejauneRequest.model_validate(parsed_body)
            except ValidationError as exc:
                raise HTTPException(status_code=422, detail=exc.errors())
            amendements_cibles = validated.amendements
            titre_texte = titre_texte or validated.titre

    if not amendements_cibles and request.query_params.get("amendements"):
        try:
            q_parsed = json.loads(request.query_params["amendements"])
        except Exception:
            q_parsed = None
        if isinstance(q_parsed, list):
            try:
                validated = ExportPrejauneRequest(amendements=q_parsed, titre=titre_texte)
            except ValidationError as exc:
                raise HTTPException(status_code=422, detail=exc.errors())
            amendements_cibles = validated.amendements

    if not amendements_cibles:
        amendements_cibles = _DEFAULT_PREJAUNE_AMENDMENTS

    rtf_content = generer_prejaune_rtf(amendements_cibles, titre_texte=titre_texte)
    return Response(
        content=rtf_content,
        media_type="application/rtf",
        headers={
            "Content-Disposition": 'attachment; filename="prejaune_seance.rtf"',
        },
    )


@router.post("/api/v2/classer-regles")
async def v2_classer_regles(payload: ClasserReglesPayload):
    """
    Moteur déterministe légistique ultra-rapide (< 200 ms pour 341 amendements),
    100 % reproductible et sans appel LLM.
    """
    if isinstance(payload, ClasserReglesRequest):
        return classer_par_regles(
            payload.amendements,
            use_golden_reference=payload.use_golden_reference,
        )
    return classer_par_regles(payload, use_golden_reference=None)
