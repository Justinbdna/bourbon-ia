"""
api/routers/dossiers.py — Normalisation, participants et import direct AN
"""

from __future__ import annotations

import logging
import traceback
from typing import Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse

try:
    from api import import_dossier
    from api.schemas import AnalyzeRequest
    from api.services.amendment_mapper import normaliser_amendement
    from api.textes_resolver import extract_texte_ref, get_textes_reference, match_article_reference
except ModuleNotFoundError:
    import import_dossier
    from schemas import AnalyzeRequest
    from services.amendment_mapper import normaliser_amendement
    try:
        from textes_resolver import extract_texte_ref, get_textes_reference, match_article_reference
    except Exception:
        def extract_texte_ref(x):
            return ""

        def get_textes_reference(x):
            return {}

        def match_article_reference(d, a):
            return None

try:
    from api.participants_resolver import fetch_participants, resolve_dossier_ref, resumer_par_groupe
except ModuleNotFoundError:
    try:
        from participants_resolver import fetch_participants, resolve_dossier_ref, resumer_par_groupe
    except Exception:
        def fetch_participants(d, limite=100, utiliser_cache=True):
            return []

        def resumer_par_groupe(p):
            return []

        def resolve_dossier_ref(a):
            return ""

router = APIRouter(tags=["dossiers"])


@router.post("/api/normalize")
@router.post("/api/v2/normaliser")
async def normalize_endpoint(payload: AnalyzeRequest):
    try:
        texte_ref_id = extract_texte_ref(payload.amendements)
        textes_dict = get_textes_reference(texte_ref_id) if texte_ref_id else {}

        results = []
        for i, a in enumerate(payload.amendements):
            try:
                norm = normaliser_amendement(a, i)
                if textes_dict and norm.get("article"):
                    norm["texte_loi_reference"] = match_article_reference(textes_dict, norm["article"])
                results.append(norm)
            except Exception as exc:
                logging.warning(f"⚠️ Erreur normalisation amendement {i}: {exc}")
                results.append({
                    "id": f"amdt-err-{i}",
                    "numero": "Erreur",
                    "article": "",
                    "auteurs": [],
                    "point_impact": {"type": ""},
                    "dispositif": "",
                    "texte": "",
                    "auteur": "",
                })
        return results
    except Exception as e:
        logging.error(f"❌ Crash normalize_endpoint: {e}\n{traceback.format_exc()}")
        return JSONResponse(
            status_code=500,
            content={"error": f"Erreur de normalisation: {str(e)}"},
        )


@router.get("/api/participants")
def participants_endpoint(
    dossier_ref: Optional[str] = None,
    amendement_uid: Optional[str] = None,
    limite: int = 100,
):
    """
    Participants d'un TEXTE DE LOI : nom de famille, prénom, groupe politique,
    rôle tenu (rapporteur, initiateur, auteur, cosignataire) et implication.
    """
    if not dossier_ref and amendement_uid:
        dossier_ref = resolve_dossier_ref([{"uid": amendement_uid}])

    if not dossier_ref:
        return {"dossier_ref": "", "total": 0, "participants": [], "par_groupe": []}

    participants = fetch_participants(dossier_ref, limite=limite)
    return {
        "dossier_ref": dossier_ref,
        "total": len(participants),
        "participants": participants,
        "par_groupe": resumer_par_groupe(participants),
    }


def _import_indisponible(exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=503, content={"error": str(exc)})


@router.get("/api/v2/dossiers")
def dossiers_endpoint(recherche: str = ""):
    """Recherche de dossiers législatifs (XVIIe législature) par mots du titre."""
    try:
        return {"dossiers": import_dossier.rechercher_dossiers(recherche[:200])}
    except import_dossier.ImportIndisponible as exc:
        return _import_indisponible(exc)


@router.get("/api/v2/dossiers/{dossier_uid}/liasses")
def liasses_endpoint(dossier_uid: str):
    """Étapes de lecture du dossier ayant des amendements à l'Assemblée."""
    if not import_dossier.dossier_uid_valide(dossier_uid):
        raise HTTPException(status_code=400, detail="Identifiant de dossier invalide.")
    try:
        return {"liasses": import_dossier.lister_liasses(dossier_uid)}
    except import_dossier.ImportIndisponible as exc:
        return _import_indisponible(exc)


@router.get("/api/v2/dossiers/{dossier_uid}/amendements")
def amendements_dossier_endpoint(dossier_uid: str, etape: str):
    """Amendements d'une liasse, au format brut de l'Assemblée (à normaliser comme un import JSON)."""
    if not import_dossier.dossier_uid_valide(dossier_uid) or etape not in import_dossier.ETAPES_AN:
        raise HTTPException(status_code=400, detail="Dossier ou étape invalide.")
    try:
        return import_dossier.amendements_de_liasse(dossier_uid, etape)
    except import_dossier.ImportIndisponible as exc:
        return _import_indisponible(exc)
