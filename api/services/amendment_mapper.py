"""
api/services/amendment_mapper.py — Normalisation, enrichissement et mapping front-end
======================================================================================
Extrait de `api/index.py` pour isoler la transformation des amendements AN/JSON :
  - `normaliser_amendement` / `_enrichir_a_import` : import & assainissement initial
  - `_build_enriched` : conversion vers le modèle canonique `EnrichedAmendment`
  - `_to_frontend` : mapping snake_case -> camelCase consommé par React (avec filtrage C-03)
  - `_inject_textes_reference` : association avec les articles du texte initial
"""

from __future__ import annotations

import html
import json
import logging
import re
import traceback
from typing import Any, Optional

try:
    from api.deterministic_engine import detect_gage_financier
    from api.legal_chapeau_parser import auditer_recevabilite_art40, calculer_priorite_derouleur, parse_chapeau
    from api.legal_helpers import (
        calculate_priorite_appel,
        clean_html_text,
        extract_dispositif_raw,
        extract_expose_sommaire,
        format_article_title,
        strip_html_for_display,
    )
    from api.schemas import EnrichedAmendment, StatutMecanique
    from api.textes_resolver import match_article_reference
except ModuleNotFoundError:
    from deterministic_engine import detect_gage_financier
    from legal_chapeau_parser import auditer_recevabilite_art40, calculer_priorite_derouleur, parse_chapeau
    from legal_helpers import (
        calculate_priorite_appel,
        clean_html_text,
        extract_dispositif_raw,
        extract_expose_sommaire,
        format_article_title,
        strip_html_for_display,
    )
    from schemas import EnrichedAmendment, StatutMecanique
    try:
        from textes_resolver import match_article_reference
    except Exception:
        def match_article_reference(d, a):
            return None

try:
    from api.deputes_resolver import MAPPING_ORGANES_XVII, get_depute_info, resolve_signataires
except ModuleNotFoundError:
    try:
        from deputes_resolver import MAPPING_ORGANES_XVII, get_depute_info, resolve_signataires
    except Exception:
        def resolve_signataires(x):
            return {"auteurs_formatte": str(x) if x else "", "groupe_principal": "", "est_rapporteur": False}

        MAPPING_ORGANES_XVII = {}

        def get_depute_info(x):
            return None

try:
    from api.commissions_resolver import resoudre_commission_et_mots_cles
except ModuleNotFoundError:
    try:
        from commissions_resolver import resoudre_commission_et_mots_cles
    except Exception:
        def resoudre_commission_et_mots_cles(a):
            return {
                "commission_ref": "",
                "commission_libelle": "",
                "commission_abrege": "",
                "commission_mots_cles": [],
                "commission_hors_champ": False,
            }


WHITELIST_RAW_KEYS = frozenset({
    "rapporteur", "sort", "dateDepot", "date_depot", "dateSort", "statut", "signataires",
    "coSignataires", "texte", "numOrdre", "dossierRef", "triAmendement", "identification",
    "pointeurFragmentTexte", "discussionIdentique", "idDiscussionIdentique", "estIdentique",
    "amendementParentRef", "cycleDeVie", "corps", "texteLegislatifRef", "commissionFondRef",
})


def _nettoyer_html(texte: Any) -> str:
    """Retire le balisage HTML du texte destiné à l'affichage."""
    return strip_html_for_display(texte)


