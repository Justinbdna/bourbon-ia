import json
import logging
import os
import re
import time
import asyncio
import html
from typing import List, Dict, Any, Optional

from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import JSONResponse, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from pydantic import BaseModel, Field, ConfigDict
from dotenv import load_dotenv

load_dotenv()

# ── Imports V2 (Pipeline enrichi) ──
try:
    from api.deterministic_engine import (
        process_deterministic_sorting,
        normalize_text,
        strip_html_for_display,
        detect_gage_financier,
        calculate_priorite_appel,
        get_article_sort_key,
    )
    from api.legal_chapeau_parser import (
        parse_chapeau,
        calculer_priorite_derouleur,
        auditer_recevabilite_art40,
        detecter_dispositions_non_normatives,
    )
    from api.export_rtf import generer_prejaune_rtf
    from api.services.deterministic_classifier import classer_par_regles
    from api.schemas import (
        EnrichedAmendment,
        StatutMecanique,
        SurtranspositionRequest,
        RAGIngestRequest,
        RAGQueryRequest,
        MAX_AMENDEMENTS_LIMIT,
    )
    from api.llm_semantic_engine import (
        evaluate_similitude,
        is_local_endpoint,
        normalize_openai_base_url,
        resumer_amendement,
        sanitize_log_message,
        validate_endpoint_url,
    )
    from api.cache_manager import get_cached_classification, save_classification
    from api.deputes_resolver import resolve_signataires, MAPPING_ORGANES_XVII, get_depute_info
    from api.textes_resolver import extract_texte_ref, get_textes_reference, match_article_reference
    from api.commissions_resolver import resoudre_commission_et_mots_cles
    from api.participants_resolver import fetch_participants, resumer_par_groupe, resolve_dossier_ref
    from api import import_dossier
    from api.transport import DecompressionRequetes, ReseauPriveAutorise
except ModuleNotFoundError:
    import import_dossier
    from transport import DecompressionRequetes, ReseauPriveAutorise
    from deterministic_engine import (
        process_deterministic_sorting,
        normalize_text,
        strip_html_for_display,
        detect_gage_financier,
        calculate_priorite_appel,
        get_article_sort_key,
    )
    from legal_chapeau_parser import (
        parse_chapeau,
        calculer_priorite_derouleur,
        auditer_recevabilite_art40,
        detecter_dispositions_non_normatives,
    )
    from export_rtf import generer_prejaune_rtf
    from services.deterministic_classifier import classer_par_regles
    from schemas import (
        EnrichedAmendment,
        StatutMecanique,
        SurtranspositionRequest,
        RAGIngestRequest,
        RAGQueryRequest,
        MAX_AMENDEMENTS_LIMIT,
    )
    from llm_semantic_engine import (
        evaluate_similitude,
        is_local_endpoint,
        normalize_openai_base_url,
        resumer_amendement,
        sanitize_log_message,
        validate_endpoint_url,
    )
    from cache_manager import get_cached_classification, save_classification
    try:
        from deputes_resolver import resolve_signataires, MAPPING_ORGANES_XVII, get_depute_info
    except Exception:
        def resolve_signataires(x):
            return {"auteurs_formatte": str(x) if x else "", "groupe_principal": "", "est_rapporteur": False}
        MAPPING_ORGANES_XVII = {}
        def get_depute_info(x): return None
    try:
        from textes_resolver import extract_texte_ref, get_textes_reference, match_article_reference
    except Exception:
        def extract_texte_ref(x): return ""
        def get_textes_reference(x): return {}
        def match_article_reference(d, a): return None
    try:
        from commissions_resolver import resoudre_commission_et_mots_cles
    except Exception:
        def resoudre_commission_et_mots_cles(a):
            return {"commission_ref": "", "commission_libelle": "", "commission_abrege": "",
                    "commission_mots_cles": [], "commission_hors_champ": False}
    try:
        from participants_resolver import fetch_participants, resumer_par_groupe, resolve_dossier_ref
    except Exception:
        def fetch_participants(d, limite=100, utiliser_cache=True): return []
        def resumer_par_groupe(p): return []
        def resolve_dossier_ref(a): return ""


def clean_html_text(text: str) -> str:
    """
    Supprime les balises HTML et décode les entités XML/HTML pour un texte pur et net.
    Exemple : '<p style="text-align: justify;">Supprimer cet article.</p>' -> 'Supprimer cet article.'
    """
    if not text:
        return ""
    decoded = html.unescape(str(text))
    # Préserver les sauts de ligne pour les balises de paragraphe et de saut
    decoded = re.sub(r"<(?:br|/p|/div)[^>]*>", "\n", decoded, flags=re.IGNORECASE)
    clean = re.sub(r"<[^>]+>", "", decoded)
    clean = clean.replace("\xa0", " ").replace("&#160;", " ")
    clean = re.sub(r"[ \t]+", " ", clean)
    clean = re.sub(r"\n\s*\n+", "\n\n", clean)
    return clean.strip()


def extract_dispositif_raw(am: dict) -> str:
    """
    Extrait le dispositif en vérifiant TOUS les chemins possibles de l'Assemblée nationale :
      1. Chemin standard imbriqué : corps.contenuAuteur.dispositif
      2. Chemin à plat : corps.dispositif
      3. Chemin racine : dispositif
      4. Repli cartoucheInformatif si chaîne valide
    """
    if not isinstance(am, dict):
        return ""

    corps = am.get("corps") if isinstance(am.get("corps"), dict) else {}
    contenu_auteur = corps.get("contenuAuteur") if isinstance(corps.get("contenuAuteur"), dict) else {}

    # 1. Imbriqué standard
    disp = contenu_auteur.get("dispositif")
    if disp and isinstance(disp, str) and disp.strip():
        return clean_html_text(disp)

    # 2. À plat sous corps
    disp = corps.get("dispositif")
    if disp and isinstance(disp, str) and disp.strip():
        return clean_html_text(disp)

    # 3. Racine
    disp = am.get("dispositif")
    if disp and isinstance(disp, str) and disp.strip():
        return clean_html_text(disp)

    # 4. Cartouche informatif seulement si c'est du texte
    cartouche = corps.get("cartoucheInformatif")
    if cartouche and isinstance(cartouche, str) and cartouche.strip():
        return clean_html_text(cartouche)

    return ""


def extract_expose_sommaire(am: dict) -> str:
    """
    Extrait l'exposé sommaire en vérifiant TOUS les chemins possibles :
      1. corps.contenuAuteur.exposeSommaire
      2. corps.exposeSommaire
      3. exposeSommaire / expose_sommaire
    """
    if not isinstance(am, dict):
        return ""

    corps = am.get("corps") if isinstance(am.get("corps"), dict) else {}
    contenu_auteur = corps.get("contenuAuteur") if isinstance(corps.get("contenuAuteur"), dict) else {}

    candidates = [
        contenu_auteur.get("exposeSommaire"),
        corps.get("exposeSommaire"),
        am.get("exposeSommaire"),
        am.get("expose_sommaire"),
    ]
    for c in candidates:
        if c and isinstance(c, str) and c.strip():
            return clean_html_text(c)

    return ""


def format_article_title(art_str: str) -> str:
    """
    Formate le titre d'article pour éviter les doublons ('Article Article PREMIER').
    """
    if not art_str:
        return ""
    s = str(art_str).strip()
    s = re.sub(r"^(article\s+|art\.\s*)+", "Article ", s, flags=re.IGNORECASE)
    if re.match(r"^(premier|1er|\d+)\b", s, flags=re.IGNORECASE):
        s = f"Article {s}"
    return s

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

app = FastAPI(
    title="Bourbon.IA",
    description="Assistant législatif 100% local — API du hackathon AN 2026",
    version="0.1.0",
)

# Ordre Starlette : le dernier middleware ajouté est le plus externe.
# Vercel limite requêtes et réponses à 4,5 Mo : les gros échanges d'amendements
# voyagent compressés dans les deux sens (cf. api/transport.py).
app.add_middleware(DecompressionRequetes)
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.add_middleware(
    CORSMiddleware,
    # Application lancée en local, quel que soit le port (5174… si 5173 est pris).
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
    allow_origins=[
        "https://bourbon-ia.vercel.app",
        "http://localhost:5173",
        "http://localhost:3000",
        "http://127.0.0.1:5173",
    ],
    allow_methods=["*"],
    allow_headers=["*"],
)
# Site en ligne → serveur Bourbon.IA lancé sur le poste (localhost).
app.add_middleware(ReseauPriveAutorise)

class AnalyzeRequest(BaseModel):
    model_config = ConfigDict(use_enum_values=True)
    amendements: list = Field(..., max_length=MAX_AMENDEMENTS_LIMIT)
    model: str = "mac_mistral"
    provider: str = "groq"
    api_key: Optional[str] = None
    base_url: Optional[str] = None
    system_prompt: Optional[str] = None
    max_tokens: Optional[int] = None

class AnalyzeResult(BaseModel):
    id: str
    statut: str
    justification: str
    alerte_couleur: str
    rang: int = 0
    groupe: Optional[Dict[str, str]] = None

def _nettoyer_html(texte: Any) -> str:
    """
    Retire le balisage HTML du texte destiné à l'AFFICHAGE.
    Utilise strip_html_for_display pour supprimer les balises et décoder les entités HTML/XML.
    """
    return strip_html_for_display(texte)


