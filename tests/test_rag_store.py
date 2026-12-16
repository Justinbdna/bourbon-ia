"""
tests/test_rag_store.py — Tests unitaires du Vector Store SQLite Persistant & Grounding Strict
==============================================================================================
Vérifie :
  1. L'ingestion de chunks et directives dans une base SQLite temporaire (`bourbon_rag.db`).
  2. La recherche par similarité cosinus (embeddings vectoriels) et le repli lexical BM25/TF-IDF.
  3. Le grounding strict anti-hallucination : retour explicite de
     `"Information non disponible dans les sources"` (`status == "no_source"`)
     lorsque la base est vide ou qu'aucun chunk n'atteint `min_score=0.45`.
  4. Les routes FastAPI `/api/v2/rag/status`, `/api/v2/rag/ingest` et `/api/v2/rag/query`.
"""

import os
import sys
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from api.index import app
from api.services.rag_store import (
    STRICT_NO_SOURCE_MESSAGE,
    PersistentRAGStore,
    cosine_similarity,
    query_rag,
)


def test_rag_store_empty_returns_strict_no_source(tmp_path: Path):
    """Sur une base SQLite vide, query_rag doit retourner 'Information non disponible dans les sources'."""
    db_file = tmp_path / "empty_rag.db"
    store = PersistentRAGStore(db_path=db_file)

    assert store.count_chunks() == 0
    res = query_rag("Quelles sont les règles de l'article 40 ?", store=store)

    assert res["status"] == "no_source"
    assert res["answer"] == STRICT_NO_SOURCE_MESSAGE
    assert res["message"] == STRICT_NO_SOURCE_MESSAGE
    assert res["results"] == []


def test_rag_store_ingest_and_lexical_fallback_search(tmp_path: Path):
    """Vérifie l'ingestion SQLite et le repli lexical BM25/TF-IDF au-dessus et en-dessous du seuil 0.45."""
    db_file = tmp_path / "lexical_rag.db"
    store = PersistentRAGStore(db_path=db_file)

    inserted = store.ingest_documents([
        {
            "doc_id": "CONST-1958",
            "titre": "Constitution de 1958",
            "article_ref": "Article 40",
            "source_type": "regle_irrecevabilite",
            "chunk_text": (
                "Les propositions et amendements formulés par les membres du Parlement ne sont pas recevables "
                "lorsque leur adoption aurait pour conséquence soit une diminution des ressources publiques, "
                "soit la création ou l'aggravation d'une charge publique."
            ),
        },
        {
            "doc_id": "32019L1937",
            "titre": "Directive Lanceurs d'alerte",
            "article_ref": "Article 19",
            "source_type": "directive_ue",
            "chunk_text": (
                "Les États membres prennent les mesures nécessaires pour interdire toute forme de représailles "
                "envers les auteurs de signalement."
            ),
        },
    ])

    assert inserted == 2
    assert store.count_chunks() == 2

    # 1. Requête pertinente -> doit dépasser min_score=0.45 et citer la source exacte
    hit = query_rag("irrecevabilité diminution des ressources publiques charge publique article 40", min_score=0.45, store=store)
    assert hit["status"] == "ok"
    assert len(hit["results"]) >= 1
    assert hit["results"][0]["doc_id"] == "CONST-1958"
    assert hit["results"][0]["article_ref"] == "Article 40"
    assert hit["results"][0]["score"] >= 0.45
    assert "[CONST-1958 · Article 40]" in hit["answer"]

    # 2. Requête hors-sujet -> aucun chunk >= 0.45 -> réponse stricte obligatoire
    miss = query_rag("exploration spatiale sur la planète Mars et propulsion nucléaire", min_score=0.45, store=store)
    assert miss["status"] == "no_source"
    assert miss["answer"] == STRICT_NO_SOURCE_MESSAGE
    assert miss["results"] == []


def test_rag_store_vector_cosine_similarity(tmp_path: Path, monkeypatch):
    """Vérifie le calcul de similarité cosinus lorsque des vecteurs d'embeddings locaux sont présents."""
    db_file = tmp_path / "vector_rag.db"
    store = PersistentRAGStore(db_path=db_file)

    assert abs(cosine_similarity([1.0, 0.0, 0.0], [1.0, 0.0, 0.0]) - 1.0) < 1e-6
    assert abs(cosine_similarity([1.0, 0.0, 0.0], [0.0, 1.0, 0.0]) - 0.0) < 1e-6

    store.ingest_chunk(
        doc_id="DOC-VEC-1",
        titre="Directive Test Vectoriel",
        article_ref="Article 1",
        source_type="directive_ue",
        chunk_text="Texte technique encadrant les réseaux électriques.",
        embedding=[0.9, 0.1, 0.0],
    )
    store.ingest_chunk(
        doc_id="DOC-VEC-2",
        titre="Autre Directive",
        article_ref="Article 2",
        source_type="directive_ue",
        chunk_text="Dispositions relatives à la pêche maritime.",
        embedding=[0.0, 0.1, 0.9],
    )

    # Simule un serveur d'embeddings local retournant un vecteur proche de DOC-VEC-1
    monkeypatch.setattr(store, "fetch_local_embedding", lambda text, timeout=2.0: [0.95, 0.05, 0.0])

    res = store.query_rag("question sémantique", top_k=1, min_score=0.80, try_remote_embedding=True)
    assert res["status"] == "ok"
    assert len(res["results"]) == 1
    assert res["results"][0]["doc_id"] == "DOC-VEC-1"
    assert res["results"][0]["score"] >= 0.95


