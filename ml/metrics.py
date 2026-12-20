"""Métriques d'évaluation obligatoires V3 (classes déséquilibrées, hors accuracy seule)."""

from __future__ import annotations

from typing import Sequence

from ml.schema import TaskMetrics


def _check_lengths(y_true: Sequence[int], y_score: Sequence[float]) -> None:
    if len(y_true) != len(y_score):
        raise ValueError(f"Longueurs incohérentes : y_true={len(y_true)}, y_score={len(y_score)}.")


def pr_auc(y_true: Sequence[int], y_score: Sequence[float]) -> float:
    """Average Precision (PR-AUC) exacte en Python pur."""
    _check_lengths(y_true, y_score)
    n_pos = sum(1 for y in y_true if y == 1)
    if n_pos == 0:
        return 0.0

    # Tri par score décroissant ; en cas d'égalité, les négatifs ne gonflent pas la précision.
    pairs = sorted(zip(y_score, y_true), key=lambda p: p[0], reverse=True)
    tp = 0
    fp = 0
    ap = 0.0
    for _, y in pairs:
        if y == 1:
            tp += 1
            ap += tp / (tp + fp)
        else:
            fp += 1
    return ap / n_pos


def f1_minority(
    y_true: Sequence[int],
    y_score: Sequence[float],
    threshold: float = 0.5,
) -> dict[str, float | int]:
    """Précision, rappel, F1 de la classe positive (minoritaire) et matrice de confusion."""
    _check_lengths(y_true, y_score)
    tp = fp = tn = fn = 0
    for y, s in zip(y_true, y_score):
        pred = 1 if s >= threshold else 0
        if y == 1 and pred == 1:
            tp += 1
        elif y == 0 and pred == 1:
            fp += 1
        elif y == 0 and pred == 0:
            tn += 1
        else:
            fn += 1

    precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
    return {
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
    }


def _pr_curve_points(y_true: Sequence[int], y_score: Sequence[float]) -> list[tuple[float, float]]:
    """Retourne les couples `(precision, recall)` pour chaque seuil distinct."""
    n_pos = sum(1 for y in y_true if y == 1)
    if n_pos == 0:
        return []

    pairs = sorted(zip(y_score, y_true), key=lambda p: p[0], reverse=True)
    points: list[tuple[float, float]] = []
    tp = 0
    fp = 0
    idx = 0
    n = len(pairs)
    while idx < n:
        score = pairs[idx][0]
        while idx < n and pairs[idx][0] == score:
            if pairs[idx][1] == 1:
                tp += 1
            else:
                fp += 1
            idx += 1
        precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        recall = tp / n_pos
        points.append((precision, recall))
    return points


def recall_at_precision(
    y_true: Sequence[int],
    y_score: Sequence[float],
    min_precision: float = 0.70,
) -> float:
    """Rappel maximal atteint pour une précision >= `min_precision`."""
    _check_lengths(y_true, y_score)
    candidates = [r for p, r in _pr_curve_points(y_true, y_score) if p >= min_precision]
    return max(candidates) if candidates else 0.0


def precision_at_recall(
    y_true: Sequence[int],
    y_score: Sequence[float],
    min_recall: float = 0.80,
) -> float:
    """Précision maximale atteinte pour un rappel >= `min_recall`."""
    _check_lengths(y_true, y_score)
    candidates = [p for p, r in _pr_curve_points(y_true, y_score) if r >= min_recall]
    return max(candidates) if candidates else 0.0


def brier_score(y_true: Sequence[int], y_score: Sequence[float]) -> float:
    """Score de Brier (erreur quadratique moyenne des probabilités)."""
    _check_lengths(y_true, y_score)
    if not y_true:
        return 0.0
    total = 0.0
    for y, s in zip(y_true, y_score):
        p = max(0.0, min(1.0, float(s)))
        total += (p - float(y)) ** 2
    return total / len(y_true)


def expected_calibration_error(
    y_true: Sequence[int],
    y_score: Sequence[float],
    n_bins: int = 10,
) -> float:
    """Expected Calibration Error (ECE) avec `n_bins` intervalles uniformes sur [0, 1]."""
    _check_lengths(y_true, y_score)
    if not y_true or n_bins < 1:
        return 0.0

    bin_totals = [0] * n_bins
    bin_conf = [0.0] * n_bins
    bin_acc = [0.0] * n_bins

    for y, s in zip(y_true, y_score):
        p = max(0.0, min(1.0, float(s)))
        idx = min(n_bins - 1, int(p * n_bins))
        bin_totals[idx] += 1
        bin_conf[idx] += p
        bin_acc[idx] += float(y)

    n = len(y_true)
    ece = 0.0
    for i in range(n_bins):
        if bin_totals[i] == 0:
            continue
        avg_conf = bin_conf[i] / bin_totals[i]
        avg_acc = bin_acc[i] / bin_totals[i]
        ece += (bin_totals[i] / n) * abs(avg_acc - avg_conf)
    return ece


def evaluate_predictions(
    task_name: str,
    y_true: Sequence[int],
    y_score: Sequence[float],
    threshold: float = 0.5,
) -> TaskMetrics:
    """Agrège toutes les métriques obligatoires pour une tâche binaire (Art. 40 / Art. 45)."""
    _check_lengths(y_true, y_score)
    n_samples = len(y_true)
    n_pos = sum(1 for y in y_true if y == 1)
    n_neg = n_samples - n_pos
    prevalence = (n_pos / n_samples) if n_samples > 0 else 0.0

    f1_res = f1_minority(y_true, y_score, threshold=threshold)
    return TaskMetrics(
        task_name=task_name,
        n_samples=n_samples,
        n_positives=n_pos,
        n_negatives=n_neg,
        prevalence=round(prevalence, 6),
        pr_auc=round(pr_auc(y_true, y_score), 6),
        precision=round(float(f1_res["precision"]), 6),
        recall=round(float(f1_res["recall"]), 6),
        f1_minority=round(float(f1_res["f1"]), 6),
        tp=int(f1_res["tp"]),
        fp=int(f1_res["fp"]),
        tn=int(f1_res["tn"]),
        fn=int(f1_res["fn"]),
        recall_at_precision_70=round(recall_at_precision(y_true, y_score, 0.70), 6),
        precision_at_recall_80=round(precision_at_recall(y_true, y_score, 0.80), 6),
        brier_score=round(brier_score(y_true, y_score), 6),
        ece=round(expected_calibration_error(y_true, y_score, n_bins=10), 6),
        threshold=threshold,
    )