def _enrichir_a_import(resultat: dict, source: dict, signataires=None) -> dict:
    """
    Ajoute groupe politique, commission, détection gage et assainissement DÈS L'IMPORT.
    """
    try:
        # ── Nettoyage HTML pour l'affichage (données AN réelles) ──
        for champ in ("dispositif", "texte", "expose_sommaire", "exposeSommaire"):
            if resultat.get(champ):
                resultat[champ] = strip_html_for_display(resultat[champ])

        # ── Détection de gage financier et audit recevabilité Art. 40 ──
        disp_texte = resultat.get("dispositif", "") or source.get("dispositif", "")
        audit_40 = auditer_recevabilite_art40(disp_texte, source)
        resultat["alerte_recevabilite_art40"] = bool(audit_40["alerte_recevabilite_art40"])
        resultat["motif_art40"] = audit_40["motif_art40"]
        resultat["gage_detecte"] = audit_40["gage_detecte"]
        resultat["est_gage"] = bool(audit_40["gage_detecte"]) or detect_gage_financier(
            disp_texte,
            source,
        )

        # ── Analyse syntaxique du chapeau et priorité au dérouleur ──
        chapeau_info = parse_chapeau(disp_texte)
        resultat["verbe_action"] = chapeau_info.verbe_action or None
        resultat["cible_type"] = chapeau_info.cible_type or None
        resultat["alinea_num"] = chapeau_info.alinea_num
        resultat["rang_phrase"] = chapeau_info.rang_phrase
        resultat["occurrence_mots"] = chapeau_info.occurrence_mots
        resultat["priorite_derouleur"] = calculer_priorite_derouleur(resultat)[0]
        resultat["alerte_non_normatif"] = bool(chapeau_info.alerte_non_normatif)
        resultat["motif_non_normatif"] = chapeau_info.motif_non_normatif

        # ── Groupe politique et rôle (référentiel local des députés) ──
        auteur_block = signataires.get("auteur", {}) if isinstance(signataires, dict) else {}
        if isinstance(auteur_block, list) and auteur_block:
            auteur_block = auteur_block[0] if isinstance(auteur_block[0], dict) else {}
        if not isinstance(auteur_block, dict):
            auteur_block = {}

        auteur_ref = (
            auteur_block.get("acteurRef")
            or source.get("auteur_ref")
            or resultat.get("auteur_ref")
            or ""
        )
        if auteur_ref:
            resultat["auteur_ref"] = str(auteur_ref)
            fiche = get_depute_info(str(auteur_ref)) or {}
            nom_complet = fiche.get("nom", "")
            if nom_complet and not resultat.get("auteur_nom"):
                parts = nom_complet.strip().split(" ", 1)
                if len(parts) == 2:
                    resultat.setdefault("auteur_prenom", parts[0])
                    resultat.setdefault("prenom", parts[0])
                    resultat["auteur_nom"] = parts[1]
                else:
                    resultat["auteur_nom"] = nom_complet
                trig = "".join(p[0].upper() for p in nom_complet.split() if p)[:3]
                resultat.setdefault("auteur_trigramme", trig)
                resultat.setdefault("trigramme", trig)
            org_ref = auteur_block.get("groupePolitiqueRef") or fiche.get("organeRef") or ""
            if org_ref and not resultat.get("groupRef"):
                resultat["groupRef"] = str(org_ref)
                resultat["groupe_politique_ref"] = str(org_ref)

        # Repli pour auteur_nom / prenom / trigramme depuis le libellé d'auteur si non résolu par PA...
        if not resultat.get("auteur_nom") and resultat.get("auteur"):
            clean_aut = re.sub(r"\s*\([^)]*\)\s*$", "", str(resultat["auteur"])).strip()
            clean_aut = re.sub(r"^(M\.|Mme|Mmes|MM\.)\s+", "", clean_aut, flags=re.IGNORECASE).strip()
            if clean_aut and clean_aut != "Inconnu":
                parts = clean_aut.split(" ", 1)
                if len(parts) == 2:
                    resultat.setdefault("auteur_prenom", parts[0])
                    resultat.setdefault("prenom", parts[0])
                    resultat["auteur_nom"] = parts[1]
                else:
                    resultat["auteur_nom"] = clean_aut
                trig = "".join(p[0].upper() for p in clean_aut.split() if p)[:3]
                resultat.setdefault("auteur_trigramme", trig)
                resultat.setdefault("trigramme", trig)
        else:
            if resultat.get("auteur_prenom") and not resultat.get("prenom"):
                resultat["prenom"] = resultat["auteur_prenom"]
            if resultat.get("auteur_trigramme") and not resultat.get("trigramme"):
                resultat["trigramme"] = resultat["auteur_trigramme"]

        source_sig = (
            signataires
            or source.get("auteurs")
            or resultat.get("auteurs")
            or resultat.get("auteur")
        )
        if source_sig:
            resolu = resolve_signataires(source_sig)
            groupe = resolu.get("groupe_principal", "") or ""
            if not resultat.get("groupe_politique") and groupe:
                resultat["groupe_politique"] = groupe
            if not resultat.get("groupe") and resultat.get("groupe_politique"):
                resultat["groupe"] = resultat["groupe_politique"]
            if resolu.get("est_rapporteur"):
                resultat["est_rapporteur"] = True
            if resolu.get("est_gouvernement"):
                resultat["est_gouvernement"] = True
            if resolu.get("role"):
                resultat["role"] = resolu["role"]

        # Détection explicite de typeAuteur
        type_auteur = (
            (signataires.get("auteur", {}).get("typeAuteur") if isinstance(signataires, dict) else "")
            or (source.get("signataires", {}).get("auteur", {}).get("typeAuteur") if isinstance(source.get("signataires"), dict) else "")
            or source.get("typeAuteur")
            or ""
        )
        if "rapporteur" in str(type_auteur).lower():
            resultat["est_rapporteur"] = True
            resultat["role"] = "Rapporteur"
        elif "gouvernement" in str(type_auteur).lower():
            resultat["est_gouvernement"] = True
            resultat["role"] = "Gouvernement"
            if not resultat.get("groupe_politique"):
                resultat["groupe_politique"] = "GOUVERNEMENT"
                resultat["groupe"] = "GOUVERNEMENT"

        # ── Commission + thèmes corrélés (uid d'organe embarqué dans l'uid) ──
        if not resultat.get("commission"):
            base = dict(source) if isinstance(source, dict) else {}
            base.setdefault("uid", resultat.get("id", ""))
            base.setdefault("dispositif", resultat.get("dispositif", ""))
            base.setdefault("exposeSommaire", resultat.get("expose_sommaire", ""))
            com = resoudre_commission_et_mots_cles(base)
            if com.get("commission_ref"):
                resultat["commission_ref"] = com["commission_ref"]
                resultat["commission"] = com.get("commission_abrege") or com.get("commission_libelle", "")
                resultat["commission_libelle"] = com.get("commission_libelle", "")
                resultat["commission_mots_cles"] = com.get("commission_mots_cles", [])
                resultat["commission_hors_champ"] = com.get("commission_hors_champ", False)

        # ── Priorité d'appel (Art. 98) & Cavalier législatif (Art. 45) ──
        dispo = resultat.get("dispositif", "") or source.get("dispositif", "")
        prio_appel, lib_appel = calculate_priorite_appel(dispo, None)
        resultat["priorite_appel"] = prio_appel
        resultat["libelle_appel"] = lib_appel
        if resultat.get("commission_hors_champ"):
            resultat["est_cavalier_art45"] = True
            resultat["alerte_art45"] = "⚠️ Risque Art. 45 (Lien indirect douteux)"
    except Exception as exc:  # noqa: BLE001
        logging.debug(f"Enrichissement à l'import ignoré : {exc}")
    return resultat


