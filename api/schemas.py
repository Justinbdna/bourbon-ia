"""
api/schemas.py — Modèles Pydantic pour Bourbon.IA
==================================================
Validation et typage des amendements enrichis.
Basé sur la cartographie : docs/DATA_MAPPING_TRICOTEUSES.md

Ces schémas servent de contrat de données entre :
  - Le client Tricoteuses (api/tricoteuses_client.py)
  - Le moteur de tri déterministe (api/deterministic_engine.py)
  - Le front-end React (via l'API FastAPI)
"""

from __future__ import annotations

from enum import Enum
from typing import Annotated, Any, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, StrictBool

try:
    from api.config import MAX_AMENDEMENTS_LIMIT
except ModuleNotFoundError:
    from config import MAX_AMENDEMENTS_LIMIT


# ──────────────────────────────────────────────────────────────────────────
# Statuts mécaniques (100 % déterministes, zéro LLM)
# ──────────────────────────────────────────────────────────────────────────
class StatutMecanique(str, Enum):
    """Résultat du moteur de tri déterministe."""
    NOUVEAU = "NOUVEAU"
    IDENTIQUE_MECANIQUE = "IDENTIQUE_MECANIQUE"   # Même dispositif, auteurs différents
    DOUBLON_MECANIQUE = "DOUBLON_MECANIQUE"        # Même dispositif, même auteur
    IDENTIQUE_OFFICIEL = "IDENTIQUE_OFFICIEL"      # Marqué par l'AN via discussionIdentique
    ISOLE_MECANIQUE = "ISOLE_MECANIQUE"            # Seul sur sa zone d'impact (skip LLM)
    SEANCE_PLENIERE = "SEANCE_PLENIERE"            # Séance plénière → discussion commune (skip LLM)


# ──────────────────────────────────────────────────────────────────────────
# Point d'impact (classification hiérarchique selon la Théorie du classement)
# ──────────────────────────────────────────────────────────────────────────
class PointImpact(str, Enum):
    """Hiérarchie de l'Assemblée nationale pour le classement des amendements."""
    SUPPRESSION_ARTICLE = "SUPPRESSION_ARTICLE"          # Priorité 1
    REDACTION_GLOBALE_ARTICLE = "REDACTION_GLOBALE_ARTICLE"  # Priorité 2
    SUPPRESSION_ALINEA = "SUPPRESSION_ALINEA"            # Priorité 3
    REDACTION_ALINEA = "REDACTION_ALINEA"                # Priorité 4
    POINT_RESTREINT = "POINT_RESTREINT"                  # Priorité 5 (substitution, insertion…)


