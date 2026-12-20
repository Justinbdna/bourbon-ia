"""Baselines déterministes V2 (Art. 40 & Art. 45) pour benchmark de référence V3."""

from __future__ import annotations

from typing import Any, Sequence

from api.commissions_resolver import (
    MIN_TEXTE_POUR_JUGER,
    ORGANE_SEANCE,
    _normaliser,
    correler_mots_cles,
    get_commission_info,
)
from api.legal_chapeau_parser import auditer_recevabilite_art40
from ml.metrics import evaluate_predictions
from ml.schema import AmendementRecord


def score_art40_v2_baseline(record: AmendementRecord) -> float:
    """Score binaire issu de l'heuristique V2 `auditer_recevabilite_art40`.

    Les amendements du `Gouvernement` ne sont pas soumis à l'Art. 40 (score 0.0).
    """
    if record.est_gouvernement or not record.dispositif_clean:
        return 0.0
    result = auditer_recevabilite_art40(record.dispositif_html or record.dispositif_clean)
    return 1.0 if result.get("alerte_recevabilite_art40") else 0.0


def score_art45_v2_baseline(record: AmendementRecord) -> float:
    """Évalue le signal brut « hors champ » de `commissions_resolver` (V2).

    Note : `ACTIVER_DETECTION_HORS_CHAMP` est désactivé en production (37 % de FP) ;
    ce score mesure la performance réelle de la règle brute par mots-clés comme
    point de comparaison pour le futur modèle sémantique CamemBERT V3.
    """
    organe = record.organe_ref
    if organe == ORGANE_SEANCE and record.commission_fond_ref:
        organe = record.commission_fond_ref
    if not organe:
        return 0.0

    fiche = get_commission_info(organe, autoriser_reseau=False)
    mots_ref = fiche.get("mots_cles") or []
    if not mots_ref:
        return 0.0

    combined = _normaliser(f"{record.dispositif_clean} {record.expose_sommaire_clean}")
    if len(combined) < MIN_TEXTE_POUR_JUGER:
        return 0.0

    correles = correler_mots_cles(mots_ref, record.dispositif_clean, record.expose_sommaire_clean)
    return 1.0 if not correles else 0.0


def benchmark_v2_baselines(records: Sequence[AmendementRecord]) -> dict[str, Any]:
    """Compare les baselines déterministes V2 sur les exemples labellisés officiellement."""
    out: dict[str, Any] = {}

    art40_recs = [r for r in records if r.label_art40 in (0, 1)]
    if art40_recs:
        y_true = [int(r.label_art40) for r in art40_recs if r.label_art40 is not None]
        y_score = [score_art40_v2_baseline(r) for r in art40_recs]
        out["art40_v2_deterministe"] = evaluate_predictions(
            "art40_v2_deterministe", y_true, y_score, threshold=0.5
        ).to_dict()
    else:
        out["art40_v2_deterministe"] = None

    art45_recs = [r for r in records if r.label_art45 in (0, 1)]
    if art45_recs:
        y_true = [int(r.label_art45) for r in art45_recs if r.label_art45 is not None]
        y_score = [score_art45_v2_baseline(r) for r in art45_recs]
        out["art45_v2_mots_cles"] = evaluate_predictions(
            "art45_v2_mots_cles", y_true, y_score, threshold=0.5
        ).to_dict()
    else:
        out["art45_v2_mots_cles"] = None

    return out