def normaliser_amendement(data, index: int = 0) -> dict:
    try:
        if not isinstance(data, dict):
            logging.warning(f"normaliser_amendement: entrée non-dict ignorée (type={type(data).__name__})")
            return {"id": f"amdt-{index}", "numero": "Inconnu", "article": "", "auteurs": [], "point_impact": {"type": ""}, "dispositif": "", "texte": "", "auteur": ""}
        
        # Selon le parsing frontend, l'objet peut être enveloppé par "amendement" ou l'être directement
        am = data.get("amendement", data)
        
        # On vérifie si c'est bien une structure de l'Assemblée (identification ou uid)
        # On vérifie si c'est bien une structure de l'Assemblée (identification ou uid)
        if "identification" in am or "uid" in am or "pointeurFragmentTexte" in am:
            def safe_str(val, default=""):
                if isinstance(val, dict):
                    if "@xmlns" in val or "@xmlns:xsi" in val or "@xsi:nil" in val:
                        return default
                    import json
                    return json.dumps(val, ensure_ascii=False)
                if isinstance(val, list):
                    import json
                    return json.dumps(val, ensure_ascii=False)
                res = str(val) if val is not None and str(val).strip() != "" else default
                return html.unescape(res)

            raw_numero = am.get("identification", {}).get("numeroLong", "Inconnu")
            numero = safe_str(raw_numero, "Inconnu")
            
            raw_article = am.get("pointeurFragmentTexte", {}).get("division", {}).get("titre", "")
            article = format_article_title(safe_str(raw_article))
            
            auteur = ""
            signataires = am.get("signataires", {})
            if isinstance(signataires, dict):
                auteur = html.unescape(safe_str(signataires.get("libelle", "")))
                if not auteur:
                    aut = signataires.get("auteur", {})
                    if isinstance(aut, dict):
                        auteur = safe_str(aut.get("acteurRef", "Inconnu"))
                    elif isinstance(aut, list) and len(aut) > 0:
                        auteur = safe_str(aut[0].get("acteurRef", "Inconnu"))
            else:
                auteur = html.unescape(safe_str(signataires))

            # Résolution enrichie facultative sécurisée
            try:
                res_sig = resolve_signataires(signataires or auteur)
                if res_sig.get("auteurs_formatte"):
                    auteur = res_sig["auteurs_formatte"]
            except Exception as e:
                logging.debug(f"Résolution signataire ignorée pour amendement {index}: {e}")

            raw_impact = am.get("pointeurFragmentTexte", {}).get("division", {}).get("articleDesignation", "")
            impact = safe_str(raw_impact)
            
            dispositif = extract_dispositif_raw(am)
            expose_sommaire = extract_expose_sommaire(am)
                
            raw_uid = am.get("uid", numero)
            uid = safe_str(raw_uid, numero)

            resultat = {
                "id": uid or f"amdt-{index}",
                "uid": uid or f"amdt-{index}",
                "numero": numero,
                "article": article,
                "auteurs": [auteur] if auteur else [],
                "point_impact": {"type": impact},
                "dispositif": dispositif,
                "texte": dispositif,
                "expose_sommaire": expose_sommaire,
                "exposeSommaire": expose_sommaire,
                "auteur": auteur,
                "role": "Député",
                "est_rapporteur": False,
                "est_gouvernement": False,
            }
            # Préservation des métadonnées structurelles AN pour le pipeline V2 (_build_enriched & tri déterministe)
            for raw_key in (
                "identification",
                "pointeurFragmentTexte",
                "signataires",
                "discussionIdentique",
                "idDiscussionIdentique",
                "estIdentique",
                "amendementParentRef",
                "cycleDeVie",
                "sort",
                "texteLegislatifRef",
                "dossier_ref",
                "dossier_titre",
                "title",
            ):
                if am.get(raw_key) is not None:
                    resultat[raw_key] = am[raw_key]

            corps_dict = am.get("corps") if isinstance(am.get("corps"), dict) else {}
            cartouche_info = corps_dict.get("cartoucheInformatif") or am.get("cartoucheInformatif")
            if cartouche_info:
                resultat["corps"] = {"cartoucheInformatif": cartouche_info}
                resultat["cartoucheInformatif"] = cartouche_info

            ident_dict = am.get("identification") if isinstance(am.get("identification"), dict) else {}
            if ident_dict.get("numeroOrdreDepot") is not None:
                resultat["numeroOrdreDepot"] = ident_dict["numeroOrdreDepot"]
            elif am.get("numeroOrdreDepot") is not None:
                resultat["numeroOrdreDepot"] = am["numeroOrdreDepot"]

            est_id_off = bool(am.get("discussionIdentique") or am.get("estIdentique") or am.get("est_identique_officiel"))
            id_disc_off = am.get("idDiscussionIdentique") or am.get("id_discussion_identique")
            resultat["est_identique_officiel"] = est_id_off
            resultat["isIdentical"] = est_id_off
            if id_disc_off:
                resultat["id_discussion_identique"] = str(id_disc_off)
                resultat["discussionId"] = str(id_disc_off)

            if am.get("texteLegislatifRef") and not resultat.get("dossier_ref"):
                resultat["dossier_ref"] = am["texteLegislatifRef"]

            # Commission saisie au fond (import « Depuis l'Assemblée ») : conservée
            # pour que le tri retrouve les thèmes des amendements de séance plénière.
            if am.get("commissionFondRef"):
                resultat["commissionFondRef"] = am["commissionFondRef"]
            # Date de dépôt (tri chronologique du tableau et fiche détail) : à la racine pour
            # l'import « Depuis l'Assemblée », sous cycleDeVie dans les exports AN.
            cycle = am.get("cycleDeVie") if isinstance(am.get("cycleDeVie"), dict) else {}
            date_depot = am.get("dateDepot") or am.get("date_depot") or cycle.get("dateDepot")
            if isinstance(date_depot, str) and date_depot:
                resultat["dateDepot"] = date_depot
                resultat["date_depot"] = date_depot
            return _enrichir_a_import(resultat, am, signataires)

        # Données déjà plates (ex: sampleAmendments.json)
        if not data.get("id"):
            data["id"] = f"amdt-{index}"
        if not data.get("dispositif"):
            data["dispositif"] = extract_dispositif_raw(data)
            data["texte"] = data["dispositif"]
        if not data.get("expose_sommaire") and not data.get("exposeSommaire"):
            data["expose_sommaire"] = extract_expose_sommaire(data)
        if data.get("article"):
            data["article"] = format_article_title(data["article"])
        if data.get("dateDepot") and not data.get("date_depot"):
            data["date_depot"] = data["dateDepot"]
        elif data.get("date_depot") and not data.get("dateDepot"):
            data["dateDepot"] = data["date_depot"]
        return _enrichir_a_import(data, data, data.get("signataires"))
    except Exception as e:
        import traceback
        logging.error(f"Erreur de normalisation sur l'amendement {index}: {e}\n{traceback.format_exc()}")
        return {"id": f"amdt-err-{index}", "numero": "Erreur", "article": "", "auteurs": [], "point_impact": {"type": ""}, "dispositif": "", "texte": "", "auteur": ""}

@app.post("/api/normalize")
@app.post("/api/v2/normaliser")
async def normalize_endpoint(payload: AnalyzeRequest):
    try:
        # Résolution automatique du dossier législatif de référence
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
                results.append({"id": f"amdt-err-{i}", "numero": "Erreur", "article": "", "auteurs": [], "point_impact": {"type": ""}, "dispositif": "", "texte": "", "auteur": ""})
        return results
    except Exception as e:
        import traceback
        logging.error(f"❌ Crash normalize_endpoint: {e}\n{traceback.format_exc()}")
        return JSONResponse(
            status_code=500,
            content={"error": f"Erreur de normalisation: {str(e)}"}
        )

@app.get("/api/participants")
def participants_endpoint(
    dossier_ref: Optional[str] = None,
    amendement_uid: Optional[str] = None,
    limite: int = 100,
):
    """
    Participants d'un TEXTE DE LOI : nom de famille, prénom, groupe politique,
    rôle tenu (rapporteur, initiateur, auteur, cosignataire) et implication.

    Granularité volontairement au niveau du DOSSIER et non de l'amendement :
    un texte courant compte 200+ participants, inaffichables ligne par ligne.

    Accepte `dossier_ref` (DLR…) OU `amendement_uid` (AM…) : beaucoup d'imports
    ne portent aucune référence de dossier, le second paramètre permet alors de
    reconstruire le lien en un unique appel.

    Ne renvoie jamais d'erreur : en cas d'indisponibilité réseau, la liste est
    vide et le panneau front s'affiche sans bloquer le dérouleur.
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


# ══════════════════════════════════════════════════════════════════════════
# IMPORT DIRECT — amendements d'un dossier législatif (api/import_dossier.py)
# ══════════════════════════════════════════════════════════════════════════
def _import_indisponible(exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=503, content={"error": str(exc)})


@app.get("/api/v2/dossiers")
def dossiers_endpoint(recherche: str = ""):
    """Recherche de dossiers législatifs (XVIIe législature) par mots du titre."""
    try:
        return {"dossiers": import_dossier.rechercher_dossiers(recherche[:200])}
    except import_dossier.ImportIndisponible as exc:
        return _import_indisponible(exc)


@app.get("/api/v2/dossiers/{dossier_uid}/liasses")
def liasses_endpoint(dossier_uid: str):
    """Étapes de lecture du dossier ayant des amendements à l'Assemblée."""
    if not import_dossier.dossier_uid_valide(dossier_uid):
        raise HTTPException(status_code=400, detail="Identifiant de dossier invalide.")
    try:
        return {"liasses": import_dossier.lister_liasses(dossier_uid)}
    except import_dossier.ImportIndisponible as exc:
        return _import_indisponible(exc)


@app.get("/api/v2/dossiers/{dossier_uid}/amendements")
def amendements_dossier_endpoint(dossier_uid: str, etape: str):
    """Amendements d'une liasse, au format brut de l'Assemblée (à normaliser comme un import JSON)."""
    if not import_dossier.dossier_uid_valide(dossier_uid) or etape not in import_dossier.ETAPES_AN:
        raise HTTPException(status_code=400, detail="Dossier ou étape invalide.")
    try:
        return import_dossier.amendements_de_liasse(dossier_uid, etape)
    except import_dossier.ImportIndisponible as exc:
        return _import_indisponible(exc)


@app.get("/api/health")
def health():
    return {"status": "ok"}


# ══════════════════════════════════════════════════════════════════════════
# ROUTE V2 — Pipeline End-to-End (Déterministe → Cache → LLM → Data Mapper)
# ══════════════════════════════════════════════════════════════════════════

class V2AnalyzeRequest(BaseModel):
    """Payload d'entrée pour le pipeline V2."""
    model_config = ConfigDict(use_enum_values=True)
    amendements: list = Field(..., max_length=MAX_AMENDEMENTS_LIMIT)
    model: str = "local-model"
    llm_endpoint: Optional[str] = None
    base_url: str = "http://localhost:1234/v1" # rétrocompatibilité V1
    api_key: str = "local-key"
    provider: str = "local"  # "local" | "groq" (clé utilisateur) | "groq_auto" (clé serveur)
    temperature: float = 0.1
    max_tokens: int = 1024
    textes_reference: dict[str, str] = Field(default_factory=dict, description="Texte de loi initial par article (ex: {'Article 1er': '...'})")

class V2AnalyzeSingleRequest(V2AnalyzeRequest):
    """Payload d'entrée pour l'analyse d'un seul amendement (avec contexte global)."""
    target_uid: str