# ──────────────────────────────────────────────────────────────────────────
# Amendement enrichi (schéma plat, dénormalisé pour le front-end)
# ──────────────────────────────────────────────────────────────────────────
class EnrichedAmendment(BaseModel):
    """
    Amendement enrichi avec données dénormalisées (auteur, groupe, dossier).
    C'est l'objet canonique circulant dans tout le pipeline Bourbon.IA.
    """

    # ── Identifiants ──
    amendement_uid: str = Field(..., max_length=150, description="Clé primaire unique de l'amendement (ex: AMANR5L17...)")
    numero_long: str = Field("", max_length=100, description="Numéro d'affichage officiel (ex: '52')")

    # ── Texte juridique ──
    dispositif_raw: str = Field("", max_length=500_000, description="Dispositif brut HTML tel que fourni par l'AN")
    dispositif_clean: str = Field("", max_length=500_000, description="Dispositif nettoyé (sans HTML, normalisé)")
    expose_sommaire: str = Field("", max_length=500_000, description="Exposé sommaire nettoyé")

    # ── Division / Article visé ──
    article_vise: str = Field("", description="Désignation courte de l'article (ex: 'ART. PREMIER')")
    alinea_vise: str = Field("", description="Numéro de l'alinéa visé (ex: '2')")

    # ── Auteur (dénormalisé depuis AMO 30) ──
    auteur_ref: str = Field("", description="Clé FK vers l'acteur (ex: PA841749)")
    auteur_nom: str = Field("", description="Nom de famille du député")
    auteur_prenom: str = Field("", description="Prénom du député")
    auteur_trigramme: str = Field("", description="Trigramme parlementaire (ex: MCH)")
    auteurs_raw: list[str] = Field(default_factory=list, description="Liste brute des auteurs préservée depuis le frontend")

    # ── Groupe politique (dénormalisé) ──
    groupe_politique_ref: str = Field("", description="Clé FK vers l'organe politique (ex: PO845401)")
    groupe_politique: str = Field("", description="Nom du groupe politique")

    # ── Dossier législatif (dénormalisé) ──
    dossier_ref: str = Field("", description="Clé FK vers le texte de loi (texteLegislatifRef)")
    dossier_titre: str = Field("", description="Titre officiel du projet de loi")

    # ── Commission saisie + corrélation thématique (api/commissions_resolver.py) ──
    # L'uid d'organe est extrait de l'uid de l'amendement (AMANR5L17*PO59051*…),
    # donc résolu hors-ligne, sans appel réseau.
    commission_ref: str = Field("", description="Clé FK vers l'organe saisi (ex: PO59051)")
    commission_libelle: str = Field("", description="Libellé complet de la commission")
    commission_abrege: str = Field("", description="Libellé abrégé (ex: 'Lois', 'Finances')")
    commission_mots_cles: list[str] = Field(
        default_factory=list,
        description="Thèmes du périmètre de la commission RÉELLEMENT présents dans le texte de l'amendement",
    )
    commission_hors_champ: bool = Field(
        False,
        description="True si aucun thème de la commission n'apparaît dans l'amendement "
                    "(signal faible de cavalier législatif, art. 45 — à vérifier par un humain)",
    )

    # ── Champs AN officiels pour détection identiques ──
    est_identique_officiel: bool = Field(False, description="True si l'AN a marqué cet amendement comme discussion identique")
    id_discussion_identique: Optional[str] = Field(None, description="Identifiant du groupe de discussion identique (AN)")

    # ── Résultat du moteur déterministe ──
    statut_mecanique: StatutMecanique = Field(StatutMecanique.NOUVEAU, description="Résultat du tri mécanique")
    point_impact: Optional[PointImpact] = Field(None, description="Classification hiérarchique AN")
    groupe_identique_id: Optional[str] = Field(None, description="Hash du groupe d'identiques (partagé entre les amendements jumeaux)")
    cluster_id: Optional[str] = Field(None, description="Identifiant du cluster de concurrence (même alinéa/zone d'impact)")
    skip_llm: bool = Field(False, description="True si classé mécaniquement sans besoin d'analyse LLM")
    justification_mecanique: str = Field("", description="Explication courte du statut mécanique")
    alerte_couleur: Optional[str] = Field(None, description="Couleur de l'alerte UI (gris, vert, orange, rouge)")
    est_rapporteur: bool = Field(False, description="True si déposé par le rapporteur ou la commission")
    est_gouvernement: bool = Field(False, description="True si déposé par le Gouvernement")
    role: str = Field("Député", description="Rôle parlementaire : Député, Rapporteur, Gouvernement")
    texte_loi_reference: Optional[str] = Field(None, description="Texte initial de l'article de loi de référence")
    amendement_parent_ref: Optional[str] = Field(None, description="Référence de l'amendement parent s'il s'agit d'un sous-amendement")
    est_gage: bool = Field(False, description="True si l'amendement comporte une formule de gage financier au titre de l'Art. 40")

    # ── Amendements tombants (Chute par ricochet) ──
    parent_suppression_id: Optional[str] = Field(None, description="UID de l'amendement de suppression totale dont dépend la chute")
    parent_suppression_numero: Optional[str] = Field(None, description="Numéro d'affichage de l'amendement de suppression totale (ex: CD50)")
    tombe_si_adoption: bool = Field(False, description="True si cet amendement tombe en cas d'adoption de la suppression totale")
    tombe_si_adoption_de: list[str] = Field(
        default_factory=list,
        description="Liste des numéros d'amendements de suppression totale d'article faisant tomber cet amendement",
    )
    alerte_tombant: Optional[str] = Field(None, description="Mention d'alerte : ⚠️ Tombe si adoption de CD50")

    # ── Ordre d'appel en séance (Règlement AN, Art. 98) ──
    priorite_appel: int = Field(5, description="Score d'éloignement / priorité d'appel en séance (1 = suppression globale, 5 = adjonction)")
    libelle_appel: str = Field("", description="Libellé légistique de l'appel")

    # ── Cavalier législatif (Article 45 de la Constitution) ──
    est_cavalier_art45: bool = Field(False, description="True si risque avéré de cavalier législatif (absence de lien direct ou indirect)")
    alerte_art45: Optional[str] = Field(None, description="Mention d'alerte : ⚠️ Risque Art. 45 (Lien indirect douteux)")

    # ── Audit constitutionnel de recevabilité financière (Article 40) ──
    alerte_recevabilite_art40: bool = Field(
        False,
        description="True si une perte de recettes ou création de charge est détectée sans gage constitutionnel valide (Art. 40)",
    )
    motif_art40: Optional[str] = Field(
        None,
        description="Motif détaillé du risque d'irrecevabilité financière au titre de l'Article 40",
    )
    gage_detecte: Optional[str] = Field(
        None,
        description="Libellé du gage financier constitutionnel détecté (Tabac, Alcool, DGF, Sécurité sociale)",
    )

    # ── Analyse syntaxique du chapeau et ordre au dérouleur (api/legal_chapeau_parser.py) ──
    verbe_action: Optional[str] = Field(None, description="Verbe cardinal d'action du chapeau (SUPPRIMER, REDIGER_AINSI, etc.)")
    cible_type: Optional[str] = Field(None, description="Cible anatomique du chapeau (ARTICLE, ALINEA, PHRASE, MOTS, etc.)")
    alinea_num: Optional[int] = Field(None, description="Numéro de pastille d'alinéa en marge extrait du chapeau")
    rang_phrase: Optional[int] = Field(None, description="Rang numérique de la phrase visée")
    occurrence_mots: Optional[int] = Field(None, description="Nombre ou rang d'occurrences de mots visés")
    priorite_derouleur: Optional[int] = Field(None, description="Priorité mathématique d'appel au dérouleur de séance")
    alerte_non_normatif: bool = Field(False, description="True si le dispositif est purement déclaratif (neutron législatif, Art. 6 DDHC)")
    motif_non_normatif: Optional[str] = Field(None, description="Motif d'alerte de portée normative faible")
    
    raw_dict: dict = Field(default_factory=dict, description="Données d'origine pour préserver les métadonnées")

    model_config = ConfigDict(use_enum_values=True)


