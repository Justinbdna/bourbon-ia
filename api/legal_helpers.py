"""
api/legal_helpers.py — Helpers HTML, Unicode (NFC/NFKD) & légistique unifiés
=============================================================================
Source unique pour le nettoyage HTML/XML, l'extraction des champs bruts AN
(dispositif, exposé sommaire, titre d'article), la normalisation Unicode NFC/NFKD,
les empreintes SHA-256 et la priorité d'appel Art. 98 RAN.
"""

from __future__ import annotations

import hashlib
import html
import re
import unicodedata
from typing import Any, Optional

# ── Regex compilées partagées ──
_HTML_BREAK_RE = re.compile(r"<(?:br|/p|/div)[^>]*>", re.IGNORECASE)
_HTML_BR_SPACE_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_HTML_CLOSE_BLOCK_RE = re.compile(r"</(?:p|div)>", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_H_SPACE_RE = re.compile(r"[ \t]+")
_MULTI_NL_RE = re.compile(r"\n\s*\n+")
_WHITESPACE_RE = re.compile(r"\s+")
_PUNCTUATION_RE = re.compile(r"[^\w\s]", re.UNICODE)
_FP_PUNCT_RE = re.compile(r"[^\w\s]")

_ART_PREFIX_DUP_RE = re.compile(r"^(article\s+|art\.\s*)+", re.IGNORECASE)
_ART_ORDINAL_START_RE = re.compile(r"^(premier|1er|\d+)\b", re.IGNORECASE)

_RE_SUPPR_ARTICLE = re.compile(r"supprimer\s+(?:cet\s+|l['’]?\s*)article")
_RE_REDIGER_ARTICLE = re.compile(r"r[eé]diger\s+ainsi\s+(?:cet\s+|l['’]?\s*)article")
_RE_SUPPR_ALINEA = re.compile(r"supprimer\s+(?:l['’]|les\s+|cet\s+|l\s+)?alin[eé]as?")
_RE_REDIGER_ALINEA = re.compile(r"r[eé]diger\s+ainsi\s+(?:l['’]|les\s+|cet\s+|l\s+)?alin[eé]as?")


# ──────────────────────────────────────────────────────────────────────────
# 1. Nettoyage HTML / XML
# ──────────────────────────────────────────────────────────────────────────

def clean_html_text(text: Any) -> str:
    """
    Supprime les balises HTML et décode les entités XML/HTML pour un texte pur et net
    en préservant les sauts de ligne structurels.
    """
    if not text:
        return ""
    decoded = html.unescape(str(text))
    decoded = _HTML_BREAK_RE.sub("\n", decoded)
    clean = _HTML_TAG_RE.sub("", decoded)
    clean = clean.replace("\xa0", " ").replace("&#160;", " ")
    clean = _H_SPACE_RE.sub(" ", clean)
    clean = _MULTI_NL_RE.sub("\n\n", clean)
    return clean.strip()


def strip_html(raw: Any) -> str:
    """
    Nettoie les balises HTML et décode les entités en préservant les sauts de ligne
    structurels (version rapide utilisée par le parseur de chapeau et le classifieur).
    """
    if not raw:
        return ""
    s = str(raw)
    if (
        "<" not in s
        and "&" not in s
        and "\xa0" not in s
        and "\u2011" not in s
        and "\t" not in s
        and "\n" not in s
        and "  " not in s
    ):
        return s.strip()
    if "&" in s:
        s = html.unescape(s)
    if "<" in s:
        s = _HTML_BREAK_RE.sub("\n", s)
        s = _HTML_TAG_RE.sub(" ", s)
    if "&" in s:
        s = html.unescape(s)
    s = s.replace("\xa0", " ").replace("&#160;", " ").replace("&nbsp;", " ")
    s = s.replace("&#x2011;", "-").replace("\u2011", "-")
    s = s.replace("&laquo;", "«").replace("&raquo;", "»")
    s = s.replace("&rsquo;", "’").replace("&lsquo;", "‘")
    s = _H_SPACE_RE.sub(" ", s)
    s = _MULTI_NL_RE.sub("\n", s)
    return s.strip()


def strip_html_for_display(text: Any) -> str:
    """
    Nettoie rigoureusement le HTML et décode toutes les entités pour l'affichage parlementaire.
    Supprime les balises <p>, <br>, etc., et décode &nbsp;, &#160;, &#x2011;, &laquo;, &raquo;, etc.
    """
    if not text:
        return ""
    s = str(text)
    s = _HTML_BR_SPACE_RE.sub(" ", s)
    s = _HTML_CLOSE_BLOCK_RE.sub(" ", s)
    s = _HTML_TAG_RE.sub(" ", s)
    s = html.unescape(s)
    s = s.replace("\xa0", " ").replace("&#160;", " ").replace("&nbsp;", " ")
    s = s.replace("&#x2011;", "‑")
    s = s.replace("&laquo;", "«").replace("&raquo;", "»")
    s = s.replace("&quot;", '"').replace("&apos;", "'")
    s = _H_SPACE_RE.sub(" ", s)
    s = _MULTI_NL_RE.sub("\n\n", s)
    return s.strip()


def nettoyer_dispositif(raw_text: Any) -> str:
    """Nettoie les balises HTML, entités XML et espaces insécables d'un dispositif."""
    if not raw_text:
        return ""
    s = str(raw_text)
    if "<" in s or "&" in s:
        s = strip_html(s)
        if "&" in s:
            s = html.unescape(s)
        s = s.replace("&#160;", " ")
    s = s.replace("\xa0", " ").replace("\u202f", " ")
    if "\t" in s or "  " in s:
        s = _H_SPACE_RE.sub(" ", s)
    return s.strip()


# ──────────────────────────────────────────────────────────────────────────
# 2. Extraction des champs bruts AN et formatage des titres d'article
# ──────────────────────────────────────────────────────────────────────────

def extract_dispositif_raw(am: dict) -> str:
    """
    Extrait le dispositif en vérifiant tous les chemins possibles de l'Assemblée nationale :
      1. corps.contenuAuteur.dispositif
      2. corps.dispositif
      3. dispositif
      4. corps.cartoucheInformatif (si chaîne non vide)
    """
    if not isinstance(am, dict):
        return ""

    corps = am.get("corps") if isinstance(am.get("corps"), dict) else {}
    contenu_auteur = corps.get("contenuAuteur") if isinstance(corps.get("contenuAuteur"), dict) else {}

    for disp in (
        contenu_auteur.get("dispositif"),
        corps.get("dispositif"),
        am.get("dispositif"),
        corps.get("cartoucheInformatif"),
    ):
        if disp and isinstance(disp, str) and disp.strip():
            return clean_html_text(disp)

    return ""


def extract_expose_sommaire(am: dict) -> str:
    """
    Extrait l'exposé sommaire en vérifiant tous les chemins possibles :
      1. corps.contenuAuteur.exposeSommaire
      2. corps.exposeSommaire
      3. exposeSommaire / expose_sommaire
    """
    if not isinstance(am, dict):
        return ""

    corps = am.get("corps") if isinstance(am.get("corps"), dict) else {}
    contenu_auteur = corps.get("contenuAuteur") if isinstance(corps.get("contenuAuteur"), dict) else {}

    for candidate in (
        contenu_auteur.get("exposeSommaire"),
        corps.get("exposeSommaire"),
        am.get("exposeSommaire"),
        am.get("expose_sommaire"),
    ):
        if candidate and isinstance(candidate, str) and candidate.strip():
            return clean_html_text(candidate)

    return ""


def format_article_title(art_str: str) -> str:
    """Formate le titre d'article pour éviter les doublons ('Article Article PREMIER')."""
    if not art_str:
        return ""
    s = str(art_str).strip()
    s = _ART_PREFIX_DUP_RE.sub("Article ", s)
    if _ART_ORDINAL_START_RE.match(s):
        s = f"Article {s}"
    return s


# ──────────────────────────────────────────────────────────────────────────
# 3. Normalisation Unicode NFC / NFKD & empreintes SHA-256
# ──────────────────────────────────────────────────────────────────────────

def normalize_nfc(text: str) -> str:
    """Normalisation Unicode NFC."""
    return unicodedata.normalize("NFC", text or "")


def to_ascii_nfkd(text: str) -> str:
    """Décomposition NFKD et suppression des accents vers ASCII."""
    return unicodedata.normalize("NFKD", text or "").encode("ASCII", "ignore").decode("utf-8")


def strip_accents_unicode(text: str, form: str = "NFKD") -> str:
    """Retire les diacritiques en conservant les caractères Unicode de base."""
    norm = unicodedata.normalize(form, text or "")
    return "".join(ch for ch in norm if not unicodedata.combining(ch))


def sha256_short(text: str, length: int = 16) -> str:
    """Génère un hash SHA-256 tronqué d'une chaîne."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:length]


def fingerprint_text(text: str) -> str:
    """Empreinte canonique SHA-256 d'un dispositif pour le regroupement des identiques."""
    clean = strip_html(text)
    norm = to_ascii_nfkd(clean).lower()
    norm = _FP_PUNCT_RE.sub(" ", norm)
    norm = _WHITESPACE_RE.sub(" ", norm).strip()
    if not norm:
        return ""
    return sha256_short(norm)


# ──────────────────────────────────────────────────────────────────────────
# 4. Priorité d'appel en séance (Article 98 du Règlement de l'AN)
# ──────────────────────────────────────────────────────────────────────────

PRIORITE_ART98_LABELS: dict[int, str] = {
    1: "1: Suppression d'article",
    2: "2: Rédaction globale",
    3: "3: Suppression d'alinéa",
    4: "4: Substitution/Modification",
    5: "5: Insertion/Addition",
}

PRIORITE_APPEL_LIBELLES: dict[int, str] = {
    1: "Suppression totale de l'article",
    2: "Rédaction globale de l'article",
    3: "Suppression d'alinéa",
    4: "Substitution ou réécriture partielle",
    5: "Insertion ou adjonction",
}


def resolve_art98_priority_rank(
    dispositif: str,
    point_impact: Optional[Any] = None,
    verbe_action: Optional[str] = None,
    cible_type: Optional[str] = None,
) -> int:
    """
    Calcule le rang de priorité d'appel strict selon l'Article 98 RAN :
      1: Suppression totale de l'article
      2: Rédaction globale de l'article
      3: Suppression d'alinéa
      4: Substitution ou réécriture partielle
      5: Insertion ou adjonction
    """
    text = (dispositif or "").lower().strip()
    impact_val = getattr(point_impact, "value", point_impact)

    if (
        impact_val == "SUPPRESSION_ARTICLE"
        or "supprimer cet article" in text
        or "supprimer l'article" in text
        or "supprimer l\u2019article" in text
        or _RE_SUPPR_ARTICLE.search(text)
        or (verbe_action == "SUPPRIMER" and cible_type == "Article entier")
    ):
        return 1

    if (
        impact_val == "REDACTION_GLOBALE_ARTICLE"
        or _RE_REDIGER_ARTICLE.search(text)
        or (verbe_action == "REDIGER_AINSI" and cible_type == "Article entier")
    ):
        return 2

    if (
        impact_val == "SUPPRESSION_ALINEA"
        or _RE_SUPPR_ALINEA.search(text)
        or (verbe_action == "SUPPRIMER" and cible_type in ("Alinéa", "ALINEA"))
    ):
        return 3

    if (
        impact_val == "REDACTION_ALINEA"
        or "substituer" in text
        or "remplacer" in text
        or _RE_REDIGER_ALINEA.search(text)
        or verbe_action in ("SUBSTITUER", "REMPLACER", "REDIGER_AINSI", "SUPPRIMER")
        or any(
            w in text
            for w in (
                "rédiger ainsi l'alinéa",
                "supprimer le mot",
                "supprimer les mots",
            )
        )
    ):
        return 4

    return 5


def calculate_priorite_appel(dispositif_clean: str, point_impact: Optional[Any] = None) -> tuple[int, str]:
    """Retourne `(rang, libellé)` selon la hiérarchie de l'Art. 98 RAN."""
    rank = resolve_art98_priority_rank(dispositif_clean, point_impact=point_impact)
    return rank, PRIORITE_APPEL_LIBELLES[rank]


def compute_art98_priority(
    dispositif: str,
    verbe_action: Optional[str] = None,
    cible_type: Optional[str] = None,
) -> tuple[int, str]:
    """Retourne `(rang, étiquette_art98)` selon la hiérarchie de l'Art. 98 RAN."""
    rank = resolve_art98_priority_rank(
        dispositif,
        verbe_action=verbe_action,
        cible_type=cible_type,
    )
    return rank, PRIORITE_ART98_LABELS[rank]