class ResumeRequest(BaseModel):
    """Payload de /api/v2/resumer : un amendement + les réglages IA (mêmes champs que V2)."""
    amendement_uid: Optional[str] = Field(None, max_length=150)
    article: Optional[str] = Field(None, max_length=200)
    dispositif: str = Field("", max_length=500_000)
    expose_sommaire: Optional[str] = Field("", max_length=500_000)
    texte_loi_reference: Optional[str] = Field(None, max_length=500_000)
    model: str = Field("local-model", max_length=200)
    llm_endpoint: Optional[str] = Field(None, max_length=500)
    base_url: str = Field("http://localhost:1234/v1", max_length=500)
    api_key: str = Field("local-key", max_length=500)
    provider: str = Field("local", max_length=20)


GROQ_ENDPOINT = "https://api.groq.com/openai/v1"

# Sémaphore global partagé : sérialise tous les appels vers un serveur LLM local
# (LM Studio / Ollama configuré en Parallel: 1) afin d'éviter les files d'attente
# concurrentes et les coupures « Client disconnected ».
_LOCAL_LLM_SEMAPHORE = asyncio.Semaphore(1)


def _est_llm_local(provider: Optional[str], endpoint: Optional[str]) -> bool:
    """Retourne True si l'appel cible un serveur LLM local."""
    if (provider or "").strip().lower() == "local":
        return True
    if (provider or "").strip().lower() in ("groq", "groq_auto"):
        return False
    return is_local_endpoint(endpoint)


def _nettoyer_cle_api(brute: Optional[str]) -> str:
    """
    Retire ce qu'un copier-coller ajoute souvent autour d'une clé (guillemets,
    espaces, retour à la ligne, « Bearer », « GROQ_API_KEY= ») — repris de la
    version de Justin (db1ccd9), qui faisait fonctionner la clé Vercel actuelle.
    """
    if brute is None:
        return ""
    s = str(brute).strip().strip("\"'` \t\r\n")
    if s.lower().startswith("bearer "):
        s = s[7:].strip().strip("\"'` \t\r\n")
    if s.startswith("GROQ_API_KEY="):
        s = s[len("GROQ_API_KEY="):].strip().strip("\"'` \t\r\n")
    return s


def _cle_groq_serveur() -> str:
    """Clé Groq de la démo : GROQ_API_KEY (ou VITE_GROQ_API_KEY / GROQ_KEY), nettoyée."""
    return _nettoyer_cle_api(os.getenv("GROQ_API_KEY") or os.getenv("VITE_GROQ_API_KEY") or os.getenv("GROQ_KEY"))


# Modèle de la démo publique (groq_auto). llama-3.3-70b-versatile renvoie une
# erreur 404 (NotFoundError) avec la clé du projet : modèle retenu par Justin
# (346b252). GROQ_MODEL permet d'en changer sans toucher au code.
GROQ_DEMO_MODEL_DEFAUT = "openai/gpt-oss-20b"


def _modele_llm(payload: "V2AnalyzeRequest | ResumeRequest") -> str:
    """Modèle effectivement appelé : imposé par le serveur en mode groq_auto."""
    if payload.provider == "groq_auto":
        return os.getenv("GROQ_MODEL", "").strip() or GROQ_DEMO_MODEL_DEFAUT
    return payload.model


def _parametres_llm(payload: "V2AnalyzeRequest | ResumeRequest") -> tuple[str, str]:
    """
    Renvoie (endpoint, clé API) pour l'appel LLM.

    Mode « groq_auto » (démo publique) : la clé est lue dans la variable
    d'environnement GROQ_API_KEY du serveur — jamais dans le code ni envoyée
    au navigateur. L'endpoint est alors FORCÉ sur Groq : un client ne doit pas
    pouvoir faire envoyer la clé du serveur vers une autre adresse.
    """
    if payload.provider == "groq_auto":
        cle = _cle_groq_serveur()
        if not cle:
            logging.warning("Mode groq_auto demandé mais GROQ_API_KEY absente de l'environnement serveur.")
        return GROQ_ENDPOINT, cle or "cle-absente"
    return payload.llm_endpoint or payload.base_url, _nettoyer_cle_api(payload.api_key) or payload.api_key


def _inject_textes_reference(enriched_list: list[EnrichedAmendment], textes_ref: dict[str, str]):
    """Injecte le texte initial du projet de loi correspondant à l'article visé."""
    if not textes_ref:
        return
    for a in enriched_list:
        if a.article_vise and not a.texte_loi_reference:
            matched = match_article_reference(textes_ref, a.article_vise)
            if matched:
                a.texte_loi_reference = matched


def _resoudre_commission(am: dict, dispositif: Any, expose: Any) -> dict:
    """
    Résout la commission saisie et corrèle son périmètre thématique au texte.

    Encapsulé ici pour que `_build_enriched` reste lisible et pour garantir
    qu'une défaillance du résolveur ne casse jamais la construction de
    l'amendement (retour de champs vides plutôt qu'exception).
    """
    try:
        source = dict(am)
        # On fournit le texte au résolveur sous les clés qu'il sait lire.
        source.setdefault("dispositif", dispositif or "")
        source.setdefault("exposeSommaire", expose or "")
        return resoudre_commission_et_mots_cles(source)
    except Exception as exc:  # noqa: BLE001
        logging.warning(f"⚠️ Résolution commission ignorée ({exc}).")
        return {
            "commission_ref": "", "commission_libelle": "", "commission_abrege": "",
            "commission_mots_cles": [], "commission_hors_champ": False,
        }


