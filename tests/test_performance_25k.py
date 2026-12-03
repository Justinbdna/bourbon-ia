"""
tests/test_performance_25k.py — Tests de performance et de mise à l'échelle (25 000 amendements)
=================================================================================================
Valide :
  1. Le cache mémoire de `LegislativeRulesEngine` (1 seule ouverture SQLite pour N évaluations,
     protection contre la mutation externe, invalidation immédiate via `ingest_rules`).
  2. L'activation SQLite WAL (`PRAGMA journal_mode=WAL`) sur les stores persistants et le
     comportement sûr de `enable_sqlite_wal(..., read_only=True)` et `:memory:`.
  3. La pré-évaluation unique de `is_boilerplate_or_empty` dans `process_deterministic_sorting`
     (<= 2 appels par amendement au lieu de 8, résultats inchangés).
  4. Le benchmark automatisé de `classer_par_regles` sur 25 000 amendements réalistes en < 5.0 s.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from api import deterministic_engine
from api.deterministic_engine import ORGANE_SEANCE, process_deterministic_sorting
from api.schemas import EnrichedAmendment, StatutMecanique
from api.services.chrono_debunker import ChronoDebunkerStore
from api.services.deterministic_classifier import classer_par_regles
from api.services.hatvp_graph import HATVPGraphStore
from api.services.rag_store import PersistentRAGStore, enable_sqlite_wal
from api.services.rules_engine import LegislativeRulesEngine


def test_rules_engine_cache_and_invalidation(tmp_path: Path, monkeypatch):
    """Évaluer N amendements n'ouvre SQLite qu'une fois ; `ingest_rules` invalide le cache."""
    db_path = tmp_path / "bourbon_rag.db"
    engine = LegislativeRulesEngine(db_path=db_path, auto_seed=True)

    connect_calls = 0
    original_connect = engine._connect

    def spied_connect():
        nonlocal connect_calls
        connect_calls += 1
        return original_connect()

    monkeypatch.setattr(engine, "_connect", spied_connect)

    # Le premier evaluate_amendment déclenche 1 lecture SQLite via _get_eval_rules -> list_rules
    for i in range(50):
        res = engine.evaluate_amendment(
            {
                "uid": f"AM-{i}",
                "numero": str(i + 1),
                "dispositif": f"À l'alinéa 2, substituer au mot : « sport » le mot : « culture {i} ».",
                "expose_sommaire": "Exposé sommaire conforme au texte.",
            },
            texte_loi_global="Projet de loi relatif au sport et à la culture.",
        )
        assert res["recevable"] is True

    assert connect_calls == 1, f"Attendu 1 seule ouverture SQLite, observé {connect_calls}"

    # Vérifie que muter le retour de list_rules() ne corrompt pas le cache interne
    rules_copy = engine.list_rules()
    assert connect_calls == 1
    rules_copy[0]["mots_cles_declencheurs"].append("mot_cle_corrompu")
    assert "mot_cle_corrompu" not in engine.list_rules()[0]["mots_cles_declencheurs"]

    # L'ingestion d'une nouvelle règle invalide le cache et s'applique immédiatement
    engine.ingest_rules([
        {
            "rule_id": "CUSTOM-PERF-001",
            "code_article": "Art. Test",
            "categorie": "Test Cache",
            "titre": "Motif interdit dynamique",
            "description": "Règle injectée après mise en cache.",
            "mots_cles_declencheurs": ["clause secrete interdit"],
            "severite": "BLOQUANTE",
        }
    ])
    assert connect_calls == 2  # 1 lecture initiale + 1 écriture ingest_rules

    res_new = engine.evaluate_amendment(
        {
            "uid": "AM-TRIGGER",
            "numero": "999",
            "dispositif": "Introduit une clause secrete interdit dans le texte.",
            "expose_sommaire": "Sport et culture.",
        },
        texte_loi_global="Projet de loi relatif au sport et à la culture.",
    )
    assert connect_calls == 3  # 1 rechargement après invalidation
    assert res_new["recevable"] is False
    assert "ALERTE_CUSTOM-PERF-001" in res_new["alertes"]

    # Les appels suivants réutilisent le nouveau cache sans rouvrir SQLite
    engine.evaluate_amendment(
        {
            "uid": "AM-TRIGGER-2",
            "numero": "1000",
            "dispositif": "Disposition simple sur le sport.",
            "expose_sommaire": "Culture.",
        },
        texte_loi_global="Projet de loi relatif au sport et à la culture.",
    )
    assert connect_calls == 3


def test_sqlite_wal_enabled_and_read_only_safe(tmp_path: Path):
    """Vérifie WAL sur base temporaire et l'innocuité en mode read_only ou :memory:."""
    db_path = tmp_path / "bourbon_rag.db"

    PersistentRAGStore(db_path=db_path)
    LegislativeRulesEngine(db_path=db_path, auto_seed=True)
    ChronoDebunkerStore(db_path=db_path, auto_seed=True)
    HATVPGraphStore(db_path=db_path, auto_seed=True)

    with sqlite3.connect(str(db_path)) as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert str(mode).lower() == "wal"

    # Mode read_only=True : ne doit pas activer WAL ni lever d'exception
    ro_db = tmp_path / "readonly_check.db"
    with sqlite3.connect(str(ro_db)) as conn:
        conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
        enable_sqlite_wal(conn, ro_db, read_only=True)
        ro_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert str(ro_mode).lower() != "wal"

    # Base :memory: : ne doit pas planter
    with sqlite3.connect(":memory:") as mem_conn:
        enable_sqlite_wal(mem_conn, ":memory:")
        mem_mode = mem_conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert str(mem_mode).lower() == "memory"


