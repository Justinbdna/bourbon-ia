"""Ingestion, résolution `dossierRef` canonique et labellisation Open Data AN (V3).

Conçu 100 % en Python pur (CPU/local) pour traiter des répertoires JSON,
archives `.zip` et fichiers `.jsonl` issus des dumps Open Data de l'Assemblée
nationale (16e et 17e législatures), sans dépendance ML lourde.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import unicodedata
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional, Sequence, Union

from ml.schema import (
    LABEL_SOURCE_EXCLUDED_CENSURE,
    LABEL_SOURCE_EXCLUDED_EMPTY,
    LABEL_SOURCE_EXCLUDED_GOUV,
    LABEL_SOURCE_EXCLUDED_RETRAIT,
    LABEL_SOURCE_NONE,
    LABEL_SOURCE_OFFICIAL_AN,
    AmendementRecord,
    AuditCensureReport,
    DossierInfo,
    TexteInfo,
)

SourceLike = Union[str, Path]

DOSSIER_REF_RE = re.compile(r"^DLR5L\d{2}N\d+$")
_LEGISLATURE_RE = re.compile(r"L(\d{2})")
_ORGANE_UID_RE = re.compile(r"PO\d+")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)
_WS_RE = re.compile(r"\s+")

_ART40_PATTERNS = (
    "art. 40",
    "article 40",
    "art 40",
    "irr40",
    "irrecevabilite financiere",
    "irrecevable au titre de l'article 40",
    "irrecevable (art. 40",
    "charge publique",
)

_ART45_PATTERNS = (
    "art. 45",
    "article 45",
    "art 45",
    "irr45",
    "art. 98",
    "article 98",
    "art 98",
    "cavalier legislatif",
    "cavalier",
    "entonnoir",
    "sans lien, meme indirect",
    "sans lien meme indirect",
    "depourvu de lien",
)

_IRRECEVABLE_KEYWORDS = (
    "irrecevable",
    "irrecevabilite",
    "irr40",
    "irr45",
    "non recevable",
)

_RETRAIT_KEYWORDS = (
    "retire",
    "retrait",
)

_EXAMINED_NEGATIVE_KEYWORDS = (
    "adopte",
    "rejete",
    "tombe",
    "discute",
    "non soutenu",
    "en discussion",
    "sorti",
    "examine",
)

_TEXTE_REF_KEYS = (
    "texteAssocieRef",
    "texteAssocie",
    "texteAdopteRef",
    "texteAdopte",
    "texteLegislatifRef",
    "texteInitRef",
)

_MIN_DISPOSITIF_LEN = 10


def clean_html_text(raw: Any) -> str:
    """Nettoie un fragment HTML Open Data AN sans tronquer son contenu."""
    if not raw:
        return ""
    text = str(raw)
    text = _HTML_TAG_RE.sub(" ", text)
    text = html.unescape(text)
    text = unicodedata.normalize("NFC", text)
    return _WS_RE.sub(" ", text).strip()


def normalize_for_hash(text: str) -> str:
    """Normalisation canonique pour empreinte SHA-256 et déduplication."""
    if not text:
        return ""
    norm = unicodedata.normalize("NFC", text).lower()
    norm = _PUNCT_RE.sub(" ", norm)
    return _WS_RE.sub(" ", norm).strip()


def _fold_ascii(text: str) -> str:
    if not text:
        return ""
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch)).lower()


def compute_text_sha256(dispositif_clean: str, expose_clean: str = "") -> str:
    """Empreinte SHA-256 sur `dispositif_clean + expose_clean` normalisés."""
    payload = f"{normalize_for_hash(dispositif_clean)}||{normalize_for_hash(expose_clean)}"
    if payload == "||":
        return ""
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def is_valid_dossier_ref(ref: str) -> bool:
    """Vérifie qu'un identifiant est un vrai `dossierRef` canonique (`DLR5L...`)."""
    return bool(ref and DOSSIER_REF_RE.match(ref.strip()))


def _extract_legislature(*refs: str) -> Optional[int]:
    for ref in refs:
        if not ref:
            continue
        m = _LEGISLATURE_RE.search(ref)
        if m:
            try:
                return int(m.group(1))
            except ValueError:
                continue
    return None


