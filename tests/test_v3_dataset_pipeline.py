"""Tests unitaires du pipeline dataset Open Data AN V3 (Issue #34).

100 % local / CPU, sans réseau ni dépendance GPU (`torch`, `transformers`, etc.).
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from ml import (
    AmendementRecord,
    assign_labels_and_audit,
    benchmark_v2_baselines,
    brier_score,
    build_dossier_index,
    build_textes_index,
    deduplicate_records,
    evaluate_predictions,
    expected_calibration_error,
    f1_minority,
    ingest_amendements,
    is_valid_dossier_ref,
    parse_amendement_raw,
    pr_auc,
    precision_at_recall,
    recall_at_precision,
    run_dataset_pipeline,
    score_art40_v2_baseline,
    split_train_val_test,
    stratified_group_kfold,
    temporal_dossier_split,
    verify_no_dossier_leakage,
)
from ml.schema import (
    LABEL_SOURCE_EXCLUDED_CENSURE,
    LABEL_SOURCE_EXCLUDED_GOUV,
    LABEL_SOURCE_EXCLUDED_RETRAIT,
    LABEL_SOURCE_OFFICIAL_AN,
)


def _make_dossier_dict(
    dossier_uid: str,
    titre: str,
    texte_refs: list[str],
    *,
    as_single_acte: bool = False,
    commission: str = "PO59048",
) -> dict:
    """Construit un dossier législatif AN réaliste avec variantes dict/list."""
    actes = [
        {
            "codeActe": "AN1-COM-FOND",
            "dateActe": "2026-01-10T00:00:00.000+01:00",
            "organeRef": commission,
            "texteAssocieRef": texte_refs[0],
        }
    ]
    if len(texte_refs) > 1:
        actes.append(
            {
                "codeActe": "AN1-DEBATS",
                "dateActe": "2026-02-01T00:00:00.000+01:00",
                "actesLegislatifs": {
                    "acteLegislatif": {
                        "codeActe": "AN1-DEBATS-NOM",
                        "texteAdopteRef": texte_refs[1],
                    }
                },
            }
        )
    inner = actes[0] if as_single_acte and len(actes) == 1 else actes
    return {
        "dossierParlementaire": {
            "uid": dossier_uid,
            "legislature": "17",
            "titreDossier": {"titre": titre},
            "actesLegislatifs": {"acteLegislatif": inner},
        }
    }


def _make_amendement_dict(
    uid: str,
    texte_ref: str,
    dispositif: str,
    expose: str = "Exposé sommaire détaillé de l'amendement parlementaire.",
    *,
    type_auteur: str = "Député",
    etat_code: str = "DI",
    etat_libelle: str = "Discuté",
    sous_etat_code: str = "",
    sous_etat_libelle: str = "",
    sort: dict | str | None = None,
    soumis_art40: bool | None = None,
    cartouche: str = "",
    date_depot: str = "2026-01-15",
    id_discussion: str = "",
    examen_ref: str = "EXANR5L17-PO59048-1",
    parent_ref: str = "",
) -> dict:
    disc = {"idDiscussion": id_discussion} if id_discussion else None
    return {
        "amendement": {
            "uid": uid,
            "texteLegislatifRef": texte_ref,
            "examenRef": examen_ref,
            "amendementParentRef": parent_ref,
            "discussionIdentique": disc,
            "pointeurFragmentTexte": {
                "division": {
                    "titre": "Article 1er",
                    "articleDesignationCourte": "ART. 1ER",
                }
            },
            "signataires": {
                "auteur": {"typeAuteur": type_auteur},
                "libelle": "M. Test" if type_auteur != "Gouvernement" else "Le Gouvernement",
            },
            "corps": {
                "cartoucheInformatif": cartouche,
                "contenuAuteur": {
                    "dispositif": dispositif,
                    "exposeSommaire": expose,
                },
            },
            "cycleDeVie": {
                "dateDepot": date_depot,
                "soumisArticle40": soumis_art40,
                "etatDesTraitements": {
                    "etat": {"code": etat_code, "libelle": etat_libelle},
                    "sousEtat": {"code": sous_etat_code, "libelle": sous_etat_libelle},
                },
                "sort": sort if sort is not None else {"code": "REJ", "libelle": "Rejeté"},
            },
        }
    }


def _make_record(
    uid: str,
    dossier_ref: str,
    dispositif: str = "Instituer un crédit d'impôt en faveur des communes rurales.",
    *,
    date_depot: str = "2026-01-10",
    label_art40: int | None = 0,
    label_art45: int | None = 0,
    id_discussion: str = "",
    est_gouvernement: bool = False,
    organe_ref: str = "PO59048",
) -> AmendementRecord:
    raw = _make_amendement_dict(
        uid=uid,
        texte_ref="PRJLANR5L17B0001",
        dispositif=f"<p>{dispositif}</p>",
        expose="Exposé sommaire unique pour " + uid + " afin de différencier le SHA.",
        type_auteur="Gouvernement" if est_gouvernement else "Député",
        date_depot=date_depot,
        id_discussion=id_discussion,
    )["amendement"]
    raw["dossierRef"] = dossier_ref
    rec = parse_amendement_raw(raw)
    rec.organe_ref = organe_ref
    rec.label_art40 = label_art40
    rec.label_art45 = label_art45
    return rec


def test_dossier_index_and_canonical_resolution_no_silent_fallback(tmp_path: Path) -> None:
    dossiers_file = tmp_path / "dossiers.json"
    dossiers_file.write_text(
        json.dumps(
            [
                _make_dossier_dict(
                    "DLR5L17N50001",
                    "Projet de loi finances test",
                    ["PRJLANR5L17B1001", "PRJLANR5L17B1002"],
                ),
                _make_dossier_dict(
                    "DLR5L17N50002",
                    "Proposition de loi santé",
                    ["PIONANR5L17B2001"],
                    as_single_acte=True,
                ),
            ]
        ),
        encoding="utf-8",
    )
    textes_file = tmp_path / "textes.json"
    textes_file.write_text(
        json.dumps(
            {
                "document": {
                    "uid": "PRJLANR5L17B1001",
                    "titres": {"titrePrincipal": "Loi de finances pour 2027"},
                    "exposeMotifs": "<p>Exposé des motifs budgétaire complet.</p>",
                }
            }
        ),
        encoding="utf-8",
    )

    dossier_index = build_dossier_index(dossiers_file)
    textes_index = build_textes_index(textes_file)

    assert dossier_index["PRJLANR5L17B1001"].dossier_ref == "DLR5L17N50001"
    assert dossier_index["PRJLANR5L17B1002"].dossier_ref == "DLR5L17N50001"
    assert dossier_index["PIONANR5L17B2001"].dossier_ref == "DLR5L17N50002"
    assert textes_index["PRJLANR5L17B1001"].titre == "Loi de finances pour 2027"

    # Deux lectures distinctes pointent vers le même dossierRef canonique
    rec_l1 = parse_amendement_raw(
        _make_amendement_dict("AMANR5L17PO59048B1001P0D1N000001", "PRJLANR5L17B1001", "Modifier l'article 1er.")["amendement"],
        dossier_index=dossier_index,
        textes_index=textes_index,
    )
    rec_l2 = parse_amendement_raw(
        _make_amendement_dict("AMANR5L17PO838901B1002P0D1N000002", "PRJLANR5L17B1002", "Modifier l'article 2.")["amendement"],
        dossier_index=dossier_index,
        textes_index=textes_index,
    )
    assert rec_l1.dossier_ref == "DLR5L17N50001"
    assert rec_l2.dossier_ref == "DLR5L17N50001"
    assert rec_l1.texte_loi_titre == "Loi de finances pour 2027"

    # Jamais de fallback silencieux sur texteLegislatifRef si absent de l'index
    rec_unknown = parse_amendement_raw(
        _make_amendement_dict("AMANR5L17PO59048B9999P0D1N000003", "PRJLANR5L17B9999", "Modifier l'article 3.")["amendement"],
        dossier_index=dossier_index,
    )
    assert rec_unknown.dossier_ref == ""
    assert not is_valid_dossier_ref(rec_unknown.dossier_ref)


def test_ingestion_zip_full_text_untruncated_and_cycle_de_vie(tmp_path: Path) -> None:
    long_expose = "<p>" + ("Argumentaire juridique complet. " * 80) + "</p>"
    assert len(long_expose) > 1200

    zip_path = tmp_path / "amendements_17.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr(
            "json/AM01.json",
            json.dumps(
                _make_amendement_dict(
                    "AMANR5L17PO59048B1001P0D1N000010",
                    "PRJLANR5L17B1001",
                    "<p>Après l'alinéa 3, insérer un alinéa créant un crédit d'impôt.</p>",
                    expose=long_expose,
                    sort="Irrecevable (Art. 40)",
                    soumis_art40=True,
                    cartouche="Déclaré irrecevable au titre de l'article 40 de la Constitution.",
                    date_depot="2026-03-14T09:00:00Z",
                    parent_ref="AMANR5L17PO59048B1001P0D1N000001",
                )
            ),
        )

    records = ingest_amendements(zip_path)
    assert len(records) == 1
    rec = records[0]
    assert len(rec.expose_sommaire_clean) > 2000  # Aucune troncature à 1 200 car.
    assert rec.soumis_article_40 is True
    assert rec.date_depot == "2026-03-14"
    assert rec.amendement_parent_ref == "AMANR5L17PO59048B1001P0D1N000001"
    assert rec.sort_libelle == "Irrecevable (Art. 40)"
    assert "article 40" in rec.cartouche_informatif.lower()


def test_assign_labels_and_censure_audit() -> None:
    # 1. Irrecevable Art. 40 avec dispositif vide -> censure AN (exclu, jamais 0)
    r_censure = parse_amendement_raw(
        _make_amendement_dict(
            "AM_CENSURE",
            "PRJLANR5L17B1001",
            "",
            expose="",
            etat_code="IRR",
            etat_libelle="Irrecevable",
            sous_etat_code="IRR40",
            sous_etat_libelle="Irrecevable (Art. 40)",
            cartouche="Irrecevable au titre de l'article 40 avant distribution.",
        )["amendement"]
    )
    # 2. Irrecevable Art. 40 avec dispositif complet -> label_art40 = 1
    r_pos40 = parse_amendement_raw(
        _make_amendement_dict(
            "AM_POS40",
            "PRJLANR5L17B1001",
            "<p>Il est créé un fonds national doté de 500 millions d'euros à la charge de l'État.</p>",
            etat_code="IRR",
            etat_libelle="Irrecevable",
            sous_etat_code="IRR40",
            sous_etat_libelle="Irrecevable Art. 40",
        )["amendement"]
    )
    # 3. Amendement Gouvernement -> exclu Art. 40, conservé Art. 45
    r_gouv = parse_amendement_raw(
        _make_amendement_dict(
            "AM_GOUV",
            "PRJLANR5L17B1001",
            "<p>Le Gouvernement procède à un ajustement budgétaire sur l'article 2.</p>",
            type_auteur="Gouvernement",
            etat_code="DI",
            etat_libelle="Discuté",
            sort={"code": "AD", "libelle": "Adopté"},
        )["amendement"]
    )
    # 4. Retrait non qualifié -> exclu (jamais 0)
    r_retrait = parse_amendement_raw(
        _make_amendement_dict(
            "AM_RETRAIT",
            "PRJLANR5L17B1001",
            "<p>Rédiger ainsi l'alinéa 2 de l'article 4 du présent projet de loi.</p>",
            etat_code="RT",
            etat_libelle="Retiré",
            sort={"code": "RT", "libelle": "Retiré"},
        )["amendement"]
    )
    # 5. Examiné négatif -> 0 sur Art. 40 et Art. 45
    r_neg = parse_amendement_raw(
        _make_amendement_dict(
            "AM_NEG",
            "PRJLANR5L17B1001",
            "<p>Substituer aux mots : 'deux ans' les mots : 'trois ans' à l'alinéa premier.</p>",
            etat_code="DI",
            etat_libelle="Discuté",
            sort={"code": "REJ", "libelle": "Rejeté"},
        )["amendement"]
    )
    # 6. Cavalier législatif Art. 45 -> label_art45 = 1
    r_pos45 = parse_amendement_raw(
        _make_amendement_dict(
            "AM_POS45",
            "PRJLANR5L17B1001",
            "<p>Le code rural est modifié afin d'introduire un dispositif hors sujet.</p>",
            etat_code="IRR",
            etat_libelle="Irrecevable",
            sous_etat_code="IRR45",
            sous_etat_libelle="Irrecevable (Art. 45 - cavalier législatif)",
        )["amendement"]
    )

    audit = assign_labels_and_audit([r_censure, r_pos40, r_gouv, r_retrait, r_neg, r_pos45])

    assert r_censure.est_censure_an is True
    assert r_censure.label_art40 is None
    assert r_censure.label_art45 is None
    assert r_censure.label_art40_source == LABEL_SOURCE_EXCLUDED_CENSURE
    assert audit.censure_an_count == 1
    assert audit.censure_an_art40_count == 1

    assert r_pos40.label_art40 == 1
    assert r_pos40.label_art40_source == LABEL_SOURCE_OFFICIAL_AN

    assert r_gouv.label_art40 is None
    assert r_gouv.label_art40_source == LABEL_SOURCE_EXCLUDED_GOUV
    assert r_gouv.label_art45 == 0

    assert r_retrait.label_art40 is None
    assert r_retrait.label_art40_source == LABEL_SOURCE_EXCLUDED_RETRAIT
    assert r_retrait.label_art45 is None
    assert audit.retraits_non_qualifies_count == 1

    assert r_neg.label_art40 == 0
    assert r_neg.label_art45 == 0

    assert r_pos45.label_art45 == 1
    assert r_pos45.label_art45_source == LABEL_SOURCE_OFFICIAL_AN


def test_deduplication_exact_discussion_and_near_duplicate() -> None:
    base_text = (
        "Supprimer les mots relatifs à la dérogation temporaire prévue au deuxième alinéa "
        "de l'article quatre du présent projet de loi pour les entreprises du secteur agricole."
    )
    r1 = _make_record("AM_1", "DLR5L17N10001", dispositif=base_text, label_art40=1)
    r1.expose_sommaire_clean = "Exposé sommaire identique."

    # Doublon exact (même dispositif + même exposé)
    r2 = _make_record("AM_2", "DLR5L17N10002", dispositif=base_text, label_art40=None)
    r2.expose_sommaire_clean = "Exposé sommaire identique."
    r2.text_sha256 = r1.text_sha256

    # Doublon via discussionIdentique
    r3 = _make_record("AM_3", "DLR5L17N10001", dispositif="Texte différent mais lié.", id_discussion="DISC_42")
    r4 = _make_record("AM_4", "DLR5L17N10001", dispositif="Autre variante identique officielle.", id_discussion="DISC_42")

    # Quasi-doublon (1 mot changé sur un texte long -> Jaccard élevé)
    near_text = (
        "Supprimer les mots relatifs à la dérogation temporaire prévue au deuxième alinéa "
        "de l'article quatre du présent projet de loi pour les entreprises du secteur viticole."
    )
    r5 = _make_record("AM_5", "DLR5L17N10003", dispositif=near_text, label_art40=0)
    r5.expose_sommaire_clean = "Exposé sommaire identique."

    # Enregistrement distinct
    r6 = _make_record(
        "AM_6",
        "DLR5L17N10004",
        dispositif="Créer un observatoire national indépendant de la qualité de l'eau potable en milieu rural.",
        label_art40=0,
    )

    kept, stats = deduplicate_records([r1, r2, r3, r4, r5, r6], similarity_threshold=0.80)
    kept_uids = {r.uid for r in kept}
    assert "AM_1" in kept_uids  # Représentant labellisé prioritaire
    assert "AM_2" not in kept_uids
    assert stats.removed_exact_sha256 == 1
    assert stats.removed_discussion_identique == 1
    assert "AM_5" not in kept_uids
    assert stats.removed_near_duplicate == 1
    assert "AM_6" in kept_uids


def test_split_anti_leakage_group_kfold_and_temporal() -> None:
    records: list[AmendementRecord] = []
    for i in range(10):
        dossier = f"DLR5L17N6000{i}"
        date = f"2026-0{(i % 9) + 1}-15"
        for j in range(3):
            uid = f"AM_{i}_{j}"
            lbl = 1 if (i + j) % 4 == 0 else 0
            records.append(
                _make_record(
                    uid,
                    dossier,
                    dispositif=f"Disposition législative unique numéro {i} paragraphe {j} sur le sujet {i * 7 + j}.",
                    date_depot=date,
                    label_art40=lbl,
                )
            )

    folds = stratified_group_kfold(records, label_attr="label_art40", n_splits=5, seed=42)
    assert len(folds) == 5
    for train_f, val_f in folds:
        assert not ({r.dossier_ref for r in train_f} & {r.dossier_ref for r in val_f})

    splits = split_train_val_test(records, label_attr="label_art40", val_ratio=0.2, test_ratio=0.2, seed=42)
    verify_no_dossier_leakage(splits)
    assert set(splits.keys()) == {"train", "val", "test"}
    assert sum(len(v) for v in splits.values()) == len(records)

    temp_splits = temporal_dossier_split(records, label_attr="label_art40", test_ratio=0.2, val_ratio=0.2, seed=42)
    verify_no_dossier_leakage(temp_splits)
    max_train_date = max(r.date_depot for r in temp_splits["train"])
    min_test_date = min(r.date_depot for r in temp_splits["test"])
    assert min_test_date >= max_train_date

    # Détection d'une fuite volontaire
    bad_splits = {
        "train": [records[0]],
        "test": [records[1]],  # Même dossier_ref DLR5L17N60000
    }
    with pytest.raises(AssertionError, match="Data leakage détecté"):
        verify_no_dossier_leakage(bad_splits)

    # Rejet des records sans dossierRef canonique
    bad_rec = _make_record("AM_BAD", "PRJLANR5L17B1641")
    with pytest.raises(ValueError, match="dossierRef canonique"):
        split_train_val_test([bad_rec, records[0], records[3]])


def test_metrics_and_v2_baselines() -> None:
    y_true = [1, 1, 0, 0, 0]
    y_score = [0.9, 0.8, 0.4, 0.2, 0.1]

    assert pr_auc(y_true, y_score) == pytest.approx(1.0)
    f1_res = f1_minority(y_true, y_score, threshold=0.5)
    assert f1_res["f1"] == pytest.approx(1.0)
    assert recall_at_precision(y_true, y_score, min_precision=0.70) == pytest.approx(1.0)
    assert precision_at_recall(y_true, y_score, min_recall=0.80) == pytest.approx(1.0)
    assert brier_score(y_true, y_score) < 0.06
    assert 0.0 <= expected_calibration_error(y_true, y_score, n_bins=5) < 0.25

    metrics = evaluate_predictions("test_task", y_true, y_score, threshold=0.5)
    assert metrics.n_positives == 2
    assert metrics.n_negatives == 3

    # Baseline Art. 40 V2 : risque sans gage -> 1.0, Gouvernement -> 0.0
    r_risk = _make_record(
        "AM_RISK",
        "DLR5L17N70001",
        dispositif="Il est institué un crédit d'impôt de 20 % en faveur des associations sportives.",
        label_art40=1,
    )
    r_gouv = _make_record(
        "AM_GOUV",
        "DLR5L17N70001",
        dispositif="Il est institué un crédit d'impôt de 20 % en faveur des associations sportives.",
        est_gouvernement=True,
        label_art40=None,
    )
    r_safe = _make_record(
        "AM_SAFE",
        "DLR5L17N70002",
        dispositif="Remplacer le mot : 'mois' par le mot : 'trimestre' à l'alinéa 1er.",
        label_art40=0,
    )
    assert score_art40_v2_baseline(r_risk) == 1.0
    assert score_art40_v2_baseline(r_gouv) == 0.0
    assert score_art40_v2_baseline(r_safe) == 0.0

    bench = benchmark_v2_baselines([r_risk, r_safe])
    assert bench["art40_v2_deterministe"]["pr_auc"] == pytest.approx(1.0)


def test_run_dataset_pipeline_end_to_end(tmp_path: Path) -> None:
    dossiers = []
    amendements = []
    for i in range(6):
        d_uid = f"DLR5L17N8000{i}"
        t_ref = f"PRJLANR5L17B800{i}"
        dossiers.append(_make_dossier_dict(d_uid, f"Loi de test numéro {i}", [t_ref]))
        for j in range(2):
            is_pos = (i + j) % 3 == 0
            dispo = (
                f"<p>Créer un crédit d'impôt exceptionnel pour le secteur {i} variante {j}.</p>"
                if is_pos
                else f"<p>Ajuster le délai d'application prévu à l'article {i + 1} paragraphe {j + 1}.</p>"
            )
            amendements.append(
                _make_amendement_dict(
                    f"AMANR5L17PO59048B800{i}P0D1N00000{j}",
                    t_ref,
                    dispo,
                    expose=f"Exposé détaillé dossier {i} amendement {j}.",
                    etat_code="IRR" if is_pos else "DI",
                    etat_libelle="Irrecevable" if is_pos else "Discuté",
                    sous_etat_code="IRR40" if is_pos else "",
                    sous_etat_libelle="Irrecevable (Art. 40)" if is_pos else "",
                    date_depot=f"2026-0{i + 1}-12",
                )
            )

    dossiers_path = tmp_path / "dossiers.json"
    amend_path = tmp_path / "amendements.json"
    out_dir = tmp_path / "out"
    dossiers_path.write_text(json.dumps(dossiers), encoding="utf-8")
    amend_path.write_text(json.dumps(amendements), encoding="utf-8")

    manifest = run_dataset_pipeline(
        amendements_sources=amend_path,
        dossiers_sources=dossiers_path,
        output_dir=out_dir,
        label_attr="label_art40",
        val_ratio=0.2,
        test_ratio=0.2,
        seed=42,
    )

    assert (out_dir / "train.jsonl").is_file()
    assert (out_dir / "val.jsonl").is_file()
    assert (out_dir / "test.jsonl").is_file()
    assert (out_dir / "audit_report.json").is_file()
    assert (out_dir / "benchmark_v2.json").is_file()
    assert (out_dir / "dataset_manifest.json").is_file()
    assert sum(manifest["splits"]["counts"].values()) == 12
    assert manifest["audit"]["resolved_dossier_count"] == 12
    assert manifest["audit"]["unresolved_dossier_count"] == 0