def test_deterministic_sorting_boilerplate_called_at_most_twice(monkeypatch):
    """
    `process_deterministic_sorting` produit les mêmes statuts tout en appelant
    `is_boilerplate_or_empty` au plus 2 fois par amendement (au lieu de 8).
    """
    amends = [
        EnrichedAmendment(
            amendement_uid="AM-1",
            numero_long="1",
            dispositif_raw="À l'alinéa 2, substituer au mot : « sport » le mot : « activité ».",
            article_vise="Article 1",
            auteur_ref="PA1",
        ),
        EnrichedAmendment(
            amendement_uid="AM-2",
            numero_long="2",
            dispositif_raw="À l'alinéa 2, substituer au mot : « sport » le mot : « activité ».",
            article_vise="Article 1",
            auteur_ref="PA2",
        ),
        EnrichedAmendment(
            amendement_uid="AM-3",
            numero_long="3",
            dispositif_raw="",
            article_vise="Article 2",
            auteur_ref="PA3",
        ),
        EnrichedAmendment(
            amendement_uid="AM-4",
            numero_long="4",
            dispositif_raw="Supprimer cet article.",
            article_vise="Article 3",
            auteur_ref="PA4",
            commission_ref=ORGANE_SEANCE,
        ),
        EnrichedAmendment(
            amendement_uid="AM-5",
            numero_long="5",
            dispositif_raw="À l'alinéa 4, compléter par les mots : « après avis simple ».",
            article_vise="Article 3",
            auteur_ref="PA5",
        ),
    ]

    calls = 0
    original_fn = deterministic_engine.is_boilerplate_or_empty

    def spied_boilerplate(text: str) -> bool:
        nonlocal calls
        calls += 1
        return original_fn(text)

    monkeypatch.setattr(deterministic_engine, "is_boilerplate_or_empty", spied_boilerplate)

    sorted_amends = process_deterministic_sorting(amends)
    assert calls <= 2 * len(amends), f"Trop d'appels boilerplate : {calls} > {2 * len(amends)}"

    by_uid = {a.amendement_uid: a for a in sorted_amends}
    assert by_uid["AM-1"].statut_mecanique == StatutMecanique.NOUVEAU
    assert by_uid["AM-2"].statut_mecanique == StatutMecanique.IDENTIQUE_MECANIQUE
    assert by_uid["AM-3"].statut_mecanique == StatutMecanique.ISOLE_MECANIQUE
    assert by_uid["AM-4"].statut_mecanique == StatutMecanique.SEANCE_PLENIERE
    assert by_uid["AM-5"].tombe_si_adoption is True
    assert by_uid["AM-5"].tombe_si_adoption_de == ["4"]