def test_rag_fastapi_endpoints(tmp_path: Path, monkeypatch):
    """Vérifie les endpoints REST /api/v2/rag/status, /api/v2/rag/ingest et /api/v2/rag/query."""
    import api.services.rag_store as rs

    temp_store = PersistentRAGStore(db_path=tmp_path / "api_rag.db")
    temp_store.seed_default_corpus()
    monkeypatch.setattr(rs, "_DEFAULT_STORE", temp_store)

    client = TestClient(app)

    status_res = client.get("/api/v2/rag/status")
    assert status_res.status_code == 200
    assert status_res.json()["total_chunks"] >= 5

    ingest_res = client.post(
        "/api/v2/rag/ingest",
        json={
            "documents": [
                {
                    "doc_id": "REGLE-IRR-101",
                    "titre": "Jurisprudence Commission des Finances",
                    "article_ref": "Règle 101",
                    "source_type": "regle_irrecevabilite",
                    "chunk_text": "Un gage financier portant sur les tabacs ne peut compenser une création de dépense directe.",
                }
            ]
        },
    )
    assert ingest_res.status_code == 200
    assert ingest_res.json()["inserted_chunks"] == 1

    query_ok = client.post(
        "/api/v2/rag/query",
        json={"question": "gage financier tabacs création de dépense", "min_score": 0.45},
    )
    assert query_ok.status_code == 200
    assert query_ok.json()["status"] == "ok"
    assert query_ok.json()["results"][0]["doc_id"] == "REGLE-IRR-101"

    query_miss = client.post(
        "/api/v2/rag/query",
        json={"question": "recette traditionnelle du cassoulet toulousain", "min_score": 0.45},
    )
    assert query_miss.status_code == 200
    assert query_miss.json()["status"] == "no_source"
    assert query_miss.json()["answer"] == STRICT_NO_SOURCE_MESSAGE