# ──────────────────────────────────────────────────────────────────────────
# Modèles pour l'analyse de surtransposition UE (api/services/analysis)
# ──────────────────────────────────────────────────────────────────────────

class SurtranspositionItemInput(BaseModel):
    model_config = ConfigDict(use_enum_values=True)
    amendement_uid: Optional[str] = Field(None, max_length=150)
    dispositif: str = Field("", max_length=500_000)
    expose_sommaire: Optional[str] = Field("", max_length=500_000)
    article_vise: Optional[str] = Field(None, max_length=200)
    celex_id: Optional[str] = Field(None, max_length=100)


class SurtranspositionRequest(BaseModel):
    """Payload pour la route /api/v2/surtransposition."""
    model_config = ConfigDict(use_enum_values=True)
    amendements: Optional[list[dict]] = Field(None, max_length=MAX_AMENDEMENTS_LIMIT)
    amendement: Optional[dict] = None
    dispositif: Optional[str] = Field(None, max_length=500_000)
    expose_sommaire: Optional[str] = Field(None, max_length=500_000)
    article_vise: Optional[str] = Field(None, max_length=200)
    amendement_uid: Optional[str] = Field(None, max_length=150)
    celex_id: Optional[str] = Field(None, max_length=100)
    provider: Optional[str] = Field("local", max_length=30)
    llm_endpoint: Optional[str] = Field(None, max_length=500)
    model: Optional[str] = Field(None, max_length=200)
    api_key: Optional[str] = Field(None, max_length=500)


class RAGIngestItem(BaseModel):
    doc_id: str = Field(..., max_length=200)
    titre: str = Field("", max_length=500)
    article_ref: str = Field("", max_length=200)
    source_type: str = Field("general", max_length=100)
    chunk_text: str = Field(..., max_length=500_000)


class RAGIngestRequest(BaseModel):
    documents: list[dict] = Field(..., max_length=2000)
    try_remote_embedding: bool = False