def test_benchmark_classer_par_regles_25000_amendements():
    """
    Benchmark automatisé sur 25 000 amendements réalistes variés :
    doit s'exécuter en < 5.0 s en Python pur et produire des groupes cohérents.
    """
    amendements: list[dict[str, object]] = []
    for i in range(25_000):
        art_num = (i % 50) + 1
        art = "PREMIER" if art_num == 1 else f"Article {art_num}"
        mod = i % 10
        if mod == 0:
            # Suppression d'article (tombants + discussion commune)
            disp = "Supprimer cet article." if i < 200 else f"Supprimer cet article (variante {i % 20})."
        elif mod == 1:
            # Rédaction globale d'article
            disp = f"Rédiger ainsi cet article : « Art. {art_num}. – Rédaction globale numéro {i % 150}. »"
        elif mod in (2, 3):
            # Collisions strictes d'alinéas & identiques
            disp = f"À l'alinéa {(i % 8) + 1}, substituer au montant : « 10 000 € » le montant : « {(i % 40) + 1} 000 € »."
        elif mod == 4:
            # Plages d'alinéas (Règle D)
            start = (i % 5) + 2
            disp = f"Supprimer les alinéas {start} à {start + 4}."
        elif mod == 5:
            # Identiques purs
            disp = "À l'alinéa 3, substituer aux mots : « dispositif identique de référence nationale » les mots : « dispositif adapté »."
        elif mod == 6:
            # Quasi-identiques / uniques par alinéa
            disp = f"Compléter l'alinéa {(i % 12) + 10} par les mots : « après avis de la commission compétente n° {i} »."
        elif mod == 7:
            # Quasi-identiques avec variation textuelle
            disp = f"À l'alinéa 2, après le mot : « sport », insérer les mots : « olympique et paralympique variante {i % 500} »."
        elif mod == 8:
            # Isolés sur alinéas uniques élevés
            disp = f"À l'alinéa {100 + (i // 50)}, supprimer les mots : « disposition spécifique isolée {i} »."
        else:
            # Sans dispositif opérationnel
            disp = ""

        amendements.append({
            "id": f"AM-25K-{i}",
            "numero": str(i + 1),
            "article": art,
            "dispositif": disp,
        })

    t0 = time.perf_counter()
    res = classer_par_regles(amendements, use_golden_reference=False)
    elapsed_s = time.perf_counter() - t0

    assert elapsed_s < 5.0, f"Benchmark 25k trop lent : {elapsed_s:.3f} s (seuil < 5.0 s)"
    assert res["statut"] == "success"
    assert res["total"] == 25_000
    assert len(res["amendements"]) == 25_000

    stats = res["statistiques"]
    assert stats["identiques"] + stats["discussions_communes"] + stats["isoles"] == 25_000
    assert stats["identiques"] > 0
    assert stats["discussions_communes"] > 0
    assert stats["isoles"] > 0

    for item in res["amendements"]:
        if item["statut"] == "Identique":
            assert item["groupe_conflit_id"] and item["groupe_conflit_id"].startswith("id_")
            assert item["cible_numero"] is not None
        elif item["statut"] == "Discussion commune":
            assert item["groupe_conflit_id"] and item["groupe_conflit_id"].startswith("dc_")
            assert item["cible_numero"] is not None
        else:
            assert item["statut"] == "Isolé"
            assert item["groupe_conflit_id"] is None