def test_rag_store_auto_migration_and_fts5_sync(tmp_path: Path):
    """Vérifie la migration auto d'une ancienne base SQLite, la synchro FTS5 et delete_document."""
    import sqlite3

    db_file = tmp_path / "legacy_rag.db"
    with sqlite3.connect(str(db_file)) as conn:
        conn.execute(
            """
            CREATE TABLE rag_chunks (
                chunk_id TEXT PRIMARY KEY,
                doc_id TEXT NOT NULL,
                titre TEXT NOT NULL DEFAULT '',
                article_ref TEXT NOT NULL DEFAULT '',
                source_type TEXT NOT NULL DEFAULT 'general',
                chunk_text TEXT NOT NULL,
                embedding_json TEXT NOT NULL DEFAULT '[]',
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO rag_chunks (chunk_id, doc_id, titre, article_ref, source_type, chunk_text, embedding_json, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "legacy-1",
                "LEG-DOC-1",
                "Code de l'environnement",
                "Article L. 110-1",
                "loi",
                "La protection des espaces naturels et des ressources en eau constitue un objectif d'intérêt général.",
                "[]",
                "2025-01-01T00:00:00+00:00",
            ),
        )
        conn.commit()

    store = PersistentRAGStore(db_path=db_file)
    summary = store.list_sources_summary()
    assert summary["total_chunks"] == 1
    assert summary["fts5_enabled"] is True
    assert summary["sqlite_vec_enabled"] is False

    # Vérifie que les 5 nouvelles colonnes existent
    with sqlite3.connect(str(db_file)) as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(rag_chunks)").fetchall()}
        assert {"page_num", "section_path", "alinea_ref", "regle_id", "file_hash"}.issubset(cols)

    res = store.query_rag("protection des espaces naturels et ressources en eau", min_score=0.45)
    assert res["status"] == "ok"
    assert res["results"][0]["doc_id"] == "LEG-DOC-1"
    assert res["results"][0]["fts_rank"] == 1
    assert res["results"][0]["rrf_score"] > 0
    assert res["citation_verification"]["status"] == "VERIFIED"

    deleted = store.delete_document("LEG-DOC-1")
    assert deleted == 1
    assert store.count_chunks() == 0
    miss = store.query_rag("protection des espaces naturels", min_score=0.45)
    assert miss["status"] == "no_source"
    assert miss["citation_verification"]["status"] == "HORS_SOURCE_INSUFFISANTE"


def test_mcp_rechercher_sources_rag_non_regression(tmp_path: Path):
    """Vérifie la non-régression de l'outil MCP `rechercher_sources_rag` avec le store hybride."""
    import api.mcp_server as mcp_server

    db_file = tmp_path / "mcp_hybrid_rag.db"
    store = PersistentRAGStore(db_path=db_file)
    store.seed_default_corpus()

    hit = mcp_server.rechercher_sources_rag(
        "diminution des ressources publiques charge publique article 40",
        db_path=str(db_file),
    )
    assert hit["status"] == "ok"
    assert hit["results"][0]["doc_id"] == "CONST-1958"
    assert hit["citation_verification"]["all_verified"] is True

    miss = mcp_server.rechercher_sources_rag(
        "recette secrète de la bouillabaisse marseillaise",
        db_path=str(db_file),
    )
    assert miss["status"] == "no_source"
    assert miss["answer"] == STRICT_NO_SOURCE_MESSAGE


def test_rag_query_endpoint_auto_embeddings_with_env_endpoint(tmp_path: Path, monkeypatch):
    """Vérifie que POST /api/v2/rag/query active les embeddings auto ssi BOURBON_EMBEDDING_ENDPOINT est défini."""
    import api.services.rag_store as rs

    db_file = tmp_path / "auto_vec_api.db"
    monkeypatch.setenv("BOURBON_DB_PATH", str(db_file))
    monkeypatch.setenv("BOURBON_EMBEDDING_ENDPOINT", "http://127.0.0.1:1234/v1")
    temp_store = PersistentRAGStore(db_path=db_file)
    temp_store.ingest_chunk(
        doc_id="DOC-HYB-1",
        titre="Bourbon IA Assemblée nationale",
        article_ref="Slide 1",
        source_type="presentation",
        chunk_text="Bourbon IA assiste les administrateurs de l'Assemblée nationale sur les amendements.",
        embedding=[0.95, 0.05, 0.0],
    )
    monkeypatch.setattr(rs, "_DEFAULT_STORE", temp_store)

    captured_urls: list[str] = []

    class _FakeResp:
        status_code = 200

        def json(self):
            return {"data": [{"index": 0, "embedding": [0.96, 0.04, 0.0]}]}

    class _FakeClient:
        def __init__(self, timeout=5.0):
            self.timeout = timeout

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, headers=None, json=None):
            captured_urls.append(url)
            return _FakeResp()

    monkeypatch.setattr(rs.httpx, "Client", _FakeClient)

    client = TestClient(app)

    # 1. Sans try_remote_embedding dans le payload : auto-activé via BOURBON_EMBEDDING_ENDPOINT -> vec_score > 0
    res_auto = client.post(
        "/api/v2/rag/query",
        json={"question": "Bourbon IA amendements Assemblée nationale", "min_score": 0.45},
    )
    assert res_auto.status_code == 200
    body_auto = res_auto.json()
    assert body_auto["status"] == "ok"
    assert body_auto["results"][0]["doc_id"] == "DOC-HYB-1"
    assert body_auto["results"][0]["vec_score"] > 0.9
    assert body_auto["results"][0]["rrf_score"] > 0.02
    assert len(captured_urls) == 1
    assert captured_urls[0].endswith("/embeddings")

    # 2. Avec try_remote_embedding=False explicite : pas d'appel embeddings
    res_off = client.post(
        "/api/v2/rag/query",
        json={
            "question": "Bourbon IA amendements Assemblée nationale",
            "min_score": 0.45,
            "try_remote_embedding": False,
        },
    )
    assert res_off.status_code == 200
    assert res_off.json()["results"][0]["vec_score"] == 0.0
    assert len(captured_urls) == 1

    # 3. Sans BOURBON_EMBEDDING_ENDPOINT : désactivé par défaut -> zéro appel réseau
    monkeypatch.delenv("BOURBON_EMBEDDING_ENDPOINT", raising=False)
    res_no_env = client.post(
        "/api/v2/rag/query",
        json={"question": "Bourbon IA amendements Assemblée nationale", "min_score": 0.45},
    )
    assert res_no_env.status_code == 200
    assert res_no_env.json()["results"][0]["vec_score"] == 0.0
    assert len(captured_urls) == 1