def _build_enriched(raw: dict, index: int) -> EnrichedAmendment:
    """
    Convertit un amendement brut (format AN / normalisé) en EnrichedAmendment Pydantic.
    Tolère les données manquantes grâce aux valeurs par défaut du schéma.
    """
    am = raw.get("amendement", raw)

    # ── Identifiants ──
    uid = am.get("uid") or am.get("id") or raw.get("id") or f"amdt-{index}"
    numero = str(am.get("identification", {}).get("numeroLong", "") or am.get("numero", "") or raw.get("numero", ""))

    # ── Texte juridique universel (tous chemins vérifiés) ──
    dispositif_raw = extract_dispositif_raw(am) or extract_dispositif_raw(raw) or am.get("texte", "") or raw.get("texte", "")
    expose = extract_expose_sommaire(am) or extract_expose_sommaire(raw)

    # ── Division / Article ──
    division = am.get("pointeurFragmentTexte", {}).get("division", {})
    raw_article = division.get("articleDesignationCourte", "") or division.get("titre", "") or am.get("article", "") or raw.get("article", "")
    article = format_article_title(raw_article)

    # ── Auteur et Groupe ──
    signataires = am.get("signataires", {}) or raw.get("signataires", {})
    auteur_block = signataires.get("auteur", {}) if isinstance(signataires, dict) else {}
    auteur_ref = auteur_block.get("acteurRef", "") if isinstance(auteur_block, dict) else (am.get("auteur_ref") or "")
    groupe_ref = (
        auteur_block.get("groupePolitiqueRef", "") if isinstance(auteur_block, dict) else ""
    ) or am.get("groupePolitiqueRef", "") or raw.get("groupRef", "") or ""

    # Détection de groupe politique officiel en priorité absolue
    groupe_nom = ""
    if groupe_ref and str(groupe_ref) in MAPPING_ORGANES_XVII:
        groupe_nom = MAPPING_ORGANES_XVII[str(groupe_ref)]

    # Repli : résolution via le référentiel local des députés.
    # Sans cela, le groupe politique reste vide dès que l'amendement ne porte
    # pas de `groupePolitiqueRef` explicite — c'est-à-dire la majorité des
    # imports réels. Le résolveur sait retrouver le groupe À LA FOIS par
    # matricule (PA841701 -> EcoS) et par nom (« Mme Cathala » -> LFI-NFP),
    # le tout hors-ligne depuis api/data/deputes_active.json.
    # ⚠️ Ne JAMAIS écraser un groupe explicitement fourni par la source : la
    # recherche par nom est approximative (homonymes) et dégraderait une donnée
    # déjà fiable. Le repli ne sert que lorsque tout le reste est vide.
    groupe_explicite = (
        am.get("groupe_politique", "") or raw.get("groupe_politique", "") or raw.get("groupe", "") or ""
    )
    if not groupe_nom and not groupe_explicite:
        try:
            source_signataires = signataires or auteur_ref or am.get("auteurs") or raw.get("auteurs")
            if source_signataires:
                resolu = resolve_signataires(source_signataires)
                groupe_nom = resolu.get("groupe_principal", "") or ""
                # Si on a identifié le groupe sans en connaître la clé, on la
                # complète depuis la fiche du député (utile au <PoliticalGroupTag>).
                if groupe_nom and not groupe_ref and auteur_ref:
                    fiche = get_depute_info(str(auteur_ref)) or {}
                    groupe_ref = fiche.get("organeRef", "") or groupe_ref
        except Exception as exc:  # noqa: BLE001
            logging.debug(f"Résolution groupe politique ignorée : {exc}")

    # ── Détection de qualité Rapporteur / Commission / Gouvernement ──
    qualite_auteur = str(auteur_block.get("qualite") or "").lower()
    type_aut = str(auteur_block.get("typeAuteur") or am.get("typeAuteur") or "").lower()
    is_rapporteur = "rapporteur" in qualite_auteur or "commission" in qualite_auteur or "rapporteur" in type_aut
    if not is_rapporteur:
        auteurs_list = am.get("auteurs") or raw.get("auteurs", [])
        if auteurs_list:
            auteurs_join = " ".join(str(x) for x in auteurs_list).lower()
            if "rapporteur" in auteurs_join or "commission" in auteurs_join:
                is_rapporteur = True

    is_gouvernement = (
        "gouvernement" in qualite_auteur
        or "gouvernement" in type_aut
        or groupe_nom == "GOUVERNEMENT"
        or "gouvernement" in str(am.get("auteurs") or "").lower()
        or "gouvernement" in str(raw.get("signataires") or "").lower()
    )
    if is_gouvernement and not groupe_nom:
        groupe_nom = "GOUVERNEMENT"

    # ── Identiques officiels ──
    est_identique = bool(am.get("discussionIdentique") or am.get("estIdentique") or am.get("est_identique_officiel"))
    id_discussion = am.get("idDiscussionIdentique") or am.get("id_discussion_identique")

    # ── Rattachement de sous-amendement et détection gage ──
    p_ref = (
        am.get("amendementParentRef")
        or raw.get("amendementParentRef")
        or am.get("amendement_parent_ref")
        or raw.get("amendement_parent_ref")
    )
    amendement_parent_ref = None
    if isinstance(p_ref, dict):
        if p_ref.get("@xsi:nil") != "true" and p_ref.get("@nil") != "true":
            amendement_parent_ref = p_ref.get("#text") or p_ref.get("uid") or None
    elif isinstance(p_ref, str) and p_ref.strip() and p_ref.lower() not in ("none", "null", "false"):
        amendement_parent_ref = p_ref.strip()

    audit_40 = auditer_recevabilite_art40(dispositif_raw, raw)
    est_gage = bool(audit_40["gage_detecte"]) or detect_gage_financier(dispositif_raw, raw)
    chapeau_info = parse_chapeau(dispositif_raw or "")

    role = "Gouvernement" if is_gouvernement else ("Rapporteur" if is_rapporteur else "Député")

    auteur_nom = am.get("auteur_nom", "") or raw.get("auteur_nom", "") or ""
    auteur_prenom = am.get("auteur_prenom", "") or raw.get("auteur_prenom", "") or ""
    auteur_trigramme = am.get("auteur_trigramme", "") or raw.get("auteur_trigramme", "") or ""
    if auteur_ref and not auteur_nom:
        fiche_dep = get_depute_info(str(auteur_ref)) or {}
        nom_complet = fiche_dep.get("nom", "")
        if nom_complet:
            parts = nom_complet.strip().split(" ", 1)
            if len(parts) == 2:
                auteur_prenom = auteur_prenom or parts[0]
                auteur_nom = parts[1]
            else:
                auteur_nom = nom_complet
            auteur_trigramme = auteur_trigramme or "".join(p[0].upper() for p in nom_complet.split() if p)[:3]
        if not groupe_ref and fiche_dep.get("organeRef"):
            groupe_ref = fiche_dep["organeRef"]

    return EnrichedAmendment(
        amendement_uid=str(uid),
        numero_long=numero,
        dispositif_raw=str(dispositif_raw) if dispositif_raw else "",
        expose_sommaire=str(expose) if expose else "",
        article_vise=str(article) if article else "",
        auteur_ref=str(auteur_ref),
        auteur_nom=auteur_nom,
        auteur_prenom=auteur_prenom,
        auteur_trigramme=auteur_trigramme,
        auteurs_raw=am.get("auteurs", []) or raw.get("auteurs", []),
        groupe_politique_ref=str(groupe_ref),
        groupe_politique=groupe_nom or am.get("groupe_politique", "") or raw.get("groupe_politique", "") or raw.get("groupe", "") or "",
        dossier_ref=am.get("texteLegislatifRef", "") or am.get("dossier_ref", "") or raw.get("dossier_ref", "") or "",
        dossier_titre=am.get("dossier_titre", "") or raw.get("title", "") or "",
        est_identique_officiel=est_identique,
        id_discussion_identique=str(id_discussion) if id_discussion else None,
        est_rapporteur=is_rapporteur,
        est_gouvernement=is_gouvernement,
        role=role,
        amendement_parent_ref=amendement_parent_ref,
        est_gage=est_gage,
        alerte_recevabilite_art40=bool(audit_40["alerte_recevabilite_art40"]),
        motif_art40=audit_40["motif_art40"],
        gage_detecte=audit_40["gage_detecte"],
        verbe_action=chapeau_info.verbe_action or None,
        cible_type=chapeau_info.cible_type or None,
        alinea_num=chapeau_info.alinea_num,
        rang_phrase=chapeau_info.rang_phrase,
        occurrence_mots=chapeau_info.occurrence_mots,
        alerte_non_normatif=bool(chapeau_info.alerte_non_normatif),
        motif_non_normatif=chapeau_info.motif_non_normatif,
        # ── Commission + corrélation thématique (résolu hors-ligne) ──
        **_resoudre_commission(am, dispositif_raw, expose),
        raw_dict=raw,
    )


