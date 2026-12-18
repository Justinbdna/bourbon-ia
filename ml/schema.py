"""Schémas de données typés pour le pipeline dataset Open Data AN V3 (Art. 40 / 45)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Optional

LABEL_SOURCE_NONE = "non_labellise"
LABEL_SOURCE_OFFICIAL_AN = "officiel_an"
LABEL_SOURCE_EXCLUDED_GOUV = "exclu_gouvernement"
LABEL_SOURCE_EXCLUDED_CENSURE = "exclu_censure_an"
LABEL_SOURCE_EXCLUDED_RETRAIT = "exclu_retrait_non_qualifie"
LABEL_SOURCE_EXCLUDED_EMPTY = "exclu_dispositif_vide"


@dataclass
class DossierInfo:
    """Métadonnées canoniques d'un dossier législatif (`DLR5L...`)."""

    dossier_ref: str
    titre: str = ""
    legislature: Optional[int] = None
    commission_fond_ref: str = ""
    date_depot: str = ""


@dataclass
class TexteInfo:
    """Métadonnées d'un projet ou proposition de loi visé (requis pour Art. 45)."""

    texte_ref: str
    titre: str = ""
    extrait: str = ""
    dossier_ref: str = ""


@dataclass
class AmendementRecord:
    """Enregistrement normalisé d'un amendement Open Data AN pour le pipeline V3."""

    # Identité & groupement anti-leakage
    uid: str
    legislature: Optional[int] = None
    texte_legislatif_ref: str = ""
    dossier_ref: str = ""  # Canonique DLR5L... (jamais un fallback silencieux sur texteLegislatifRef)
    dossier_titre: str = ""
    texte_loi_titre: str = ""
    texte_loi_extrait: str = ""
    examen_ref: str = ""
    amendement_parent_ref: str = ""
    id_discussion_identique: str = ""
    etape_lecture: str = ""

    # Textes complets (non tronqués)
    dispositif_html: str = ""
    dispositif_clean: str = ""
    expose_sommaire_html: str = ""
    expose_sommaire_clean: str = ""
    division_titre: str = ""
    article_designation: str = ""
    cartouche_informatif: str = ""

    # Contexte procédural
    type_auteur: str = ""
    est_gouvernement: bool = False
    organe_ref: str = ""
    commission_fond_ref: str = ""
    date_depot: str = ""  # Format YYYY-MM-DD

    # Statuts Open Data AN
    etat_code: str = ""
    etat_libelle: str = ""
    sous_etat_code: str = ""
    sous_etat_libelle: str = ""
    sort_code: str = ""
    sort_libelle: str = ""
    soumis_article_40: Optional[bool] = None

    # Audit censure & labels
    est_censure_an: bool = False
    label_art40: Optional[int] = None  # 0 | 1 | None
    label_art40_source: str = LABEL_SOURCE_NONE
    label_art45: Optional[int] = None  # 0 | 1 | None
    label_art45_source: str = LABEL_SOURCE_NONE

    # Empreinte textuelle de déduplication
    text_sha256: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AmendementRecord":
        known = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in data.items() if k in known}
        return cls(**filtered)


@dataclass
class AuditCensureReport:
    """Rapport d'audit de couverture, distribution des classes et biais de censure AN."""

    total_records: int = 0
    resolved_dossier_count: int = 0
    unresolved_dossier_count: int = 0
    gouvernement_count: int = 0
    dispositif_vide_count: int = 0
    censure_an_count: int = 0
    censure_an_art40_count: int = 0
    censure_an_art45_count: int = 0
    retraits_non_qualifies_count: int = 0
    art40_distribution: dict[str, int] = field(default_factory=dict)
    art45_distribution: dict[str, int] = field(default_factory=dict)
    art40_sources: dict[str, int] = field(default_factory=dict)
    art45_sources: dict[str, int] = field(default_factory=dict)
    legislature_distribution: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class DedupStats:
    """Statistiques de déduplication exacte et quasi-duplication."""

    input_count: int = 0
    output_count: int = 0
    removed_exact_sha256: int = 0
    removed_discussion_identique: int = 0
    removed_near_duplicate: int = 0
    similarity_threshold: float = 0.90

    @property
    def total_removed(self) -> int:
        return (
            self.removed_exact_sha256
            + self.removed_discussion_identique
            + self.removed_near_duplicate
        )

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["total_removed"] = self.total_removed
        return data


@dataclass
class TaskMetrics:
    """Métriques obligatoires pour évaluation sur classes déséquilibrées (hors accuracy seule)."""

    task_name: str
    n_samples: int
    n_positives: int
    n_negatives: int
    prevalence: float
    pr_auc: float
    precision: float
    recall: float
    f1_minority: float
    tp: int
    fp: int
    tn: int
    fn: int
    recall_at_precision_70: float
    precision_at_recall_80: float
    brier_score: float
    ece: float
    threshold: float = 0.5

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
