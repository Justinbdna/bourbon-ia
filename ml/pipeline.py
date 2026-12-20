"""Orchestrateur CLI du pipeline dataset Open Data AN V3 (Issue #34)."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any, Optional, Sequence, Union

from ml.an_ingestion import (
    assign_labels_and_audit,
    build_dossier_index,
    build_textes_index,
    ingest_amendements,
    is_valid_dossier_ref,
)
from ml.baselines import benchmark_v2_baselines
from ml.deduplication import deduplicate_records
from ml.schema import AmendementRecord
from ml.splitting import split_train_val_test, temporal_dossier_split, verify_no_dossier_leakage

SourceLike = Union[str, Path]


def _write_jsonl(path: Path, records: Sequence[AmendementRecord]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha256()
    with path.open("w", encoding="utf-8") as fh:
        for rec in records:
            line = json.dumps(rec.to_dict(), ensure_ascii=False) + "\n"
            fh.write(line)
            h.update(line.encode("utf-8"))
    return h.hexdigest()


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)


def run_dataset_pipeline(
    amendements_sources: Union[SourceLike, Sequence[SourceLike]],
    dossiers_sources: Union[SourceLike, Sequence[SourceLike]],
    output_dir: SourceLike,
    textes_sources: Optional[Union[SourceLike, Sequence[SourceLike]]] = None,
    label_attr: str = "label_art40",
    similarity_threshold: float = 0.90,
    val_ratio: float = 0.15,
    test_ratio: float = 0.15,
    temporal_holdout: bool = False,
    cutoff_date: Optional[str] = None,
    seed: int = 42,
) -> dict[str, Any]:
    """Exécute le pipeline complet Open Data AN V3 et exporte les artefacts JSONL/JSON."""
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    # 1. Index de résolution canonique dossierRef + textes de loi
    dossier_index = build_dossier_index(dossiers_sources)
    textes_index = build_textes_index(textes_sources) if textes_sources else {}

    # 2. Ingestion complète (non tronquée)
    records = ingest_amendements(
        amendements_sources,
        dossier_index=dossier_index,
        textes_index=textes_index,
    )

    # 3. Labellisation officielle AN & audit du biais de censure
    audit_report = assign_labels_and_audit(records)

    # 4. Déduplication exacte (SHA-256 + discussionIdentique) & quasi-duplication
    deduped, dedup_stats = deduplicate_records(
        records,
        similarity_threshold=similarity_threshold,
    )

    # 5. Filtrage des amendements sans dossierRef canonique pour le split anti-leakage
    splittable = [r for r in deduped if is_valid_dossier_ref(r.dossier_ref)]
    dropped_unresolved = len(deduped) - len(splittable)

    # 6. Split strictement groupé par dossierRef + contrôle automatisé anti-leakage
    if temporal_holdout:
        splits = temporal_dossier_split(
            splittable,
            label_attr=label_attr,
            test_ratio=test_ratio,
            val_ratio=val_ratio,
            cutoff_date=cutoff_date,
            seed=seed,
        )
    else:
        splits = split_train_val_test(
            splittable,
            label_attr=label_attr,
            val_ratio=val_ratio,
            test_ratio=test_ratio,
            seed=seed,
        )
    verify_no_dossier_leakage(splits)

    # 7. Benchmark de référence des heuristiques déterministes V2
    benchmark = {
        "full_deduped": benchmark_v2_baselines(splittable),
        "test": benchmark_v2_baselines(splits["test"]),
    }

    # 8. Export JSONL & manifeste versionné
    split_hashes: dict[str, str] = {}
    split_counts: dict[str, int] = {}
    split_dossiers: dict[str, int] = {}
    for split_name, split_recs in splits.items():
        split_hashes[split_name] = _write_jsonl(out_path / f"{split_name}.jsonl", split_recs)
        split_counts[split_name] = len(split_recs)
        split_dossiers[split_name] = len({r.dossier_ref for r in split_recs})

    _write_json(out_path / "audit_report.json", audit_report.to_dict())
    _write_json(out_path / "benchmark_v2.json", benchmark)

    manifest: dict[str, Any] = {
        "version": "v3-dataset-pipeline-1.0",
        "split_strategy": "temporal_dossier_holdout" if temporal_holdout else "stratified_group_kfold",
        "label_attr": label_attr,
        "seed": seed,
        "similarity_threshold": similarity_threshold,
        "dossier_index_size": len(dossier_index),
        "textes_index_size": len(textes_index),
        "dropped_unresolved_dossier_after_dedup": dropped_unresolved,
        "audit": audit_report.to_dict(),
        "deduplication": dedup_stats.to_dict(),
        "splits": {
            "counts": split_counts,
            "dossier_counts": split_dossiers,
            "sha256": split_hashes,
        },
        "benchmark_v2": benchmark,
    }
    _write_json(out_path / "dataset_manifest.json", manifest)
    return manifest


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Pipeline dataset Open Data AN V3 (Art. 40 / Art. 45) — anti-leakage par dossierRef."
    )
    parser.add_argument("--amendements", nargs="+", required=True, help="Fichiers/dossiers/.zip d'amendements AN.")
    parser.add_argument("--dossiers", nargs="+", required=True, help="Fichiers/dossiers/.zip Dossiers_Legislatifs AN.")
    parser.add_argument("--textes", nargs="*", default=None, help="Fichiers/dossiers/.zip des textes de loi visés.")
    parser.add_argument("--output-dir", required=True, help="Répertoire de sortie pour train/val/test JSONL et rapports.")
    parser.add_argument("--label-attr", default="label_art40", choices=("label_art40", "label_art45"))
    parser.add_argument("--similarity-threshold", type=float, default=0.90)
    parser.add_argument("--val-ratio", type=float, default=0.15)
    parser.add_argument("--test-ratio", type=float, default=0.15)
    parser.add_argument("--temporal-holdout", action="store_true")
    parser.add_argument("--cutoff-date", default=None)
    parser.add_argument("--seed", type=int, default=42)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _build_parser().parse_args(argv)
    manifest = run_dataset_pipeline(
        amendements_sources=args.amendements,
        dossiers_sources=args.dossiers,
        output_dir=args.output_dir,
        textes_sources=args.textes or None,
        label_attr=args.label_attr,
        similarity_threshold=args.similarity_threshold,
        val_ratio=args.val_ratio,
        test_ratio=args.test_ratio,
        temporal_holdout=args.temporal_holdout,
        cutoff_date=args.cutoff_date,
        seed=args.seed,
    )
    print(json.dumps(manifest["splits"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