def _to_frontend(amend: EnrichedAmendment, llm_result: Optional[dict] = None) -> dict:
    """
    Data Mapper : convertit l'objet Pydantic snake_case en dict camelCase
    consommable directement par les composants React.
    """
    base = {
        # ── Identifiants (utilisés par AmendmentTable) ──
        "uid": amend.amendement_uid,
        "id": amend.amendement_uid,
        "numero": amend.numero_long,
        "article": amend.article_vise,

        # ── Auteur (pour <AuthorBadge>) ──
        "auteur_nom": amend.auteur_nom,
        "auteur_prenom": amend.auteur_prenom,
        "auteur_trigramme": amend.auteur_trigramme,
        "auteur": {
            "nom": amend.auteur_nom,
            "prenom": amend.auteur_prenom,
            "trigramme": amend.auteur_trigramme,
        },
        "auteur_string": " ".join(p for p in [amend.auteur_prenom, amend.auteur_nom] if p) or (amend.auteurs_raw[0] if amend.auteurs_raw else (amend.auteur_ref or "—")),
        "auteurs": amend.auteurs_raw if amend.auteurs_raw else ([" ".join(p for p in [amend.auteur_prenom, amend.auteur_nom] if p)] if amend.auteur_nom else [amend.auteur_ref or "—"]),
        "auteurs_raw": amend.auteurs_raw,

        # ── Groupe politique (pour <PoliticalGroupTag>) ──
        "groupRef": amend.groupe_politique_ref,
        "groupe_politique": amend.groupe_politique,
        "groupe": amend.groupe_politique,
        "est_rapporteur": getattr(amend, "est_rapporteur", False),
        "est_gouvernement": getattr(amend, "est_gouvernement", False),
        "role": getattr(amend, "role", "Gouvernement" if getattr(amend, "est_gouvernement", False) else ("Rapporteur" if getattr(amend, "est_rapporteur", False) else "Député")),
        "texte_loi_reference": amend.texte_loi_reference,

        # ── Dossier législatif (pour <LegislativeContext>) ──
        "dossier_ref": amend.dossier_ref,
        "title": amend.dossier_titre,

        # ── Commission + thèmes corrélés (pour <CommissionKeywords>) ──
        "commission_ref": amend.commission_ref,
        "commission": amend.commission_abrege or amend.commission_libelle,
        "commission_libelle": amend.commission_libelle,
        "commission_mots_cles": amend.commission_mots_cles,
        "commission_hors_champ": amend.commission_hors_champ,

        # ── Identiques officiels (pour <IdentiqueAlert>) ──
        "isIdentical": amend.est_identique_officiel,
        "discussionId": amend.id_discussion_identique,

        # ── Gage financier (Art. 40), chapeau et sous-amendements ──
        "est_gage": amend.est_gage,
        "alerte_recevabilite_art40": amend.alerte_recevabilite_art40,
        "motif_art40": amend.motif_art40,
        "gage_detecte": amend.gage_detecte,
        "verbe_action": amend.verbe_action,
        "cible_type": amend.cible_type,
        "alinea_num": amend.alinea_num,
        "rang_phrase": amend.rang_phrase,
        "occurrence_mots": amend.occurrence_mots,
        "priorite_derouleur": amend.priorite_derouleur,
        "alerte_non_normatif": amend.alerte_non_normatif,
        "motif_non_normatif": amend.motif_non_normatif,
        "amendement_parent_ref": amend.amendement_parent_ref,
        "amendementParentRef": amend.amendement_parent_ref,

        # ── Texte juridique assaini ──
        "dispositif": strip_html_for_display(amend.dispositif_raw or amend.dispositif_clean),
        "dispositif_clean": amend.dispositif_clean,
        "texte": strip_html_for_display(amend.dispositif_raw or amend.dispositif_clean),
        "expose_sommaire": strip_html_for_display(amend.expose_sommaire),

        # ── Classification mécanique ──
        "point_impact": {"type": amend.point_impact or ""},
        "statut_mecanique": amend.statut_mecanique,
        "justification_mecanique": amend.justification_mecanique,
        "groupe_identique_id": amend.groupe_identique_id,

        # ── Ordre d'appel en séance (Art. 98 Règlement AN) ──
        "priorite_appel": getattr(amend, "priorite_appel", 5) or 5,
        "libelle_appel": getattr(amend, "libelle_appel", ""),

        # ── Amendements tombants (Chute par ricochet) ──
        "parent_suppression_id": getattr(amend, "parent_suppression_id", None),
        "parent_suppression_numero": getattr(amend, "parent_suppression_numero", None),
        "tombe_si_adoption": getattr(amend, "tombe_si_adoption", False),
        "tombe_si_adoption_de": getattr(amend, "tombe_si_adoption_de", []),
        "alerte_tombant": getattr(amend, "alerte_tombant", None),

        # ── Cavalier législatif (Article 45 de la Constitution) ──
        "est_cavalier_art45": getattr(amend, "est_cavalier_art45", False),
        "alerte_art45": getattr(amend, "alerte_art45", None),
    }

    raw_d = amend.raw_dict if isinstance(amend.raw_dict, dict) else {}
    raw_am = raw_d.get("amendement", raw_d) if isinstance(raw_d, dict) else {}
    cycle_d = raw_am.get("cycleDeVie") if isinstance(raw_am.get("cycleDeVie"), dict) else {}
    date_dep = (
        raw_d.get("date_depot")
        or raw_d.get("dateDepot")
        or raw_am.get("dateDepot")
        or cycle_d.get("dateDepot")
        or ""
    )
    if date_dep:
        base["dateDepot"] = date_dep
        base["date_depot"] = date_dep

    # ── Résultat LLM sémantique (si disponible) ──
    if llm_result:
        statut_llm = llm_result.get("statut", "NOUVEAU")
        if statut_llm == "NOUVEAU":
            statut_llm = "Isolé"
            
        if statut_llm == "Discussion commune":
            couleur = "orange"
        elif statut_llm == "Similaire":
            couleur = "vert"
        else:
            couleur = "gris" # Isolé

        cible_id = llm_result.get("id_discussion_cible")
        groupe_obj = None
        if statut_llm in ("Discussion commune", "Similaire") and cible_id:
            groupe_obj = {"type": "discussion_commune", "groupe_id": str(cible_id)}
        elif statut_llm == "Identique":
            gid = amend.groupe_identique_id or cible_id or amend.cluster_id or amend.amendement_uid
            groupe_obj = {"type": "identiques", "groupe_id": str(gid)}
            
        base["resultat_ia"] = {
            "id": amend.amendement_uid,
            "statut": statut_llm,
            "groupe": groupe_obj,
            "analyse_intention": llm_result.get("analyse_intention", ""),
            "analyse_politique": llm_result.get("analyse_politique", ""),
            "id_discussion_cible": cible_id,
            "niveau_confiance": llm_result.get("niveau_confiance", 0.0),
            "justification": llm_result.get("analyse_intention", ""),
            "alerte_couleur": couleur,
            "cached": llm_result.get("cached", False),
        }

    # ── Résultat déterministe injecté comme resultat_ia si pas de LLM ──
    if not base.get("resultat_ia") and amend.statut_mecanique != StatutMecanique.NOUVEAU:
        groupe_obj = None
        if amend.statut_mecanique == StatutMecanique.ISOLE_MECANIQUE:
            statut_display = "Isolé"
            couleur = "gris"
            intention = f"Détecté mécaniquement : {amend.justification_mecanique}"
            politique = "Amendement sans concurrence sur sa zone d'impact (isolé d'office sans LLM)."
            confiance = 1.0
        elif amend.statut_mecanique == StatutMecanique.DOUBLON_MECANIQUE:
            # Même texte, même auteur : copie à retirer (« Supprimer les doublons »).
            statut_display = "Doublon"
            couleur = amend.alerte_couleur or "orange"
            intention = f"Détecté mécaniquement : {amend.justification_mecanique}"
            politique = "Classification déterministe (100 % fiable, sans IA)."
            confiance = 1.0
        elif amend.statut_mecanique == StatutMecanique.SEANCE_PLENIERE:
            # Règle de l'équipe : séance plénière → discussion commune (sans IA).
            statut_display = "Discussion commune"
            couleur = amend.alerte_couleur or "orange"
            intention = f"Détecté mécaniquement : {amend.justification_mecanique}"
            politique = "Classement par règle (séance plénière), sans IA."
            confiance = 1.0
            groupe_obj = {
                "type": "discussion_commune",
                "groupe_id": str(amend.cluster_id or f"SEANCE-{amend.article_vise or 'ART'}"),
            }
        else:
            statut_display = "Identique" # Strict mapping anti-jargon
            couleur = amend.alerte_couleur or "rouge"
            intention = f"Détecté mécaniquement : {amend.justification_mecanique}"
            politique = "Classification déterministe (100 % fiable, sans IA)."
            confiance = 1.0
            gid = amend.groupe_identique_id or amend.id_discussion_identique or amend.cluster_id
            if gid:
                groupe_obj = {"type": "identiques", "groupe_id": str(gid)}

        base["resultat_ia"] = {
            "id": amend.amendement_uid,
            "statut": statut_display,
            "groupe": groupe_obj,
            "justification": amend.justification_mecanique,
            "alerte_couleur": couleur,
            "analyse_intention": intention,
            "analyse_politique": politique,
            "niveau_confiance": confiance,
        }
    elif not base.get("resultat_ia") and amend.statut_mecanique == StatutMecanique.NOUVEAU:
        base["resultat_ia"] = {
            "id": amend.amendement_uid,
            "statut": "Isolé",
            "groupe": None,
            "justification": "En attente d'analyse IA...",
            "alerte_couleur": "gris",
            "analyse_intention": "",
            "analyse_politique": "",
            "niveau_confiance": 0.0,
        }

    # ── Drapeaux de clustering et d'optimisation LLM ──
    base["_skipLLM"] = bool(amend.skip_llm or amend.statut_mecanique != StatutMecanique.NOUVEAU)
    base["skip_llm"] = base["_skipLLM"]
    base["cluster_id"] = amend.cluster_id

    # ── Whitelist et filtrage de sécurité (C-03) ──
    # Ne préserver que les clés inoffensives provenant des données d'origine
    WHITELIST_RAW_KEYS = {
        "rapporteur", "sort", "dateDepot", "date_depot", "dateSort", "statut", "signataires", "coSignataires",
        "texte", "numOrdre", "dossierRef", "triAmendement", "identification", "pointeurFragmentTexte",
        "discussionIdentique", "idDiscussionIdentique", "estIdentique", "amendementParentRef",
        "cycleDeVie", "corps", "texteLegislatifRef", "commissionFondRef",
    }

    filtered_raw = {}
    if amend.raw_dict and isinstance(amend.raw_dict, dict):
        for k, v in amend.raw_dict.items():
            if not k.startswith("_") and (k in WHITELIST_RAW_KEYS or k in base):
                filtered_raw[k] = v

    filtered_raw.update(base)

    # Filtrage strict de sécurité : élimination absolue de toute clé privée/technique commençant par '_' (sauf _skipLLM requis pour l'orchestrateur frontend)
    return {k: v for k, v in filtered_raw.items() if not k.startswith("_") or k == "_skipLLM"}

@app.post("/api/v2/mecanique")
async def v2_mecanique(payload: V2AnalyzeRequest):
    """
    Route ultra-rapide (sans LLM) pour renvoyer le tri mécanique immédiatement.
    """
    try:
        # Auto-résolution du dossier législatif si non fourni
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
        import traceback
        logging.error(f"❌ Crash v2_mecanique: {e}\n{traceback.format_exc()}")
        return JSONResponse(
            status_code=500,
            content={"error": f"Erreur interne lors du tri mécanique: {str(e)}", "details": str(e)}
        )


