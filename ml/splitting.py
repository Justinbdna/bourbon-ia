"""Découpage anti-leakage strictement groupé par `dossierRef` (`DLR5L...`).

Implémentation pure Python de `StratifiedGroupKFold` et du hold-out temporel
par dossier législatif, avec vérification automatisée d'intersection nulle.
"""

from __future__ import annotations

import random
from collections import Counter, defaultdict
from typing import Mapping, Optional, Sequence

from ml.an_ingestion import is_valid_dossier_ref
from ml.schema import AmendementRecord


def _require_valid_dossier_refs(records: Sequence[AmendementRecord]) -> None:
    invalid = [rec.uid for rec in records if not is_valid_dossier_ref(rec.dossier_ref)]
    if invalid:
        sample = ", ".join(invalid[:5])
        raise ValueError(
            f"{len(invalid)} amendement(s) sans dossierRef canonique (DLR5L...) "
            f"— split anti-leakage impossible. Exemples : {sample}"
        )


def _group_records_by_dossier(records: Sequence[AmendementRecord]) -> dict[str, list[AmendementRecord]]:
    groups: dict[str, list[AmendementRecord]] = defaultdict(list)
    for rec in records:
        groups[rec.dossier_ref].append(rec)
    return dict(groups)


def _label_key(rec: AmendementRecord, label_attr: str) -> str:
    val = getattr(rec, label_attr, None)
    return str(val) if val is not None else "null"


def stratified_group_kfold(
    records: Sequence[AmendementRecord],
    label_attr: str = "label_art40",
    n_splits: int = 5,
    seed: int = 42,
) -> list[tuple[list[AmendementRecord], list[AmendementRecord]]]:
    """Découpe en `n_splits` folds stratifiés et strictement groupés par `dossier_ref`.

    Algorithme glouton équivalent à `sklearn.model_selection.StratifiedGroupKFold` :
    trie les dossiers par taille et déséquilibre décroissants (avec départage déterministe
    par `seed`), puis assigne chaque dossier entier au fold minimisant la déviation
    de distribution des classes et de taille.
    """
    if n_splits < 2:
        raise ValueError("n_splits doit être >= 2.")
    _require_valid_dossier_refs(records)

    groups = _group_records_by_dossier(records)
    if len(groups) < n_splits:
        raise ValueError(
            f"Nombre de dossiers ({len(groups)}) inférieur à n_splits ({n_splits})."
        )

    rng = random.Random(seed)
    group_ids = sorted(groups.keys())
    rng.shuffle(group_ids)

    total_counts: Counter[str] = Counter()
    group_counts: dict[str, Counter[str]] = {}
    for gid in group_ids:
        cnt = Counter(_label_key(r, label_attr) for r in groups[gid])
        group_counts[gid] = cnt
        total_counts.update(cnt)

    # Priorité aux groupes volumineux et porteurs de classes minoritaires.
    n_total = max(1, len(records))
    target_ratio = {k: v / n_total for k, v in total_counts.items()}

    def _group_priority(gid: str) -> tuple[float, int]:
        cnt = group_counts[gid]
        size = sum(cnt.values())
        rarity = sum(cnt[k] / max(1, total_counts[k]) for k in cnt)
        return (rarity, size)

    ordered_gids = sorted(group_ids, key=_group_priority, reverse=True)

    fold_counts: list[Counter[str]] = [Counter() for _ in range(n_splits)]
    fold_sizes: list[int] = [0] * n_splits
    fold_groups: list[list[str]] = [[] for _ in range(n_splits)]

    target_fold_size = n_total / n_splits

    for gid in ordered_gids:
        cnt = group_counts[gid]
        size = sum(cnt.values())

        best_fold = 0
        best_cost = float("inf")

        for f in range(n_splits):
            # Coût combinant écart de proportion par classe et écart de taille du fold.
            new_size = fold_sizes[f] + size
            class_cost = 0.0
            for cls_key, cls_total in total_counts.items():
                expected = cls_total / n_splits
                observed = fold_counts[f][cls_key] + cnt[cls_key]
                class_cost += ((observed - expected) / max(1.0, expected)) ** 2
            size_cost = ((new_size - target_fold_size) / max(1.0, target_fold_size)) ** 2
            # Petite pondération supplémentaire pour les classes rares.
            minority_bonus = sum(
                (1.0 - target_ratio[k]) * (fold_counts[f][k] / max(1, total_counts[k]))
                for k in cnt
            )
            cost = class_cost + 0.5 * size_cost + 0.1 * minority_bonus
            if cost < best_cost:
                best_cost = cost
                best_fold = f

        fold_groups[best_fold].append(gid)
        fold_counts[best_fold].update(cnt)
        fold_sizes[best_fold] += size

    folds: list[tuple[list[AmendementRecord], list[AmendementRecord]]] = []
    for f in range(n_splits):
        val_gids = set(fold_groups[f])
        val_recs = [r for gid in sorted(val_gids) for r in groups[gid]]
        train_recs = [r for gid in sorted(groups.keys()) if gid not in val_gids for r in groups[gid]]
        folds.append((train_recs, val_recs))

    return folds


