"""Package ML V3 (Bourbon.IA) — Pipeline dataset Open Data AN & évaluation (100 % CPU/local)."""

from ml.an_ingestion import (
    assign_labels_and_audit,
    build_dossier_index,
    build_textes_index,
    compute_text_sha256,
    ingest_amendements,
    is_valid_dossier_ref,
    parse_amendement_raw,
)
from ml.baselines import benchmark_v2_baselines, score_art40_v2_baseline, score_art45_v2_baseline
from ml.deduplication import deduplicate_records
from ml.metrics import (
    brier_score,
    evaluate_predictions,
    expected_calibration_error,
    f1_minority,
    pr_auc,
    precision_at_recall,
    recall_at_precision,
)
from ml.schema import AmendementRecord, AuditCensureReport, DedupStats, DossierInfo, TaskMetrics, TexteInfo
from ml.splitting import (
    split_train_val_test,
    stratified_group_kfold,
    temporal_dossier_split,
    verify_no_dossier_leakage,
)


def __getattr__(name: str):
    if name == "run_dataset_pipeline":
        from ml.pipeline import run_dataset_pipeline

        return run_dataset_pipeline
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

__all__ = [
    "AmendementRecord",
    "AuditCensureReport",
    "DedupStats",
    "DossierInfo",
    "TaskMetrics",
    "TexteInfo",
    "assign_labels_and_audit",
    "benchmark_v2_baselines",
    "build_dossier_index",
    "build_textes_index",
    "brier_score",
    "compute_text_sha256",
    "deduplicate_records",
    "evaluate_predictions",
    "expected_calibration_error",
    "f1_minority",
    "ingest_amendements",
    "is_valid_dossier_ref",
    "parse_amendement_raw",
    "pr_auc",
    "precision_at_recall",
    "recall_at_precision",
    "run_dataset_pipeline",
    "score_art40_v2_baseline",
    "score_art45_v2_baseline",
    "split_train_val_test",
    "stratified_group_kfold",
    "temporal_dossier_split",
    "verify_no_dossier_leakage",
]