@app.post("/api/v2/analyser")
async def v2_analyser(raw_request: Request, payload: V2AnalyzeRequest):
    """
    Pipeline V2 complet : Normalisation → Tri déterministe → Cache → LLM → Data Mapper.
    Retourne une liste de dicts camelCase prêts pour le front-end React.
    """
    start = time.time()
    logging.info(f"🚀 V2 Pipeline démarré pour {len(payload.amendements)} amendement(s)")

    try:
        # ── Phase 1 : Conversion en EnrichedAmendment ──
        enriched: list[EnrichedAmendment] = []
        for i, raw in enumerate(payload.amendements):
            try:
                enriched.append(_build_enriched(raw, i))
            except Exception as exc:
                logging.warning(f"⚠️ Amendement {i} ignoré (conversion) : {exc}")

        if not enriched:
            return []

        # ── Injection des textes de référence de loi (avec auto-résolution) ──
        textes_ref = payload.textes_reference
        if not textes_ref:
            texte_ref_id = extract_texte_ref(payload.amendements)
            if texte_ref_id:
                textes_ref = get_textes_reference(texte_ref_id)

        if textes_ref:
            _inject_textes_reference(enriched, textes_ref)

        # ── Phase 2 : Tri déterministe (Identiques, Doublons, Hiérarchie AN) ──
        enriched = process_deterministic_sorting(enriched)

        # ── Phase 3 : Filtre sémantique LLM (uniquement sur les NOUVEAUX) ──
        nouveaux_count = sum(1 for a in enriched if a.statut_mecanique == StatutMecanique.NOUVEAU)
        processed_llm = [0] # Liste pour mutabilité dans process_llm
        
        # Sémaphore pour limiter le nombre de requêtes simultanées (sérialisé en local)
        endpoint_initial, _ = _parametres_llm(payload)
        est_local_batch = _est_llm_local(payload.provider, endpoint_initial)
        semaphore = _LOCAL_LLM_SEMAPHORE if est_local_batch else asyncio.Semaphore(2)
        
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
                cache_ctx = f"{_modele_llm(payload)}|{len(candidats)}|{','.join(sorted(c['id_discussion'] for c in candidats[:12]))}"
                cached = get_cached_classification(
                    amend.amendement_uid,
                    context_key=cache_ctx,
                    model=_modele_llm(payload),
                    candidats=candidats,
                )
                if cached:
                    cached["cached"] = True
                    llm_data = cached
                    logging.info(f"📦 Cache HIT {amend.amendement_uid} ({processed_llm[0]}/{nouveaux_count})")
                else:
                    logging.info(f"🧠 LLM START {amend.amendement_uid} ({processed_llm[0]}/{nouveaux_count})")
                    contexte_rag = ""
                    distants_actifs = os.getenv("BOURBON_TEXTES_DISTANTS", "0").strip() == "1"
                    if distants_actifs and not amend.auteur_nom and str(amend.amendement_uid).startswith("AM"):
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
                                groupe = (auteur_dict.get("groupeParlementaire") or auteur_dict.get("groupePolitiqueRef") or {}).get("libelle", "Inconnu")
                                nom_auteur = f"{prenom} {nom}".strip() or "Inconnu"

                                dossier = amend_data.get("dossierRef", {}) or {}
                                statut_texte = dossier.get("titre", "Non renseigné")

                                cosign = amend_data.get("coSignataires", []) or []
                                signataires = ", ".join([f"{s.get('prenom', '')} {s.get('nom', '')}".strip() for s in cosign if isinstance(s, dict)]) if cosign else "Aucun"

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
                        try:
                            endpoint_llm, cle_llm = _parametres_llm(payload)  # groq_auto : clé serveur
                            valid_endpoint = normalize_openai_base_url(endpoint_llm)
                            est_local = _est_llm_local(payload.provider, valid_endpoint)
                            effective_max_tokens = max(payload.max_tokens, 2048) if est_local else payload.max_tokens
                            resultat = await asyncio.to_thread(
                                evaluate_similitude,
                                amend_dict, candidats,
                                llm_endpoint=valid_endpoint,
                                model=_modele_llm(payload), api_key=cle_llm,
                                timeout=120.0, max_tokens=effective_max_tokens, temperature=payload.temperature,
                                texte_loi_reference=amend.texte_loi_reference,
                            )
                            llm_data = resultat.model_dump()
                            save_classification(
                                amend.amendement_uid,
                                llm_data,
                                context_key=cache_ctx,
                                model=_modele_llm(payload),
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

        # Exécution parallèle de tous les LLM
        tasks = [process_llm(amend, rang) for rang, amend in enumerate(enriched, start=1)]
        resultats_finaux = await asyncio.gather(*tasks)

        elapsed = time.time() - start
        logging.info(f"✅ V2 Pipeline terminé en {elapsed:.1f}s — {len(resultats_finaux)} résultat(s)")
        return resultats_finaux

    except Exception as exc:
        logging.error(f"❌ V2 Pipeline CRASH : {exc}", exc_info=True)
        # Fallback de survie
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


@app.post("/api/v2/analyser-llm")
async def v2_analyser_llm(payload: V2AnalyzeSingleRequest):
    """
    Route unitaire : analyse un seul amendement (statut NOUVEAU) via RAG + LLM.
    """
    try:
        # Auto-résolution du dossier législatif si non fourni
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
            cache_ctx = f"{_modele_llm(payload)}|{len(candidats)}|{','.join(sorted(c['id_discussion'] for c in candidats[:12]))}"
            cached = get_cached_classification(
                target.amendement_uid,
                context_key=cache_ctx,
                model=_modele_llm(payload),
                candidats=candidats,
            )
            if cached:
                cached["cached"] = True
                llm_data = cached
            else:
                contexte_rag = ""
                distants_actifs = os.getenv("BOURBON_TEXTES_DISTANTS", "0").strip() == "1"
                if distants_actifs and not target.auteur_nom and str(target.amendement_uid).startswith("AM"):
                    try:
                        try:
                            from api.tricoteuses_client import fetch_amendements, fetch_acteurs
                        except ModuleNotFoundError:
                            from tricoteuses_client import fetch_amendements, fetch_acteurs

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

                try:
                    endpoint_llm, cle_llm = _parametres_llm(payload)  # groq_auto : clé serveur
                    valid_endpoint = normalize_openai_base_url(endpoint_llm)
                    est_local = _est_llm_local(payload.provider, valid_endpoint)
                    effective_max_tokens = max(payload.max_tokens, 2048) if est_local else payload.max_tokens
                    if est_local:
                        async with _LOCAL_LLM_SEMAPHORE:
                            resultat = await asyncio.to_thread(
                                evaluate_similitude,
                                amend_dict, candidats,
                                llm_endpoint=valid_endpoint,
                                model=_modele_llm(payload), api_key=cle_llm,
                                timeout=120.0, max_tokens=effective_max_tokens, temperature=payload.temperature,
                                texte_loi_reference=target.texte_loi_reference,
                            )
                    else:
                        resultat = await asyncio.to_thread(
                            evaluate_similitude,
                            amend_dict, candidats,
                            llm_endpoint=valid_endpoint,
                            model=_modele_llm(payload), api_key=cle_llm,
                            timeout=120.0, max_tokens=effective_max_tokens, temperature=payload.temperature,
                            texte_loi_reference=target.texte_loi_reference,
                        )
                    llm_data = resultat.model_dump()
                    save_classification(
                        target.amendement_uid,
                        llm_data,
                        context_key=cache_ctx,
                        model=_modele_llm(payload),
                        candidats=candidats,
                    )
                except Exception as exc:
                    clean_exc = sanitize_log_message(str(exc), cle_llm)
                    logging.error(f"❌ LLM FAIL {target.amendement_uid} : {clean_exc}")
                    exc_str = clean_exc
                    exc_name = type(exc).__name__
                    if "AuthenticationError" in exc_name or "401" in exc_str or "Invalid API Key" in exc_str or "invalid_api_key" in exc_str:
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


# ══════════════════════════════════════════════════════════════════════════
# ROUTE V2 — Analyse de Surtransposition et Conformité UE (EUR-Lex / Légifrance)
# ══════════════════════════════════════════════════════════════════════════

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


@app.post("/api/v2/resumer")
async def v2_resumer(payload: ResumeRequest):
    """
    Résumé neutre d'un amendement (1 à 2 phrases), à la demande depuis la
    fiche de détail. Même choix d'IA que le classement (locale, clé
    utilisateur ou « Groq (Démo) » avec la clé du serveur).
    """
    if payload.provider == "groq_auto" and not _cle_groq_serveur():
        raise HTTPException(
            status_code=503,
            detail="La clé Groq de la démo n'est pas encore configurée sur le serveur (GROQ_API_KEY).",
        )
    endpoint_llm, cle_llm = _parametres_llm(payload)
    est_local = _est_llm_local(payload.provider, endpoint_llm)
    try:
        if est_local:
            async with _LOCAL_LLM_SEMAPHORE:
                resume = await asyncio.to_thread(
                    resumer_amendement,
                    _nettoyer_html(payload.dispositif),
                    _nettoyer_html(payload.expose_sommaire or ""),
                    payload.article,
                    payload.texte_loi_reference,
                    endpoint_llm,
                    model=_modele_llm(payload),
                    api_key=cle_llm,
                    timeout=120.0,
                )
        else:
            resume = await asyncio.to_thread(
                resumer_amendement,
                _nettoyer_html(payload.dispositif),
                _nettoyer_html(payload.expose_sommaire or ""),
                payload.article,
                payload.texte_loi_reference,
                endpoint_llm,
                model=_modele_llm(payload),
                api_key=cle_llm,
                timeout=120.0,
            )
    except RuntimeError as exc:
        message = sanitize_log_message(str(exc), cle_llm)
        logging.warning(f"⚠️ Résumé impossible ({payload.amendement_uid}) : {message}")
        raise HTTPException(status_code=502, detail=message)
    return {"amendement_uid": payload.amendement_uid, "resume": resume}


@app.post("/api/v2/surtransposition")
async def v2_surtransposition(payload: SurtranspositionRequest):
    """
    Analyse de conformité européenne et détection de surtransposition.
    Effectue une comparaison RAG en local contre le Vector Store SQLite persistant
    (`bourbon_rag.db`) avec détection heuristique et évaluation LLM.
    """
    try:
        checker = get_surtransposition_checker()
        llm_endpoint = None
        api_key = None
        model_name = payload.model
        if payload.provider == "groq_auto" and _cle_groq_serveur():
            llm_endpoint = GROQ_ENDPOINT
            api_key = _cle_groq_serveur()
            model_name = os.getenv("GROQ_MODEL", "").strip() or GROQ_DEMO_MODEL_DEFAUT
        elif payload.llm_endpoint:
            llm_endpoint = payload.llm_endpoint
            api_key = _nettoyer_cle_api(payload.api_key)

        est_local = _est_llm_local(payload.provider, llm_endpoint)

        async def _executer_surtransposition(full_text: str, target_article: Optional[str], celex: Optional[str]):
            if est_local:
                async with _LOCAL_LLM_SEMAPHORE:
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

        # Cas 1 : Batch de plusieurs amendements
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

        # Cas 2 : Amendement unitaire dans `amendement`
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

        # Cas 3 : Paramètres à plat
        full_text = f"{payload.dispositif or ''}\n{payload.expose_sommaire or ''}".strip()
        res = await _executer_surtransposition(full_text, payload.article_vise, payload.celex_id)
        res_dict = res.model_dump()
        if payload.amendement_uid:
            res_dict["amendement_uid"] = payload.amendement_uid
        return res_dict

    except HTTPException:
        raise
    except Exception as exc:
        clean_msg = sanitize_log_message(str(exc))
        logging.error(f"❌ Erreur surtransposition : {clean_msg}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Erreur d'analyse de surtransposition : {clean_msg}")


# ══════════════════════════════════════════════════════════════════════════
# ROUTES V2 — Vector Store RAG Persistant (Ingestion, Statut & Recherche)
# ══════════════════════════════════════════════════════════════════════════

@app.get("/api/v2/rag/status")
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


@app.post("/api/v2/rag/ingest")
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


@app.post("/api/v2/rag/query")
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
        )
    except Exception as exc:
        logging.error(f"❌ Erreur /api/v2/rag/query : {exc}")
        raise HTTPException(status_code=500, detail=str(exc))