def split_train_val_test(
    records: Sequence[AmendementRecord],
    label_attr: str = "label_art40",
    val_ratio: float = 0.15,
    test_ratio: float = 0.15,
    seed: int = 42,
) -> dict[str, list[AmendementRecord]]:
    """Découpe en `train` / `val` / `test` strictement groupé par `dossier_ref`."""
    if not (0.0 < val_ratio < 0.5 and 0.0 < test_ratio < 0.5 and val_ratio + test_ratio < 0.8):
        raise ValueError("Ratios val/test invalides.")
    _require_valid_dossier_refs(records)

    groups = _group_records_by_dossier(records)
    if len(groups) < 3:
        raise ValueError(f"Au moins 3 dossiers distincts requis pour train/val/test (reçu : {len(groups)}).")

    n_splits = max(3, min(len(groups), round(1.0 / test_ratio)))
    folds = stratified_group_kfold(records, label_attr=label_attr, n_splits=n_splits, seed=seed)

    # Fold 0 -> test, fold 1 -> val, reste -> train (sans aucune intersection de dossier_ref)
    test_gids = {r.dossier_ref for r in folds[0][1]}
    val_gids = {r.dossier_ref for r in folds[1][1]}

    splits: dict[str, list[AmendementRecord]] = {"train": [], "val": [], "test": []}
    for rec in records:
        if rec.dossier_ref in test_gids:
            splits["test"].append(rec)
        elif rec.dossier_ref in val_gids:
            splits["val"].append(rec)
        else:
            splits["train"].append(rec)

    verify_no_dossier_leakage(splits)
    return splits


def temporal_dossier_split(
    records: Sequence[AmendementRecord],
    label_attr: str = "label_art40",
    test_ratio: float = 0.20,
    val_ratio: float = 0.15,
    cutoff_date: Optional[str] = None,
    seed: int = 42,
) -> dict[str, list[AmendementRecord]]:
    """Hold-out temporel : dossiers les plus récents en `test`, le reste en `train`/`val`."""
    _require_valid_dossier_refs(records)
    groups = _group_records_by_dossier(records)
    if len(groups) < 3:
        raise ValueError(f"Au moins 3 dossiers distincts requis pour le hold-out temporel (reçu : {len(groups)}).")

    # Date représentative d'un dossier = date de dépôt maximale de ses amendements.
    dossier_dates: dict[str, str] = {}
    for gid, recs in groups.items():
        dates = [r.date_depot for r in recs if r.date_depot]
        dossier_dates[gid] = max(dates) if dates else ""

    sorted_gids = sorted(groups.keys(), key=lambda g: (dossier_dates[g], g))

    if cutoff_date:
        test_gids = {g for g in sorted_gids if dossier_dates[g] and dossier_dates[g] >= cutoff_date}
        older_gids = [g for g in sorted_gids if g not in test_gids]
    else:
        n_test = max(1, round(len(sorted_gids) * test_ratio))
        test_gids = set(sorted_gids[-n_test:])
        older_gids = sorted_gids[:-n_test]

    if not test_gids or len(older_gids) < 2:
        raise ValueError("Découpage temporel impossible : effectifs insuffisants.")

    older_records = [r for g in older_gids for r in groups[g]]
    n_val_folds = max(2, min(len(older_gids), round(1.0 / val_ratio)))
    val_folds = stratified_group_kfold(older_records, label_attr=label_attr, n_splits=n_val_folds, seed=seed)
    val_gids = {r.dossier_ref for r in val_folds[0][1]}

    splits: dict[str, list[AmendementRecord]] = {"train": [], "val": [], "test": []}
    for rec in records:
        if rec.dossier_ref in test_gids:
            splits["test"].append(rec)
        elif rec.dossier_ref in val_gids:
            splits["val"].append(rec)
        else:
            splits["train"].append(rec)

    verify_no_dossier_leakage(splits)
    return splits


def verify_no_dossier_leakage(splits: Mapping[str, Sequence[AmendementRecord]]) -> None:
    """Vérifie l'absence totale de fuite de `dossier_ref` et de `text_sha256` entre splits."""
    names = list(splits.keys())
    dossier_sets = {name: {r.dossier_ref for r in splits[name] if r.dossier_ref} for name in names}
    sha_sets = {name: {r.text_sha256 for r in splits[name] if r.text_sha256} for name in names}

    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            a, b = names[i], names[j]
            dossier_overlap = dossier_sets[a] & dossier_sets[b]
            if dossier_overlap:
                raise AssertionError(
                    f"Data leakage détecté sur dossierRef entre '{a}' et '{b}' : "
                    f"{sorted(dossier_overlap)[:5]}"
                )
            sha_overlap = sha_sets[a] & sha_sets[b]
            if sha_overlap:
                raise AssertionError(
                    f"Data leakage textuel (SHA-256) détecté entre '{a}' et '{b}' : "
                    f"{len(sha_overlap)} doublon(s)"
                )