class RAGQueryRequest(BaseModel):
    question: str = Field(..., max_length=10_000)
    top_k: int = Field(5, ge=1, le=50)
    min_score: float = Field(0.45, ge=0.0, le=1.0)
    source_type: Optional[str] = Field(None, max_length=100)
    doc_id: Optional[str] = Field(None, max_length=200)
    try_remote_embedding: Optional[bool] = None


# ──────────────────────────────────────────────────────────────────────────
# Modèles de requête FastAPI (validation Pydantic centralisée)
# ──────────────────────────────────────────────────────────────────────────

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
    groupe: Optional[dict[str, str]] = None


class V2AnalyzeRequest(BaseModel):
    """Payload d'entrée pour le pipeline V2."""
    model_config = ConfigDict(use_enum_values=True)
    amendements: list = Field(..., max_length=MAX_AMENDEMENTS_LIMIT)
    model: str = "local-model"
    llm_endpoint: Optional[str] = None
    base_url: str = "http://localhost:1234/v1"  # rétrocompatibilité V1
    api_key: str = "local-key"
    provider: str = "local"  # "local" | "groq" (clé utilisateur) | "groq_auto" (clé serveur)
    temperature: float = 0.1
    max_tokens: int = 1024
    textes_reference: dict[str, str] = Field(
        default_factory=dict,
        description="Texte de loi initial par article (ex: {'Article 1er': '...'})",
    )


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


class ClasserReglesRequest(BaseModel):
    amendements: list[Any] = Field(..., max_length=MAX_AMENDEMENTS_LIMIT)
    use_golden_reference: Optional[StrictBool] = None


ClasserReglesPayload = Union[
    ClasserReglesRequest,
    Annotated[list[Any], Field(max_length=MAX_AMENDEMENTS_LIMIT)],
]


class ExportPrejauneRequest(BaseModel):
    amendements: list[Any] = Field(default_factory=list, max_length=MAX_AMENDEMENTS_LIMIT)
    titre: Optional[str] = Field(None, max_length=500)


class RulesIngestRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    rules: Optional[Union[list[dict[str, Any]], dict[str, Any], str]] = Field(
        None, max_length=MAX_AMENDEMENTS_LIMIT
    )


RulesIngestPayload = Union[
    RulesIngestRequest,
    Annotated[list[dict[str, Any]], Field(max_length=MAX_AMENDEMENTS_LIMIT)],
    str,
]


class RulesEvaluateRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    amendements: Optional[list[dict[str, Any]]] = Field(None, max_length=MAX_AMENDEMENTS_LIMIT)
    amendement: Optional[dict[str, Any]] = None
    texte_loi_global: Optional[str] = Field(None, max_length=500_000)


RulesEvaluatePayload = Union[
    RulesEvaluateRequest,
    Annotated[list[dict[str, Any]], Field(max_length=MAX_AMENDEMENTS_LIMIT)],
]


class HATVPIngestRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    declarations: Optional[list[dict[str, Any]]] = Field(None, max_length=MAX_AMENDEMENTS_LIMIT)


HATVPIngestPayload = Union[
    HATVPIngestRequest,
    Annotated[list[dict[str, Any]], Field(max_length=MAX_AMENDEMENTS_LIMIT)],
]


class HATVPCheckRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    amendement: Optional[dict[str, Any]] = None


class DebunkerIngestRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    entries: Optional[list[dict[str, Any]]] = Field(None, max_length=MAX_AMENDEMENTS_LIMIT)


DebunkerIngestPayload = Union[
    DebunkerIngestRequest,
    Annotated[list[dict[str, Any]], Field(max_length=MAX_AMENDEMENTS_LIMIT)],
]


class DebunkerCheckRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    amendement: Optional[dict[str, Any]] = None


class BatchJobSubmitRequest(BaseModel):
    amendements: list[dict[str, Any]] = Field(..., max_length=MAX_AMENDEMENTS_LIMIT)
    texte_loi_global: Optional[str] = Field(None, max_length=500_000)
    evaluer_regles: bool = True
    run_async: bool = False


BatchJobSubmitPayload = Union[
    BatchJobSubmitRequest,
    Annotated[list[dict[str, Any]], Field(max_length=MAX_AMENDEMENTS_LIMIT)],
]