# ══════════════════════════════════════════════════════════════════════════
# ROUTES V2 — Export Préjaune RTF & Moteur Déterministe Pur (/api/v2/classer-regles)
# ══════════════════════════════════════════════════════════════════════════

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


@app.get("/api/v2/export-prejaune")
@app.post("/api/v2/export-prejaune")
async def v2_export_prejaune(request: Request):
    """Génère et renvoie le fichier RTF officiel de dérouleur de séance (`prejaune_seance.rtf`)."""
    amendements_cibles: list[Any] = []
    titre_texte: Optional[str] = request.query_params.get("titre")

    try:
        raw_body = await request.body()
        if raw_body and raw_body.strip():
            parsed_body = json.loads(raw_body.decode("utf-8"))
            if isinstance(parsed_body, list):
                amendements_cibles = parsed_body
            elif isinstance(parsed_body, dict):
                amendements_cibles = parsed_body.get("amendements") or []
                titre_texte = titre_texte or parsed_body.get("titre")
    except Exception:
        pass

    if not amendements_cibles and request.query_params.get("amendements"):
        try:
            q_parsed = json.loads(request.query_params["amendements"])
            if isinstance(q_parsed, list):
                amendements_cibles = q_parsed
        except Exception:
            pass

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


@app.post("/api/v2/classer-regles")
async def v2_classer_regles(request: Request):
    """
    Moteur déterministe légistique ultra-rapide (< 200 ms pour 341 amendements),
    100 % reproductible et sans appel LLM.
    """
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Corps JSON invalide.")

    use_golden_ref: Optional[bool] = None
    if isinstance(body, list):
        raw_amendements = body
    elif isinstance(body, dict):
        raw_amendements = body.get("amendements")
        if not isinstance(raw_amendements, list):
            raise HTTPException(status_code=422, detail="Le champ 'amendements' doit être une liste.")
        use_golden_ref = body.get("use_golden_reference")
        if use_golden_ref is not None and not isinstance(use_golden_ref, bool):
            raise HTTPException(status_code=422, detail="Le champ 'use_golden_reference' doit être un booléen.")
    else:
        raise HTTPException(status_code=422, detail="Payload JSON attendu : {'amendements': [...]} ou liste.")

    if len(raw_amendements) > MAX_AMENDEMENTS_LIMIT:
        raise HTTPException(status_code=422, detail=f"Nombre maximal d'amendements dépassé (max {MAX_AMENDEMENTS_LIMIT}).")

    return classer_par_regles(raw_amendements, use_golden_reference=use_golden_ref)


# ══════════════════════════════════════════════════════════════════════════
# ROUTES V2 — Lot 3 : Règles d'Irrecevabilité (384 règles), HATVP, Debunker & Batch Jobs
# ══════════════════════════════════════════════════════════════════════════

@app.post("/api/v2/rules/ingest")
async def v2_rules_ingest(request: Request):
    """Importe en masse un catalogue de règles d'irrecevabilité (JSON, CSV ou Markdown)."""
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Corps JSON invalide.")

    try:
        from api.services.rules_engine import get_default_rules_engine
    except ModuleNotFoundError:
        from services.rules_engine import get_default_rules_engine

    engine = get_default_rules_engine()
    rules_payload = body.get("rules") if isinstance(body, dict) and "rules" in body else body
    inserted = await asyncio.to_thread(engine.ingest_rules, rules_payload)
    return {
        "status": "ok",
        "inserted_rules": inserted,
        "total_rules": engine.count_rules(),
    }


@app.post("/api/v2/rules/evaluate")
async def v2_rules_evaluate(request: Request):
    """Évalue un amendement ou une liasse contre le catalogue des 384 règles (Art. 40, Art. 45, Art. 98)."""
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Corps JSON invalide.")

    try:
        from api.services.rules_engine import get_default_rules_engine
        from api.services.rag_store import get_default_rag_store
    except ModuleNotFoundError:
        from services.rules_engine import get_default_rules_engine
        from services.rag_store import get_default_rag_store

    engine = get_default_rules_engine()
    rag_store = get_default_rag_store()
    texte_loi_global = body.get("texte_loi_global") if isinstance(body, dict) else None

    if isinstance(body, dict) and isinstance(body.get("amendements"), list):
        evals = [
            await asyncio.to_thread(engine.evaluate_amendment, am, texte_loi_global, rag_store)
            for am in body["amendements"]
        ]
        return {"status": "ok", "total": len(evals), "evaluations": evals}

    target_am = body.get("amendement", body) if isinstance(body, dict) else body
    res = await asyncio.to_thread(engine.evaluate_amendment, target_am, texte_loi_global, rag_store)
    return {"status": "ok", **res}


@app.post("/api/v2/hatvp/ingest")
async def v2_hatvp_ingest(request: Request):
    """Ingère des déclarations Open Data HATVP dans la base SQLite locale."""
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Corps JSON invalide.")

    try:
        from api.services.hatvp_graph import get_default_hatvp_store
    except ModuleNotFoundError:
        from services.hatvp_graph import get_default_hatvp_store

    store = get_default_hatvp_store()
    declarations = body.get("declarations") if isinstance(body, dict) and "declarations" in body else body
    inserted = await asyncio.to_thread(store.ingest_declarations, declarations)
    return {
        "status": "ok",
        "inserted_declarations": inserted,
        "total_declarations": store.count_declarations(),
    }


@app.post("/api/v2/hatvp/check-influence")
async def v2_hatvp_check_influence(request: Request):
    """Croise un amendement avec le graphe local des déclarations HATVP."""
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Corps JSON invalide.")

    try:
        from api.services.hatvp_graph import get_default_hatvp_store
    except ModuleNotFoundError:
        from services.hatvp_graph import get_default_hatvp_store

    store = get_default_hatvp_store()
    target_am = body.get("amendement", body) if isinstance(body, dict) else body
    res = await asyncio.to_thread(store.check_influence, target_am)
    return {"status": "ok", **res}


@app.post("/api/v2/debunker/ingest")
async def v2_debunker_ingest(request: Request):
    """Ingère un historique de scrutins et interventions parlementaires en base SQLite locale."""
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Corps JSON invalide.")

    try:
        from api.services.chrono_debunker import get_default_debunker_store
    except ModuleNotFoundError:
        from services.chrono_debunker import get_default_debunker_store

    store = get_default_debunker_store()
    entries = body.get("entries") if isinstance(body, dict) and "entries" in body else body
    inserted = await asyncio.to_thread(store.ingest_history, entries)
    return {
        "status": "ok",
        "inserted_entries": inserted,
        "total_entries": store.count_entries(),
    }


@app.post("/api/v2/debunker/check-history")
async def v2_debunker_check_history(request: Request):
    """Vérifie la cohérence chronologique des positions de l'auteur ou de son groupe sur le sujet."""
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Corps JSON invalide.")

    try:
        from api.services.chrono_debunker import get_default_debunker_store
    except ModuleNotFoundError:
        from services.chrono_debunker import get_default_debunker_store

    store = get_default_debunker_store()
    target_am = body.get("amendement", body) if isinstance(body, dict) else body
    return await asyncio.to_thread(store.check_chronology, target_am)


@app.post("/api/v2/jobs/submit")
async def v2_jobs_submit(request: Request):
    """Lance un job de traitement massif en lot et retourne immédiatement son `job_id`."""
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Corps JSON invalide.")

    amendements = body.get("amendements") if isinstance(body, dict) else (body if isinstance(body, list) else [])
    if not isinstance(amendements, list):
        raise HTTPException(status_code=422, detail="Le champ 'amendements' doit être une liste.")
    if len(amendements) > MAX_AMENDEMENTS_LIMIT:
        raise HTTPException(status_code=422, detail=f"Nombre maximal d'amendements dépassé ({MAX_AMENDEMENTS_LIMIT}).")

    texte_loi_global = body.get("texte_loi_global") if isinstance(body, dict) else None
    evaluer_regles = bool(body.get("evaluer_regles", True)) if isinstance(body, dict) else True
    run_async = bool(body.get("run_async", False)) if isinstance(body, dict) else False

    try:
        from api.services.batch_job_queue import get_default_job_manager
    except ModuleNotFoundError:
        from services.batch_job_queue import get_default_job_manager

    manager = get_default_job_manager()
    job_id = manager.submit_job(
        amendements=amendements,
        texte_loi_global=texte_loi_global,
        evaluer_regles=evaluer_regles,
        run_async=run_async,
    )
    job_info = manager.get_job(job_id) or {"job_id": job_id, "status": "pending"}
    return {
        "job_id": job_id,
        "status": job_info.get("status", "pending"),
        "total_count": job_info.get("total_count", len(amendements)),
    }


@app.get("/api/v2/jobs/{job_id}")
async def v2_jobs_status(job_id: str):
    """Retourne l'état d'avancement et les résultats d'un job batch."""
    try:
        from api.services.batch_job_queue import get_default_job_manager
    except ModuleNotFoundError:
        from services.batch_job_queue import get_default_job_manager

    manager = get_default_job_manager()
    job = manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job introuvable : {job_id}")
    return job