def _enrichir_a_import(resultat: dict, source: dict, signataires=None) -> dict:
    """
    Ajoute groupe politique, commission, détection gage et assainissement DÈS L'IMPORT.
    """
    try:
        for champ in ("dispositif", "texte", "expose_sommaire", "exposeSommaire"):
            if resultat.get(champ):
                resultat[champ] = strip_html_for_display(resultat[champ])

        disp_texte = resultat.get("dispositif", "") or source.get("dispositif", "")
        audit_40 = auditer_recevabilite_art40(disp_texte, source)
        resultat["alerte_recevabilite_art40"] = bool(audit_40["alerte_recevabilite_art40"])
        resultat["motif_art40"] = audit_40["motif_art40"]
        resultat["gage_detecte"] = audit_40["gage_detecte"]
        resultat["est_gage"] = bool(audit_40["gage_detecte"]) or detect_gage_financier(
            disp_texte,
            source,
        )

        chapeau_info = parse_chapeau(disp_texte)
        resultat["verbe_action"] = chapeau_info.verbe_action or None
        resultat["cible_type"] = chapeau_info.cible_type or None
        resultat["alinea_num"] = chapeau_info.alinea_num
        resultat["rang_phrase"] = chapeau_info.rang_phrase
        resultat["occurrence_mots"] = chapeau_info.occurrence_mots
        resultat["priorite_derouleur"] = calculer_priorite_derouleur(resultat)[0]
        resultat["alerte_non_normatif"] = bool(chapeau_info.alerte_non_normatif)
        resultat["motif_non_normatif"] = chapeau_info.motif_non_normatif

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
    """Normalise un amendement brut (format AN Tricoteuses ou déjà plat) en dictionnaire enrichi."""
    try:
        if not isinstance(data, dict):
            logging.warning(f"normaliser_amendement: entrée non-dict ignorée (type={type(data).__name__})")
            return {
                "id": f"amdt-{index}", "numero": "Inconnu", "article": "",
                "auteurs": [], "point_impact": {"type": ""}, "dispositif": "",
                "texte": "", "auteur": "",
            }

        am = data.get("amendement", data)

        if "identification" in am or "uid" in am or "pointeurFragmentTexte" in am:
            def safe_str(val, default=""):
                if isinstance(val, dict):
                    if "@xmlns" in val or "@xmlns:xsi" in val or "@xsi:nil" in val:
                        return default
                    return json.dumps(val, ensure_ascii=False)
                if isinstance(val, list):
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
            for raw_key in (
                "identification", "pointeurFragmentTexte", "signataires",
                "discussionIdentique", "idDiscussionIdentique", "estIdentique",
                "amendementParentRef", "cycleDeVie", "sort", "texteLegislatifRef",
                "dossier_ref", "dossier_titre", "title",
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

            if am.get("commissionFondRef"):
                resultat["commissionFondRef"] = am["commissionFondRef"]

            cycle = am.get("cycleDeVie") if isinstance(am.get("cycleDeVie"), dict) else {}
            date_depot = am.get("dateDepot") or am.get("date_depot") or cycle.get("dateDepot")
            if isinstance(date_depot, str) and date_depot:
                resultat["dateDepot"] = date_depot
                resultat["date_depot"] = date_depot
            return _enrichir_a_import(resultat, am, signataires)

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
        logging.error(f"Erreur de normalisation sur l'amendement {index}: {e}\n{traceback.format_exc()}")
        return {
            "id": f"amdt-err-{index}", "numero": "Erreur", "article": "",
            "auteurs": [], "point_impact": {"type": ""}, "dispositif": "",
            "texte": "", "auteur": "",
        }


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
    Résout la commission saisie et corrèle son périmètre thématique au texte
    sans jamais faire échouer la construction de l'amendement.
    """
    try:
        source = dict(am)
        source.setdefault("dispositif", dispositif or "")
        source.setdefault("exposeSommaire", expose or "")
        return resoudre_commission_et_mots_cles(source)
    except Exception as exc:  # noqa: BLE001
        logging.warning(f"⚠️ Résolution commission ignorée ({exc}).")
        return {
            "commission_ref": "",
            "commission_libelle": "",
            "commission_abrege": "",
            "commission_mots_cles": [],
            "commission_hors_champ": False,
        }


def _build_enriched(raw: dict, index: int) -> EnrichedAmendment:
    """
    Convertit un amendement brut (format AN / normalisé) en EnrichedAmendment Pydantic.
    Tolère les données manquantes grâce aux valeurs par défaut du schéma.
    """
    am = raw.get("amendement", raw)

    uid = am.get("uid") or am.get("id") or raw.get("id") or f"amdt-{index}"
    numero = str(am.get("identification", {}).get("numeroLong", "") or am.get("numero", "") or raw.get("numero", ""))

    dispositif_raw = extract_dispositif_raw(am) or extract_dispositif_raw(raw) or am.get("texte", "") or raw.get("texte", "")
    expose = extract_expose_sommaire(am) or extract_expose_sommaire(raw)

    division = am.get("pointeurFragmentTexte", {}).get("division", {})
    raw_article = division.get("articleDesignationCourte", "") or division.get("titre", "") or am.get("article", "") or raw.get("article", "")
    article = format_article_title(raw_article)

    signataires = am.get("signataires", {}) or raw.get("signataires", {})
    auteur_block = signataires.get("auteur", {}) if isinstance(signataires, dict) else {}
    auteur_ref = auteur_block.get("acteurRef", "") if isinstance(auteur_block, dict) else (am.get("auteur_ref") or "")
    groupe_ref = (
        auteur_block.get("groupePolitiqueRef", "") if isinstance(auteur_block, dict) else ""
    ) or am.get("groupePolitiqueRef", "") or raw.get("groupRef", "") or ""

    groupe_nom = ""
    if groupe_ref and str(groupe_ref) in MAPPING_ORGANES_XVII:
        groupe_nom = MAPPING_ORGANES_XVII[str(groupe_ref)]

    groupe_explicite = (
        am.get("groupe_politique", "") or raw.get("groupe_politique", "") or raw.get("groupe", "") or ""
    )
    if not groupe_nom and not groupe_explicite:
        try:
            source_signataires = signataires or auteur_ref or am.get("auteurs") or raw.get("auteurs")
            if source_signataires:
                resolu = resolve_signataires(source_signataires)
                groupe_nom = resolu.get("groupe_principal", "") or ""
                if groupe_nom and not groupe_ref and auteur_ref:
                    fiche = get_depute_info(str(auteur_ref)) or {}
                    groupe_ref = fiche.get("organeRef", "") or groupe_ref
        except Exception as exc:  # noqa: BLE001
            logging.debug(f"Résolution groupe politique ignorée : {exc}")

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

    est_identique = bool(am.get("discussionIdentique") or am.get("estIdentique") or am.get("est_identique_officiel"))
    id_discussion = am.get("idDiscussionIdentique") or am.get("id_discussion_identique")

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
        **_resoudre_commission(am, dispositif_raw, expose),
        raw_dict=raw,
    )


def _to_frontend(amend: EnrichedAmendment, llm_result: Optional[dict] = None) -> dict:
    """
    Data Mapper : convertit l'objet Pydantic snake_case en dict camelCase
    consommable directement par les composants React.
    """
    base = {
        "uid": amend.amendement_uid,
        "id": amend.amendement_uid,
        "numero": amend.numero_long,
        "article": amend.article_vise,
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
        "groupRef": amend.groupe_politique_ref,
        "groupe_politique": amend.groupe_politique,
        "groupe": amend.groupe_politique,
        "est_rapporteur": getattr(amend, "est_rapporteur", False),
        "est_gouvernement": getattr(amend, "est_gouvernement", False),
        "role": getattr(amend, "role", "Gouvernement" if getattr(amend, "est_gouvernement", False) else ("Rapporteur" if getattr(amend, "est_rapporteur", False) else "Député")),
        "texte_loi_reference": amend.texte_loi_reference,
        "dossier_ref": amend.dossier_ref,
        "title": amend.dossier_titre,
        "commission_ref": amend.commission_ref,
        "commission": amend.commission_abrege or amend.commission_libelle,
        "commission_libelle": amend.commission_libelle,
        "commission_mots_cles": amend.commission_mots_cles,
        "commission_hors_champ": amend.commission_hors_champ,
        "isIdentical": amend.est_identique_officiel,
        "discussionId": amend.id_discussion_identique,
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
        "dispositif": strip_html_for_display(amend.dispositif_raw or amend.dispositif_clean),
        "dispositif_clean": amend.dispositif_clean,
        "texte": strip_html_for_display(amend.dispositif_raw or amend.dispositif_clean),
        "expose_sommaire": strip_html_for_display(amend.expose_sommaire),
        "point_impact": {"type": amend.point_impact or ""},
        "statut_mecanique": amend.statut_mecanique,
        "justification_mecanique": amend.justification_mecanique,
        "groupe_identique_id": amend.groupe_identique_id,
        "priorite_appel": getattr(amend, "priorite_appel", 5) or 5,
        "libelle_appel": getattr(amend, "libelle_appel", ""),
        "parent_suppression_id": getattr(amend, "parent_suppression_id", None),
        "parent_suppression_numero": getattr(amend, "parent_suppression_numero", None),
        "tombe_si_adoption": getattr(amend, "tombe_si_adoption", False),
        "tombe_si_adoption_de": getattr(amend, "tombe_si_adoption_de", []),
        "alerte_tombant": getattr(amend, "alerte_tombant", None),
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

    if llm_result:
        statut_llm = llm_result.get("statut", "NOUVEAU")
        if statut_llm == "NOUVEAU":
            statut_llm = "Isolé"

        if statut_llm == "Discussion commune":
            couleur = "orange"
        elif statut_llm == "Similaire":
            couleur = "vert"
        else:
            couleur = "gris"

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

    if not base.get("resultat_ia") and amend.statut_mecanique != StatutMecanique.NOUVEAU:
        groupe_obj = None
        if amend.statut_mecanique == StatutMecanique.ISOLE_MECANIQUE:
            statut_display = "Isolé"
            couleur = "gris"
            intention = f"Détecté mécaniquement : {amend.justification_mecanique}"
            politique = "Amendement sans concurrence sur sa zone d'impact (isolé d'office sans LLM)."
            confiance = 1.0
        elif amend.statut_mecanique == StatutMecanique.DOUBLON_MECANIQUE:
            statut_display = "Doublon"
            couleur = amend.alerte_couleur or "orange"
            intention = f"Détecté mécaniquement : {amend.justification_mecanique}"
            politique = "Classification déterministe (100 % fiable, sans IA)."
            confiance = 1.0
        elif amend.statut_mecanique == StatutMecanique.SEANCE_PLENIERE:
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
            statut_display = "Identique"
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

    base["_skipLLM"] = bool(amend.skip_llm or amend.statut_mecanique != StatutMecanique.NOUVEAU)
    base["skip_llm"] = base["_skipLLM"]
    base["cluster_id"] = amend.cluster_id

    filtered_raw = {}
    if amend.raw_dict and isinstance(amend.raw_dict, dict):
        for k, v in amend.raw_dict.items():
            if not k.startswith("_") and (k in WHITELIST_RAW_KEYS or k in base):
                filtered_raw[k] = v

    filtered_raw.update(base)
    return {k: v for k, v in filtered_raw.items() if not k.startswith("_") or k == "_skipLLM"}