def _extract_code_libelle(value: Any) -> tuple[str, str]:
    """Gère les champs AN pouvant être un dict `{code, libelle}`, une str ou None."""
    if isinstance(value, dict):
        code = str(value.get("code") or value.get("codeSort") or "").strip()
        libelle = str(value.get("libelle") or value.get("libelleSort") or value.get("mention") or "").strip()
        return code, libelle
    if isinstance(value, str):
        text = value.strip()
        return text, text
    return "", ""


def _parse_optional_bool(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "1", "oui", "yes"):
            return True
        if low in ("false", "0", "non", "no"):
            return False
    return None


def _extract_date_ymd(value: Any) -> str:
    if not value:
        return ""
    s = str(value).strip()
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    return ""


def _iter_json_objects(source: SourceLike) -> Iterator[Any]:
    """Itère sur les objets JSON contenus dans un fichier, dossier récursif ou archive `.zip`."""
    path = Path(source)
    if not path.exists():
        raise FileNotFoundError(f"Source introuvable : {path}")

    if path.is_dir():
        for child in sorted(path.rglob("*")):
            if not child.is_file():
                continue
            suffix = child.suffix.lower()
            if suffix in (".json", ".jsonl", ".zip"):
                yield from _iter_json_objects(child)
        return

    suffix = path.suffix.lower()
    if suffix == ".zip":
        with zipfile.ZipFile(path, "r") as zf:
            for member in sorted(zf.namelist()):
                lower = member.lower()
                if member.endswith("/") or not (lower.endswith(".json") or lower.endswith(".jsonl")):
                    continue
                with zf.open(member, "r") as fh:
                    raw_text = fh.read().decode("utf-8-sig", errors="replace")
                if lower.endswith(".jsonl"):
                    for line in raw_text.splitlines():
                        line = line.strip()
                        if line:
                            yield json.loads(line)
                else:
                    yield json.loads(raw_text)
        return

    if suffix == ".jsonl":
        with path.open("r", encoding="utf-8-sig", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    yield json.loads(line)
        return

    if suffix == ".json":
        with path.open("r", encoding="utf-8-sig", errors="replace") as fh:
            yield json.load(fh)


def _unpack_items(obj: Any, wrapper_key: str) -> Iterator[dict[str, Any]]:
    """Déballe une liste, un dict enveloppé `{wrapper_key: ...}` ou un dict brut."""
    if isinstance(obj, list):
        for item in obj:
            if isinstance(item, dict):
                if wrapper_key in item and isinstance(item[wrapper_key], dict):
                    yield item[wrapper_key]
                else:
                    yield item
        return
    if isinstance(obj, dict):
        if wrapper_key in obj and isinstance(obj[wrapper_key], dict):
            yield obj[wrapper_key]
            return
        if wrapper_key in obj and isinstance(obj[wrapper_key], list):
            for item in obj[wrapper_key]:
                if isinstance(item, dict):
                    yield item
            return
        yield obj


def _iter_actes_legislatifs(node: Any) -> Iterator[dict[str, Any]]:
    """Parcours récursif robuste de `actesLegislatifs` (dict unique ou liste)."""
    if isinstance(node, list):
        for item in node:
            yield from _iter_actes_legislatifs(item)
        return
    if not isinstance(node, dict):
        return

    yield node

    sub = node.get("actesLegislatifs")
    if isinstance(sub, dict):
        inner = sub.get("acteLegislatif")
        if inner is not None:
            yield from _iter_actes_legislatifs(inner)
        else:
            yield from _iter_actes_legislatifs(sub)
    elif isinstance(sub, list):
        yield from _iter_actes_legislatifs(sub)

    inner_direct = node.get("acteLegislatif")
    if inner_direct is not None:
        yield from _iter_actes_legislatifs(inner_direct)


def _extract_ref_values(value: Any) -> list[str]:
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    if isinstance(value, list):
        refs: list[str] = []
        for item in value:
            refs.extend(_extract_ref_values(item))
        return refs
    if isinstance(value, dict):
        for k in ("uid", "ref", "#text"):
            v = value.get(k)
            if isinstance(v, str) and v.strip():
                return [v.strip()]
    return []


def build_dossier_index(sources: Union[SourceLike, Sequence[SourceLike]]) -> dict[str, DossierInfo]:
    """Construit l'index `texteLegislatifRef -> DossierInfo(dossier_ref="DLR5L...")`."""
    source_list = [sources] if isinstance(sources, (str, Path)) else list(sources)
    index: dict[str, DossierInfo] = {}

    for src in source_list:
        for obj in _iter_json_objects(src):
            for dossier in _unpack_items(obj, "dossierParlementaire"):
                uid = str(dossier.get("uid") or "").strip()
                if not is_valid_dossier_ref(uid):
                    continue

                titre_obj = dossier.get("titreDossier")
                if isinstance(titre_obj, dict):
                    titre = str(titre_obj.get("titre") or titre_obj.get("titreChemin") or "").strip()
                else:
                    titre = str(titre_obj or dossier.get("titre") or "").strip()

                leg_raw = dossier.get("legislature")
                try:
                    legislature = int(leg_raw) if leg_raw not in (None, "") else _extract_legislature(uid)
                except (TypeError, ValueError):
                    legislature = _extract_legislature(uid)

                commission_fond = ""
                first_date = ""
                texte_refs: set[str] = set()

                for acte in _iter_actes_legislatifs(dossier.get("actesLegislatifs") or dossier):
                    if not first_date:
                        first_date = _extract_date_ymd(acte.get("dateActe") or acte.get("dateDepot"))
                    if not commission_fond:
                        organe = acte.get("organeRef")
                        code_acte = str(acte.get("codeActe") or "")
                        if isinstance(organe, str) and organe.startswith("PO") and ("COM" in code_acte or not commission_fond):
                            commission_fond = organe
                    for key in _TEXTE_REF_KEYS:
                        for ref in _extract_ref_values(acte.get(key)):
                            if not is_valid_dossier_ref(ref):
                                texte_refs.add(ref)

                # Cas plat : dossier contenant directement `texteAssocieRef` / `textesAssocies`
                for key in _TEXTE_REF_KEYS:
                    for ref in _extract_ref_values(dossier.get(key)):
                        if not is_valid_dossier_ref(ref):
                            texte_refs.add(ref)

                info = DossierInfo(
                    dossier_ref=uid,
                    titre=titre,
                    legislature=legislature,
                    commission_fond_ref=commission_fond,
                    date_depot=first_date,
                )
                for ref in texte_refs:
                    index[ref] = info

    return index


def build_textes_index(sources: Union[SourceLike, Sequence[SourceLike]]) -> dict[str, TexteInfo]:
    """Construit l'index `texteLegislatifRef -> TexteInfo(titre, extrait, dossier_ref)`."""
    source_list = [sources] if isinstance(sources, (str, Path)) else list(sources)
    index: dict[str, TexteInfo] = {}

    for src in source_list:
        for obj in _iter_json_objects(src):
            for doc in _unpack_items(obj, "document"):
                uid = str(doc.get("uid") or "").strip()
                if not uid or is_valid_dossier_ref(uid):
                    continue

                titres = doc.get("titres") if isinstance(doc.get("titres"), dict) else {}
                titre = str(
                    titres.get("titrePrincipal")
                    or titres.get("titrePrincipalCourt")
                    or doc.get("titre")
                    or ""
                ).strip()

                dossier_ref = str(doc.get("dossierRef") or "").strip()
                if not is_valid_dossier_ref(dossier_ref):
                    dossier_ref = ""

                # Extrait texte si présent dans le JSON
                extrait_raw = (
                    doc.get("exposeMotifs")
                    or doc.get("resume")
                    or doc.get("texte")
                    or ""
                )
                extrait = clean_html_text(extrait_raw)

                index[uid] = TexteInfo(
                    texte_ref=uid,
                    titre=titre,
                    extrait=extrait,
                    dossier_ref=dossier_ref,
                )

    return index


def _infer_etape_lecture(examen_ref: str, texte_ref: str) -> str:
    combined = f"{examen_ref} {texte_ref}".upper()
    if "CMP" in combined:
        return "CMP"
    if "NL" in combined or "NOUV" in combined or "ANNLEC" in combined:
        return "NOUVELLE_LECTURE"
    if "L2" in combined or "AN2" in combined:
        return "2EME_LECTURE"
    if "LUNI" in combined:
        return "LECTURE_UNIQUE"
    return "1ERE_LECTURE"


def parse_amendement_raw(
    raw: dict[str, Any],
    dossier_index: Optional[dict[str, DossierInfo]] = None,
    textes_index: Optional[dict[str, TexteInfo]] = None,
    legislature: Optional[int] = None,
) -> AmendementRecord:
    """Extrait tous les champs requis par l'Issue #34 sans tronquer les textes."""
    uid = str(raw.get("uid") or "").strip()
    texte_ref = str(raw.get("texteLegislatifRef") or "").strip()

    # Résolution canonique du dossierRef (jamais de fallback silencieux sur texteLegislatifRef).
    raw_dossier = str(raw.get("dossierRef") or "").strip()
    dossier_info = (dossier_index or {}).get(texte_ref)
    texte_info = (textes_index or {}).get(texte_ref)

    if is_valid_dossier_ref(raw_dossier):
        dossier_ref = raw_dossier
    elif dossier_info and is_valid_dossier_ref(dossier_info.dossier_ref):
        dossier_ref = dossier_info.dossier_ref
    elif texte_info and is_valid_dossier_ref(texte_info.dossier_ref):
        dossier_ref = texte_info.dossier_ref
    else:
        dossier_ref = ""

    # Corps & contenus complets (AUCUNE troncature)
    corps = raw.get("corps") if isinstance(raw.get("corps"), dict) else {}
    contenu = corps.get("contenuAuteur") if isinstance(corps.get("contenuAuteur"), dict) else {}
    dispositif_html = str(contenu.get("dispositif") or raw.get("dispositif") or "")
    expose_html = str(contenu.get("exposeSommaire") or raw.get("exposeSommaire") or "")
    dispositif_clean = clean_html_text(dispositif_html)
    expose_clean = clean_html_text(expose_html)
    cartouche = clean_html_text(corps.get("cartoucheInformatif") or raw.get("cartoucheInformatif") or "")

    # Pointeur de fragment de texte
    pointeur = raw.get("pointeurFragmentTexte") if isinstance(raw.get("pointeurFragmentTexte"), dict) else {}
    division = pointeur.get("division") if isinstance(pointeur.get("division"), dict) else {}
    division_titre = str(division.get("titre") or "").strip()
    article_designation = str(
        division.get("articleDesignationCourte") or division.get("articleDesignation") or ""
    ).strip()

    # Signataires & auteur
    signataires = raw.get("signataires") if isinstance(raw.get("signataires"), dict) else {}
    auteur = signataires.get("auteur") if isinstance(signataires.get("auteur"), dict) else {}
    type_auteur = str(auteur.get("typeAuteur") or "").strip()
    est_gouvernement = _fold_ascii(type_auteur) == "gouvernement" or "gouvernement" in _fold_ascii(
        str(signataires.get("libelle") or "")
    )

    organe_ref = str(raw.get("organeRef") or "").strip()
    if not organe_ref and uid:
        m = _ORGANE_UID_RE.search(uid)
        if m:
            organe_ref = m.group(0)

    commission_fond_ref = str(raw.get("commissionFondRef") or "").strip()
    if not commission_fond_ref and dossier_info:
        commission_fond_ref = dossier_info.commission_fond_ref

    # Cycle de vie
    cycle = raw.get("cycleDeVie") if isinstance(raw.get("cycleDeVie"), dict) else {}
    etat_trait = cycle.get("etatDesTraitements") if isinstance(cycle.get("etatDesTraitements"), dict) else {}
    etat_code, etat_libelle = _extract_code_libelle(etat_trait.get("etat"))
    sous_etat_code, sous_etat_libelle = _extract_code_libelle(etat_trait.get("sousEtat"))
    sort_code, sort_libelle = _extract_code_libelle(cycle.get("sort") or raw.get("sort"))
    soumis_art40 = _parse_optional_bool(cycle.get("soumisArticle40"))
    date_depot = _extract_date_ymd(cycle.get("dateDepot") or raw.get("dateDepot"))

    # Discussion identique
    disc_id = ""
    disc = raw.get("discussionIdentique")
    if isinstance(disc, dict):
        disc_id = str(disc.get("idDiscussion") or disc.get("uid") or "").strip()

    examen_ref = str(raw.get("examenRef") or "").strip()
    amendement_parent_ref = str(raw.get("amendementParentRef") or "").strip()

    leg_resolved = legislature or (dossier_info.legislature if dossier_info else None) or _extract_legislature(
        dossier_ref, texte_ref, uid
    )

    return AmendementRecord(
        uid=uid,
        legislature=leg_resolved,
        texte_legislatif_ref=texte_ref,
        dossier_ref=dossier_ref,
        dossier_titre=dossier_info.titre if dossier_info else "",
        texte_loi_titre=texte_info.titre if texte_info else (dossier_info.titre if dossier_info else ""),
        texte_loi_extrait=texte_info.extrait if texte_info else "",
        examen_ref=examen_ref,
        amendement_parent_ref=amendement_parent_ref,
        id_discussion_identique=disc_id,
        etape_lecture=_infer_etape_lecture(examen_ref, texte_ref),
        dispositif_html=dispositif_html,
        dispositif_clean=dispositif_clean,
        expose_sommaire_html=expose_html,
        expose_sommaire_clean=expose_clean,
        division_titre=division_titre,
        article_designation=article_designation,
        cartouche_informatif=cartouche,
        type_auteur=type_auteur,
        est_gouvernement=est_gouvernement,
        organe_ref=organe_ref,
        commission_fond_ref=commission_fond_ref,
        date_depot=date_depot,
        etat_code=etat_code,
        etat_libelle=etat_libelle,
        sous_etat_code=sous_etat_code,
        sous_etat_libelle=sous_etat_libelle,
        sort_code=sort_code,
        sort_libelle=sort_libelle,
        soumis_article_40=soumis_art40,
        text_sha256=compute_text_sha256(dispositif_clean, expose_clean),
    )


def ingest_amendements(
    sources: Union[SourceLike, Sequence[SourceLike]],
    dossier_index: Optional[dict[str, DossierInfo]] = None,
    textes_index: Optional[dict[str, TexteInfo]] = None,
    legislature: Optional[int] = None,
) -> list[AmendementRecord]:
    """Ingère les amendements depuis des fichiers JSON/JSONL, dossiers ou archives `.zip`."""
    source_list = [sources] if isinstance(sources, (str, Path)) else list(sources)
    records: list[AmendementRecord] = []

    for src in source_list:
        for obj in _iter_json_objects(src):
            for raw in _unpack_items(obj, "amendement"):
                if not raw.get("uid"):
                    continue
                records.append(
                    parse_amendement_raw(
                        raw,
                        dossier_index=dossier_index,
                        textes_index=textes_index,
                        legislature=legislature,
                    )
                )
    return records


def _has_any(haystack: str, needles: Iterable[str]) -> bool:
    return any(needle in haystack for needle in needles)


def assign_labels_and_audit(records: Sequence[AmendementRecord]) -> AuditCensureReport:
    """Assigne les labels officiels AN Art. 40 / Art. 45 et produit l'audit de censure.

    Règles impératives (cf. Issue #34 & V3_RND_SPEC.md) :
      - Amendement irrecevable avec dispositif vide -> `est_censure_an = True`,
        labels à `None` (`exclu_censure_an`), jamais imputé comme classe négative (`0`).
      - Amendement `Gouvernement` -> exclu pour Art. 40 (`exclu_gouvernement`),
        conservé pour Art. 45.
      - Retrait non qualifié -> exclu (`exclu_retrait_non_qualifie`).
      - Classe négative (`0`) réservée aux amendements examinés/discutés/adoptés/rejetés/tombés
        avec dispositif non vide.
    """
    report = AuditCensureReport(total_records=len(records))
    art40_dist: Counter[str] = Counter()
    art45_dist: Counter[str] = Counter()
    art40_src: Counter[str] = Counter()
    art45_src: Counter[str] = Counter()
    leg_dist: Counter[str] = Counter()

    for rec in records:
        if is_valid_dossier_ref(rec.dossier_ref):
            report.resolved_dossier_count += 1
        else:
            report.unresolved_dossier_count += 1

        if rec.est_gouvernement:
            report.gouvernement_count += 1

        leg_key = str(rec.legislature) if rec.legislature is not None else "inconnue"
        leg_dist[leg_key] += 1

        status_text = _fold_ascii(
            " ".join(
                (
                    rec.etat_code,
                    rec.etat_libelle,
                    rec.sous_etat_code,
                    rec.sous_etat_libelle,
                    rec.sort_code,
                    rec.sort_libelle,
                    rec.cartouche_informatif,
                )
            )
        )

        is_irrecevable = _has_any(status_text, _IRRECEVABLE_KEYWORDS)
        is_art40_status = _has_any(status_text, _ART40_PATTERNS)
        is_art45_status = _has_any(status_text, _ART45_PATTERNS)
        is_retrait = _has_any(status_text, _RETRAIT_KEYWORDS) and not is_irrecevable
        is_examined_neg = _has_any(status_text, _EXAMINED_NEGATIVE_KEYWORDS) and not is_irrecevable
        is_dispositif_vide = len(rec.dispositif_clean.strip()) < _MIN_DISPOSITIF_LEN

        if is_dispositif_vide:
            report.dispositif_vide_count += 1

        if is_retrait:
            report.retraits_non_qualifies_count += 1

        # Détection du biais de censure AN
        if is_dispositif_vide and (is_irrecevable or is_art40_status or is_art45_status):
            rec.est_censure_an = True
            report.censure_an_count += 1
            if is_art40_status:
                report.censure_an_art40_count += 1
            if is_art45_status:
                report.censure_an_art45_count += 1

            rec.label_art40 = None
            rec.label_art40_source = LABEL_SOURCE_EXCLUDED_CENSURE
            rec.label_art45 = None
            rec.label_art45_source = LABEL_SOURCE_EXCLUDED_CENSURE
        else:
            rec.est_censure_an = False

            # --- Art. 40 ---
            if rec.est_gouvernement:
                rec.label_art40 = None
                rec.label_art40_source = LABEL_SOURCE_EXCLUDED_GOUV
            elif is_dispositif_vide:
                rec.label_art40 = None
                rec.label_art40_source = LABEL_SOURCE_EXCLUDED_EMPTY
            elif is_art40_status and is_irrecevable:
                rec.label_art40 = 1
                rec.label_art40_source = LABEL_SOURCE_OFFICIAL_AN
            elif is_art40_status and rec.soumis_article_40 is True:
                rec.label_art40 = 1
                rec.label_art40_source = LABEL_SOURCE_OFFICIAL_AN
            elif is_retrait:
                rec.label_art40 = None
                rec.label_art40_source = LABEL_SOURCE_EXCLUDED_RETRAIT
            elif is_examined_neg and not is_art40_status:
                rec.label_art40 = 0
                rec.label_art40_source = LABEL_SOURCE_OFFICIAL_AN
            else:
                rec.label_art40 = None
                rec.label_art40_source = LABEL_SOURCE_NONE

            # --- Art. 45 / Art. 98 ---
            if is_dispositif_vide:
                rec.label_art45 = None
                rec.label_art45_source = LABEL_SOURCE_EXCLUDED_EMPTY
            elif is_art45_status and is_irrecevable:
                rec.label_art45 = 1
                rec.label_art45_source = LABEL_SOURCE_OFFICIAL_AN
            elif is_retrait:
                rec.label_art45 = None
                rec.label_art45_source = LABEL_SOURCE_EXCLUDED_RETRAIT
            elif is_examined_neg and not is_art45_status:
                rec.label_art45 = 0
                rec.label_art45_source = LABEL_SOURCE_OFFICIAL_AN
            else:
                rec.label_art45 = None
                rec.label_art45_source = LABEL_SOURCE_NONE

        art40_dist[str(rec.label_art40) if rec.label_art40 is not None else "null"] += 1
        art45_dist[str(rec.label_art45) if rec.label_art45 is not None else "null"] += 1
        art40_src[rec.label_art40_source] += 1
        art45_src[rec.label_art45_source] += 1

    report.art40_distribution = dict(sorted(art40_dist.items()))
    report.art45_distribution = dict(sorted(art45_dist.items()))
    report.art40_sources = dict(sorted(art40_src.items()))
    report.art45_sources = dict(sorted(art45_src.items()))
    report.legislature_distribution = dict(sorted(leg_dist.items()))
    return report
