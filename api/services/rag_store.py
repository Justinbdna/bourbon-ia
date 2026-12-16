"""
api/services/rag_store.py — Vector Store SQLite Persistant & Grounding Strict Bourbon.IA
========================================================================================
Architecture 100 % souveraine et légère (sans dépendance lourde type PyTorch/Transformers) :
  - Stockage persistant dans SQLite (`data/bourbon_rag.db`) avec colonnes enrichies
    (`page_num`, `section_path`, `alinea_ref`, `regle_id`, `file_hash`) et migration auto.
  - Indexation hybride SQLite FTS5 (`unicode61 remove_diacritics 2`) + vecteurs denses
    (extension optionnelle `sqlite_vec` ou similarité cosinus Python pur) fusionnés par
    Reciprocal Rank Fusion (RRF, k = 60).
  - Batching des embeddings locaux (`/v1/embeddings`) avec support des préfixes LightOn
    `mDenseOn` (`"query: "` / `"document: "`) et reranker optionnel LightOn `mLateOn` / TEI.
  - Tolérance zéro pour les hallucinations : grounding strict (`min_score = 0.45`) et
    vérification déterministe des citations (`citation_verification`).
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import sqlite3
import tempfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import httpx

try:
    from api.config import (
        DEFAULT_EMBEDDING_ENDPOINT,
        DEFAULT_EMBEDDING_MODEL,
        get_embedding_endpoint,
        get_embedding_model,
    )
    from api.legal_helpers import strip_accents_unicode
    from api.llm_semantic_engine import validate_endpoint_url
    from api.services.citation_verifier import verify_rag_answer_citations
except ModuleNotFoundError:
    from config import (  # type: ignore
        DEFAULT_EMBEDDING_ENDPOINT,
        DEFAULT_EMBEDDING_MODEL,
        get_embedding_endpoint,
        get_embedding_model,
    )
    from legal_helpers import strip_accents_unicode  # type: ignore
    from llm_semantic_engine import validate_endpoint_url  # type: ignore
    from services.citation_verifier import verify_rag_answer_citations  # type: ignore

logger = logging.getLogger("bourbon.rag_store")

STRICT_NO_SOURCE_MESSAGE = "Information non disponible dans les sources"

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_DB_PATH = WORKSPACE_ROOT / "data" / "bourbon_rag.db"


def _resolve_tmp_fallback_path() -> Path:
    """Retourne `/tmp/bourbon_rag.db` sur POSIX (Vercel/Linux/macOS) ou le dossier temp OS sous Windows."""
    posix_tmp = Path("/tmp")
    if os.name != "nt" or posix_tmp.exists():
        return posix_tmp / "bourbon_rag.db"
    return Path(tempfile.gettempdir()) / "bourbon_rag.db"


VERCEL_FALLBACK_DB_PATH = _resolve_tmp_fallback_path()


def resolve_sqlite_db_path(default_path: str | Path = "data/bourbon_rag.db") -> Path:
    """
    Résout le chemin SQLite accessible en écriture pour Bourbon.IA :
      1. Si `BOURBON_DB_PATH` (ou `BOURBON_RAG_DB_PATH`) est défini dans l'environnement, l'utiliser.
      2. Sinon, si `VERCEL` est présent dans l'environnement ou si le dossier parent
         de `default_path` n'est pas accessible en écriture, basculer sur `/tmp/bourbon_rag.db`
         (ou le répertoire temporaire OS sous Windows).
    """
    env_path = os.environ.get("BOURBON_DB_PATH") or os.environ.get("BOURBON_RAG_DB_PATH")
    if env_path and env_path.strip():
        candidate = Path(env_path.strip())
        try:
            candidate.parent.mkdir(parents=True, exist_ok=True)
            if os.access(candidate.parent, os.W_OK):
                return candidate
        except OSError:
            return VERCEL_FALLBACK_DB_PATH

    if os.environ.get("VERCEL"):
        try:
            VERCEL_FALLBACK_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        return VERCEL_FALLBACK_DB_PATH

    if str(default_path) == "data/bourbon_rag.db":
        candidate = DEFAULT_DB_PATH
    else:
        candidate = Path(default_path)

    try:
        candidate.parent.mkdir(parents=True, exist_ok=True)
        if not os.access(candidate.parent, os.W_OK):
            return VERCEL_FALLBACK_DB_PATH
        if candidate.exists() and not os.access(candidate, os.W_OK):
            return VERCEL_FALLBACK_DB_PATH
        return candidate
    except OSError:
        return VERCEL_FALLBACK_DB_PATH


def enable_sqlite_wal(
    conn: sqlite3.Connection,
    db_path: str | Path,
    *,
    read_only: bool = False,
) -> None:
    """
    Active le mode WAL (`PRAGMA journal_mode=WAL`, `PRAGMA synchronous=NORMAL`)
    uniquement lorsque la base SQLite est accessible en écriture et non en mémoire.
    """
    if read_only:
        return
    path_str = str(db_path)
    if not path_str or path_str == ":memory:" or path_str.startswith("file::memory:"):
        return
    path_obj = Path(path_str)
    try:
        if path_obj.exists():
            if not os.access(path_obj, os.W_OK):
                return
        elif not os.access(path_obj.parent, os.W_OK):
            return
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
    except sqlite3.OperationalError:
        pass


_FRENCH_STOPWORDS = frozenset({
    "le", "la", "les", "de", "du", "des", "un", "une", "et", "ou", "en", "au", "aux",
    "ce", "cet", "cette", "ces", "dans", "sur", "pour", "par", "avec", "sans", "sous",
    "qui", "que", "quoi", "dont", "ou", "est", "sont", "etre", "avoir", "il", "elle",
    "on", "nous", "vous", "ils", "elles", "ne", "pas", "plus", "tout", "tous", "toute",
    "toutes", "son", "sa", "ses", "leur", "leurs", "mon", "ma", "mes", "ton", "ta", "tes",
    "notre", "votre", "meme", "memes", "comme", "mais", "donc", "or", "ni", "car", "si",
    "afin", "ainsi", "alors", "apres", "avant", "chez", "contre", "depuis", "entre",
    "vers", "tres", "peut", "peuvent", "doit", "doivent", "fait", "faire", "ete", "ai",
    "as", "avons", "avez", "ont", "sera", "seront", "soit", "soient", "quel", "quelle",
    "quels", "quelles", "comment", "pourquoi", "quand", "chaque", "aucun", "aucune",
})

_MIGRATION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("page_num", "INTEGER"),
    ("section_path", "TEXT NOT NULL DEFAULT ''"),
    ("alinea_ref", "TEXT NOT NULL DEFAULT ''"),
    ("regle_id", "TEXT NOT NULL DEFAULT ''"),
    ("file_hash", "TEXT NOT NULL DEFAULT ''"),
)


def _strip_accents(text: str) -> str:
    return strip_accents_unicode(text, form="NFD")


def _tokenize_lexical(text: str) -> list[str]:
    """
    Découpe un texte en tokens lexicaux normalisés (sans accents, sans stopwords)
    et ajoute des radicaux (stems de 5 caractères) pour capter les flexions françaises
    (singulier/pluriel, conjugaisons).
    """
    if not text:
        return []
    clean = _strip_accents(str(text).lower())
    raw_tokens = re.findall(r"[a-z0-9]{2,}", clean)
    tokens: list[str] = []
    for tok in raw_tokens:
        if tok in _FRENCH_STOPWORDS:
            continue
        tokens.append(tok)
        if len(tok) >= 6:
            tokens.append(f"#{tok[:5]}")
    return tokens


def _build_safe_fts5_query(query: str) -> str:
    """
    Construit une expression FTS5 sûre à partir de tokens alphanumériques normalisés
    (protège contre toute erreur de syntaxe SQLite liée à la ponctuation française
    ou aux opérateurs réservés FTS5).
    """
    clean = _strip_accents(str(query or "").lower())
    raw_tokens = re.findall(r"[a-z0-9]{2,}", clean)
    filtered = [t for t in raw_tokens if t not in _FRENCH_STOPWORDS]
    tokens = filtered or raw_tokens
    seen: set[str] = set()
    unique: list[str] = []
    for tok in tokens:
        if tok not in seen:
            seen.add(tok)
            unique.append(tok)
    if not unique:
        return ""
    return " OR ".join(f'"{t}"' for t in unique[:20])


def cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    """Calcule la similarité cosinus entre deux vecteurs de même dimension en Python pur."""
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a <= 1e-12 or norm_b <= 1e-12:
        return 0.0
    return max(0.0, min(1.0, dot / (norm_a * norm_b)))


def _compute_lexical_scores(query: str, chunks: list[dict[str, Any]]) -> list[float]:
    """
    Calcule un score de pertinence hybride BM25 / TF-IDF cosinus + couverture IDF
    des termes de la requête, calibré sur [0.0, 1.0].
    """
    q_tokens = _tokenize_lexical(query)
    if not q_tokens or not chunks:
        return [0.0 for _ in chunks]

    doc_tokens_list = [
        _tokenize_lexical(
            f"{c.get('titre', '')} {c.get('article_ref', '')} {c.get('section_path', '')} {c.get('chunk_text', '')}"
        )
        for c in chunks
    ]

    n_docs = len(chunks)
    df: Counter[str] = Counter()
    for d_toks in doc_tokens_list:
        for tok in set(d_toks):
            df[tok] += 1

    def idf(term: str) -> float:
        return math.log(1.0 + (n_docs + 1.0) / (df.get(term, 0) + 0.5))

    q_counts = Counter(q_tokens)
    q_unique = set(q_tokens)
    q_weights = {t: (1.0 + math.log(cnt)) * idf(t) for t, cnt in q_counts.items()}
    q_norm = math.sqrt(sum(w * w for w in q_weights.values())) or 1.0
    q_idf_sum = sum(idf(t) for t in q_unique) or 1.0

    # Tokens exacts (hors radicaux #...) pour vérifier le chevauchement réel
    q_exact = {t for t in q_unique if not t.startswith("#")}

    scores: list[float] = []
    for d_toks in doc_tokens_list:
        if not d_toks:
            scores.append(0.0)
            continue

        d_unique = set(d_toks)
        shared = q_unique & d_unique
        if not shared:
            scores.append(0.0)
            continue

        d_counts = Counter(d_toks)
        d_weights = {t: (1.0 + math.log(cnt)) * idf(t) for t, cnt in d_counts.items()}
        d_norm = math.sqrt(sum(w * w for w in d_weights.values())) or 1.0

        dot = sum(q_weights[t] * d_weights[t] for t in shared)
        tfidf_cos = dot / (q_norm * d_norm)

        idf_recall = sum(idf(t) for t in shared) / q_idf_sum

        exact_matches = len(q_exact & d_unique)
        bonus = 0.15 if exact_matches >= 2 else (0.08 if exact_matches == 1 and len(q_exact) == 1 else 0.0)

        combined = 0.65 * idf_recall + 0.35 * tfidf_cos + bonus
        scores.append(round(max(0.0, min(1.0, combined)), 4))

    return scores


class PersistentRAGStore:
    """
    Store vectoriel et lexical hybride (FTS5 + RRF k=60) persistant sur SQLite (`data/bourbon_rag.db`).
    """

    def __init__(
        self,
        db_path: Optional[str | Path] = None,
        embedding_endpoint: Optional[str] = None,
        embedding_model: Optional[str] = None,
        api_key: str = "local-key",
    ):
        if db_path is not None:
            resolved_path = resolve_sqlite_db_path(default_path=db_path) if os.environ.get("VERCEL") else Path(db_path)
            try:
                resolved_path.parent.mkdir(parents=True, exist_ok=True)
                if not os.access(resolved_path.parent, os.W_OK):
                    resolved_path = VERCEL_FALLBACK_DB_PATH
            except OSError:
                resolved_path = VERCEL_FALLBACK_DB_PATH
        else:
            resolved_path = resolve_sqlite_db_path()
        self.db_path = resolved_path

        self._init_embedding_endpoint = embedding_endpoint
        explicit_endpoint = embedding_endpoint or get_embedding_endpoint()
        if explicit_endpoint:
            self.embedding_endpoint = validate_endpoint_url(explicit_endpoint)
        else:
            try:
                self.embedding_endpoint = validate_endpoint_url(DEFAULT_EMBEDDING_ENDPOINT)
            except ValueError:
                # Sur Vercel Serverless sans endpoint distant configuré, le RAG fonctionne en mode lexical pur.
                self.embedding_endpoint = None
        self.embedding_model = embedding_model or get_embedding_model()
        self.api_key = api_key
        self._fts5_enabled = False
        self._sqlite_vec_enabled = False
        self._init_db()

    def _try_enable_sqlite_vec(self, conn: sqlite3.Connection) -> bool:
        """Tente le chargement paresseux de l'extension optionnelle `sqlite_vec` sans crash si absente."""
        try:
            import sqlite_vec  # type: ignore
        except ImportError:
            return False

        if not hasattr(conn, "enable_load_extension"):
            return False
        try:
            conn.enable_load_extension(True)
            sqlite_vec.load(conn)
            return True
        except Exception as exc:
            logger.debug(f"sqlite_vec indisponible ({exc}) -> repli cosine_similarity Python pur.")
            return False
        finally:
            try:
                conn.enable_load_extension(False)
            except Exception:
                pass

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            enable_sqlite_wal(conn, self.db_path)
            self._sqlite_vec_enabled = self._try_enable_sqlite_vec(conn)
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS rag_chunks (
                    chunk_id TEXT PRIMARY KEY,
                    doc_id TEXT NOT NULL,
                    titre TEXT NOT NULL DEFAULT '',
                    article_ref TEXT NOT NULL DEFAULT '',
                    source_type TEXT NOT NULL DEFAULT 'general',
                    chunk_text TEXT NOT NULL,
                    embedding_json TEXT NOT NULL DEFAULT '[]',
                    updated_at TEXT NOT NULL,
                    page_num INTEGER,
                    section_path TEXT NOT NULL DEFAULT '',
                    alinea_ref TEXT NOT NULL DEFAULT '',
                    regle_id TEXT NOT NULL DEFAULT '',
                    file_hash TEXT NOT NULL DEFAULT ''
                )
                """
            )
            existing_cols = {
                r["name"] for r in conn.execute("PRAGMA table_info(rag_chunks)").fetchall()
            }
            for col_name, col_def in _MIGRATION_COLUMNS:
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE rag_chunks ADD COLUMN {col_name} {col_def}")

            conn.execute("CREATE INDEX IF NOT EXISTS idx_rag_doc_id ON rag_chunks(doc_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_rag_source_type ON rag_chunks(source_type)")

            try:
                conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS rag_chunks_fts USING fts5(
                        chunk_id UNINDEXED,
                        doc_id,
                        titre,
                        article_ref,
                        section_path,
                        chunk_text,
                        tokenize='unicode61 remove_diacritics 2'
                    )
                    """
                )
                self._fts5_enabled = True
                missing_rows = conn.execute(
                    """
                    SELECT chunk_id, doc_id, titre, article_ref, section_path, chunk_text
                    FROM rag_chunks
                    WHERE chunk_id NOT IN (SELECT chunk_id FROM rag_chunks_fts)
                    """
                ).fetchall()
                if missing_rows:
                    conn.executemany(
                        """
                        INSERT INTO rag_chunks_fts (chunk_id, doc_id, titre, article_ref, section_path, chunk_text)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        [
                            (
                                r["chunk_id"],
                                r["doc_id"],
                                r["titre"],
                                r["article_ref"],
                                r["section_path"],
                                r["chunk_text"],
                            )
                            for r in missing_rows
                        ],
                    )
            except sqlite3.OperationalError as exc:
                self._fts5_enabled = False
                logger.debug(f"FTS5 indisponible ({exc}) -> repli lexical pur.")

            conn.commit()

    def _sync_fts_row(
        self,
        conn: sqlite3.Connection,
        *,
        chunk_id: str,
        doc_id: str,
        titre: str,
        article_ref: str,
        section_path: str,
        chunk_text: str,
    ) -> None:
        if not self._fts5_enabled:
            return
        conn.execute("DELETE FROM rag_chunks_fts WHERE chunk_id = ?", (chunk_id,))
        conn.execute(
            """
            INSERT INTO rag_chunks_fts (chunk_id, doc_id, titre, article_ref, section_path, chunk_text)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (chunk_id, doc_id, titre, article_ref, section_path, chunk_text),
        )

    def _uses_e5_or_mdenseon_prefix(self) -> bool:
        model_low = (self.embedding_model or "").lower()
        return "mdenseon" in model_low or "e5" in model_low

    def _format_embedding_input(self, text: str, *, is_query: bool = False) -> str:
        clean = (text or "").strip()
        if not clean:
            return ""
        if self._uses_e5_or_mdenseon_prefix():
            low = clean.lower()
            if not (low.startswith("query: ") or low.startswith("document: ")):
                prefix = "query: " if is_query else "document: "
                clean = f"{prefix}{clean}"
        return clean[:4000]

    def fetch_local_embeddings_batch(
        self,
        texts: list[str],
        is_query: bool = False,
        batch_size: int = 32,
        timeout: float = 5.0,
    ) -> list[list[float]]:
        """
        Interroge `/v1/embeddings` par lots en réutilisant un seul `httpx.Client`
        et applique automatiquement les préfixes `query: ` / `document: ` pour `mDenseOn` / `e5`.
        """
        if not texts:
            return []
        results: list[list[float]] = [[] for _ in texts]
        active_endpoint = self.embedding_endpoint
        if not self._init_embedding_endpoint:
            env_endpoint = get_embedding_endpoint()
            if env_endpoint:
                try:
                    active_endpoint = validate_endpoint_url(env_endpoint)
                except Exception as exc:
                    logger.debug(f"Endpoint embeddings invalide ({exc}) -> repli lexical actif.")
                    return results
        if not active_endpoint:
            return results

        indexed_inputs: list[tuple[int, str]] = []
        for idx, raw_t in enumerate(texts):
            formatted = self._format_embedding_input(raw_t, is_query=is_query)
            if formatted:
                indexed_inputs.append((idx, formatted))
        if not indexed_inputs:
            return results

        base = active_endpoint.rstrip("/")
        url = f"{base}/embeddings" if base.endswith("/v1") else f"{base}/v1/embeddings"
        try:
            validate_endpoint_url(url)
        except Exception as exc:
            logger.debug(f"Endpoint embeddings invalide ({exc}) -> repli lexical actif.")
            return results

        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        eff_batch = max(1, int(batch_size or 32))
        try:
            with httpx.Client(timeout=timeout) as client:
                for start in range(0, len(indexed_inputs), eff_batch):
                    batch = indexed_inputs[start : start + eff_batch]
                    payload_inputs = [txt for _, txt in batch]
                    req_input: Any = payload_inputs[0] if len(payload_inputs) == 1 else payload_inputs
                    resp = client.post(
                        url,
                        headers=headers,
                        json={"model": self.embedding_model, "input": req_input},
                    )
                    if resp.status_code != 200:
                        continue
                    payload = resp.json()
                    data = payload.get("data") or []
                    if not isinstance(data, list):
                        continue
                    for pos, item in enumerate(data):
                        if not isinstance(item, dict) or not isinstance(item.get("embedding"), list):
                            continue
                        item_idx = item.get("index", pos)
                        if isinstance(item_idx, int) and 0 <= item_idx < len(batch):
                            orig_idx = batch[item_idx][0]
                            results[orig_idx] = [float(x) for x in item["embedding"]]
        except Exception as exc:
            logger.debug(f"Serveur d'embeddings local non disponible ({exc}) -> repli lexical actif.")
        return results

    def fetch_local_embedding(self, text: str, timeout: float = 2.0) -> list[float]:
        """
        Interroge un serveur d'embeddings local compatible OpenAI (`/v1/embeddings`
        pour LM Studio / Ollama / LightOn mDenseOn) et retourne le vecteur float, ou `[]` si hors-ligne.
        """
        batch_res = self.fetch_local_embeddings_batch([text], is_query=False, batch_size=1, timeout=timeout)
        return batch_res[0] if batch_res else []

    def rerank_candidates(
        self,
        query: str,
        candidates: list[dict[str, Any]],
        timeout: float = 3.0,
    ) -> list[dict[str, Any]]:
        """
        Reranker optionnel LightOn `mLateOn` / TEI `/rerank` configuré via
        `BOURBON_RERANKER_ENDPOINT` et `BOURBON_RERANKER_MODEL`.
        Désactivé silencieusement si non configuré ou hors-ligne.
        """
        endpoint = (os.getenv("BOURBON_RERANKER_ENDPOINT") or "").strip()
        if not endpoint or not candidates or not (query or "").strip():
            return candidates

        try:
            validated = validate_endpoint_url(endpoint)
        except Exception as exc:
            logger.debug(f"Endpoint reranker invalide ({exc}) -> reranking ignoré.")
            return candidates

        base = validated.rstrip("/")
        url = base if base.endswith("/rerank") else f"{base}/rerank"
        model_name = (os.getenv("BOURBON_RERANKER_MODEL") or "").strip()
        body: dict[str, Any] = {
            "query": query.strip(),
            "texts": [str(c.get("chunk_text") or "") for c in candidates],
        }
        if model_name:
            body["model"] = model_name

        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        try:
            with httpx.Client(timeout=timeout) as client:
                resp = client.post(url, headers=headers, json=body)
                if resp.status_code != 200:
                    return candidates
                payload = resp.json()

            raw_items = payload if isinstance(payload, list) else (payload.get("results") if isinstance(payload, dict) else None)
            if not isinstance(raw_items, list):
                return candidates

            scored_indices: dict[int, float] = {}
            for item in raw_items:
                if not isinstance(item, dict):
                    continue
                idx = item.get("index")
                raw_score = item.get("relevance_score", item.get("score"))
                if isinstance(idx, int) and 0 <= idx < len(candidates) and raw_score is not None:
                    scored_indices[idx] = float(raw_score)

            if not scored_indices:
                return candidates

            ranked: list[tuple[float, int, dict[str, Any]]] = []
            for idx, cand in enumerate(candidates):
                if idx in scored_indices:
                    updated = dict(cand)
                    updated["rerank_score"] = round(scored_indices[idx], 6)
                    ranked.append((scored_indices[idx], -idx, updated))
                else:
                    ranked.append((float("-inf"), -idx, cand))
            ranked.sort(key=lambda t: (t[0], t[1]), reverse=True)
            return [t[2] for t in ranked]
        except Exception as exc:
            logger.debug(f"Reranker non disponible ({exc}) -> conservation de l'ordre RRF.")
            return candidates

    def ingest_chunk(
        self,
        doc_id: str,
        chunk_text: str,
        titre: str = "",
        article_ref: str = "",
        source_type: str = "general",
        embedding: Optional[list[float]] = None,
        try_remote_embedding: bool = False,
        page_num: Optional[int] = None,
        section_path: str = "",
        alinea_ref: str = "",
        regle_id: str = "",
        file_hash: str = "",
    ) -> str:
        """Insère ou met à jour un chunk sourcé dans SQLite (et dans l'index FTS5)."""
        clean_text = (chunk_text or "").strip()
        if not doc_id or not clean_text:
            raise ValueError("doc_id et chunk_text sont obligatoires.")

        clean_doc_id = str(doc_id).strip()
        clean_titre = str(titre or "").strip()
        clean_art = str(article_ref or "").strip()
        clean_src = str(source_type or "general").strip()
        clean_sec = str(section_path or "").strip()
        clean_al = str(alinea_ref or "").strip()
        clean_regle = str(regle_id or "").strip()
        clean_hash = str(file_hash or "").strip()

        raw_key = f"{clean_doc_id}|{clean_art}|{clean_text}"
        chunk_id = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:24]

        vec = embedding if embedding is not None else (
            self.fetch_local_embedding(clean_text) if try_remote_embedding else []
        )
        now_iso = datetime.now(timezone.utc).isoformat()

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO rag_chunks (
                    chunk_id, doc_id, titre, article_ref, source_type, chunk_text,
                    embedding_json, updated_at, page_num, section_path, alinea_ref, regle_id, file_hash
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(chunk_id) DO UPDATE SET
                    titre = excluded.titre,
                    source_type = excluded.source_type,
                    embedding_json = CASE
                        WHEN excluded.embedding_json != '[]' THEN excluded.embedding_json
                        ELSE rag_chunks.embedding_json
                    END,
                    updated_at = excluded.updated_at,
                    page_num = COALESCE(excluded.page_num, rag_chunks.page_num),
                    section_path = CASE
                        WHEN excluded.section_path != '' THEN excluded.section_path
                        ELSE rag_chunks.section_path
                    END,
                    alinea_ref = CASE
                        WHEN excluded.alinea_ref != '' THEN excluded.alinea_ref
                        ELSE rag_chunks.alinea_ref
                    END,
                    regle_id = CASE
                        WHEN excluded.regle_id != '' THEN excluded.regle_id
                        ELSE rag_chunks.regle_id
                    END,
                    file_hash = CASE
                        WHEN excluded.file_hash != '' THEN excluded.file_hash
                        ELSE rag_chunks.file_hash
                    END
                """,
                (
                    chunk_id,
                    clean_doc_id,
                    clean_titre,
                    clean_art,
                    clean_src,
                    clean_text,
                    json.dumps(vec),
                    now_iso,
                    page_num,
                    clean_sec,
                    clean_al,
                    clean_regle,
                    clean_hash,
                ),
            )
            self._sync_fts_row(
                conn,
                chunk_id=chunk_id,
                doc_id=clean_doc_id,
                titre=clean_titre,
                article_ref=clean_art,
                section_path=clean_sec,
                chunk_text=clean_text,
            )
            conn.commit()
        return chunk_id

    def ingest_documents(
        self,
        documents: list[dict[str, Any]],
        try_remote_embedding: bool = False,
    ) -> int:
        """
        Ingère une liste de documents ou de chunks dans la base SQLite.
        Utilise le batching des embeddings (`fetch_local_embeddings_batch`) lorsque
        `try_remote_embedding=True` et qu'aucun mock unitaire de `fetch_local_embedding` n'est actif.
        """
        normalized_items: list[dict[str, Any]] = []
        for doc in documents or []:
            if not isinstance(doc, dict):
                continue
            if doc.get("needs_ocr") is True:
                continue

            doc_id = str(doc.get("doc_id") or doc.get("celex_id") or doc.get("id") or "").strip()
            titre = str(doc.get("titre") or doc.get("title") or "").strip()
            source_type = str(doc.get("source_type") or ("directive_ue" if doc.get("celex_id") else "general")).strip()

            articles = doc.get("articles")
            if isinstance(articles, list) and doc_id:
                for art in articles:
                    if not isinstance(art, dict):
                        continue
                    art_ref = str(art.get("article_ref") or art.get("article_id") or art.get("id") or "Art.").strip()
                    art_title = str(art.get("titre") or art.get("title") or titre).strip()
                    text = str(art.get("chunk_text") or art.get("content") or art.get("text") or "").strip()
                    if text:
                        normalized_items.append({
                            "doc_id": doc_id,
                            "chunk_text": text,
                            "titre": art_title,
                            "article_ref": art_ref,
                            "source_type": source_type,
                            "embedding": art.get("embedding"),
                            "page_num": art.get("page_num", doc.get("page_num")),
                            "section_path": str(art.get("section_path") or doc.get("section_path") or "").strip(),
                            "alinea_ref": str(art.get("alinea_ref") or doc.get("alinea_ref") or "").strip(),
                            "regle_id": str(art.get("regle_id") or doc.get("regle_id") or "").strip(),
                            "file_hash": str(art.get("file_hash") or doc.get("file_hash") or "").strip(),
                        })
                continue

            chunk_text = str(doc.get("chunk_text") or doc.get("content") or doc.get("text") or "").strip()
            article_ref = str(doc.get("article_ref") or doc.get("article_id") or doc.get("article") or "").strip()
            if doc_id and chunk_text:
                normalized_items.append({
                    "doc_id": doc_id,
                    "chunk_text": chunk_text,
                    "titre": titre,
                    "article_ref": article_ref,
                    "source_type": source_type,
                    "embedding": doc.get("embedding"),
                    "page_num": doc.get("page_num"),
                    "section_path": str(doc.get("section_path") or "").strip(),
                    "alinea_ref": str(doc.get("alinea_ref") or "").strip(),
                    "regle_id": str(doc.get("regle_id") or "").strip(),
                    "file_hash": str(doc.get("file_hash") or "").strip(),
                })

        if not normalized_items:
            return 0

        if try_remote_embedding:
            missing_indices = [
                i for i, item in enumerate(normalized_items) if item.get("embedding") is None
            ]
            if missing_indices:
                if "fetch_local_embedding" in self.__dict__:
                    for idx in missing_indices:
                        normalized_items[idx]["embedding"] = self.fetch_local_embedding(
                            normalized_items[idx]["chunk_text"]
                        )
                else:
                    batch_vecs = self.fetch_local_embeddings_batch(
                        [normalized_items[idx]["chunk_text"] for idx in missing_indices],
                        is_query=False,
                    )
                    for idx, vec in zip(missing_indices, batch_vecs):
                        normalized_items[idx]["embedding"] = vec

        inserted = 0
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            for item in normalized_items:
                clean_doc_id = item["doc_id"]
                clean_text = item["chunk_text"]
                clean_art = item["article_ref"]
                raw_key = f"{clean_doc_id}|{clean_art}|{clean_text}"
                chunk_id = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:24]
                vec = item.get("embedding")
                vec_json = json.dumps(vec if vec is not None else [])

                conn.execute(
                    """
                    INSERT INTO rag_chunks (
                        chunk_id, doc_id, titre, article_ref, source_type, chunk_text,
                        embedding_json, updated_at, page_num, section_path, alinea_ref, regle_id, file_hash
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(chunk_id) DO UPDATE SET
                        titre = excluded.titre,
                        source_type = excluded.source_type,
                        embedding_json = CASE
                            WHEN excluded.embedding_json != '[]' THEN excluded.embedding_json
                            ELSE rag_chunks.embedding_json
                        END,
                        updated_at = excluded.updated_at,
                        page_num = COALESCE(excluded.page_num, rag_chunks.page_num),
                        section_path = CASE
                            WHEN excluded.section_path != '' THEN excluded.section_path
                            ELSE rag_chunks.section_path
                        END,
                        alinea_ref = CASE
                            WHEN excluded.alinea_ref != '' THEN excluded.alinea_ref
                            ELSE rag_chunks.alinea_ref
                        END,
                        regle_id = CASE
                            WHEN excluded.regle_id != '' THEN excluded.regle_id
                            ELSE rag_chunks.regle_id
                        END,
                        file_hash = CASE
                            WHEN excluded.file_hash != '' THEN excluded.file_hash
                            ELSE rag_chunks.file_hash
                        END
                    """,
                    (
                        chunk_id,
                        clean_doc_id,
                        item["titre"],
                        clean_art,
                        item["source_type"],
                        clean_text,
                        vec_json,
                        now_iso,
                        item["page_num"],
                        item["section_path"],
                        item["alinea_ref"],
                        item["regle_id"],
                        item["file_hash"],
                    ),
                )
                self._sync_fts_row(
                    conn,
                    chunk_id=chunk_id,
                    doc_id=clean_doc_id,
                    titre=item["titre"],
                    article_ref=clean_art,
                    section_path=item["section_path"],
                    chunk_text=clean_text,
                )
                inserted += 1
            conn.commit()
        return inserted

    def count_chunks(self, source_type: Optional[str] = None) -> int:
        with self._connect() as conn:
            if source_type:
                row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM rag_chunks WHERE source_type = ?",
                    (source_type,),
                ).fetchone()
            else:
                row = conn.execute("SELECT COUNT(*) AS cnt FROM rag_chunks").fetchone()
            return int(row["cnt"]) if row else 0

    def list_all_chunks(
        self,
        doc_id: Optional[str] = None,
        source_type: Optional[str] = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        """Retourne les chunks stockés (utile pour la vérification de citations)."""
        sql = (
            "SELECT chunk_id, doc_id, titre, article_ref, source_type, chunk_text, "
            "page_num, section_path, alinea_ref, regle_id, file_hash, updated_at "
            "FROM rag_chunks WHERE 1=1"
        )
        params: list[Any] = []
        if doc_id:
            sql += " AND doc_id = ?"
            params.append(doc_id)
        if source_type:
            sql += " AND source_type = ?"
            params.append(source_type)
        sql += " LIMIT ?"
        params.append(max(1, int(limit or 500)))
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def list_sources_summary(self) -> dict[str, Any]:
        with self._connect() as conn:
            total = self.count_chunks()
            rows = conn.execute(
                "SELECT source_type, COUNT(*) AS cnt FROM rag_chunks GROUP BY source_type"
            ).fetchall()
            docs = conn.execute("SELECT COUNT(DISTINCT doc_id) AS dcnt FROM rag_chunks").fetchone()
            return {
                "total_chunks": total,
                "total_documents": int(docs["dcnt"]) if docs else 0,
                "by_source_type": {r["source_type"]: int(r["cnt"]) for r in rows},
                "db_path": str(self.db_path),
                "fts5_enabled": self._fts5_enabled,
                "sqlite_vec_enabled": self._sqlite_vec_enabled,
            }

    def delete_document(self, doc_id: str) -> int:
        """Supprime tous les chunks d'un `doc_id` dans `rag_chunks` et `rag_chunks_fts`."""
        clean_id = (doc_id or "").strip()
        if not clean_id:
            return 0
        with self._connect() as conn:
            if self._fts5_enabled:
                conn.execute("DELETE FROM rag_chunks_fts WHERE doc_id = ?", (clean_id,))
            cur = conn.execute("DELETE FROM rag_chunks WHERE doc_id = ?", (clean_id,))
            conn.commit()
            return cur.rowcount

    def clear(self) -> int:
        with self._connect() as conn:
            if self._fts5_enabled:
                conn.execute("DELETE FROM rag_chunks_fts")
            cur = conn.execute("DELETE FROM rag_chunks")
            conn.commit()
            return cur.rowcount

    def query_rag(
        self,
        question: str,
        top_k: int = 5,
        min_score: float = 0.45,
        source_type: Optional[str] = None,
        doc_id: Optional[str] = None,
        try_remote_embedding: Optional[bool] = None,
    ) -> dict[str, Any]:
        """
        Recherche hybride (FTS5/BM25 + Cosinus vectoriel + fusion RRF k=60 + reranker optionnel)
        dans SQLite avec grounding strict (`min_score=0.45`) et vérification des citations.
        """
        clean_q = (question or "").strip()
        if not clean_q:
            empty_res = {
                "status": "no_source",
                "answer": STRICT_NO_SOURCE_MESSAGE,
                "message": STRICT_NO_SOURCE_MESSAGE,
                "results": [],
                "sources": [],
            }
            empty_res["citation_verification"] = verify_rag_answer_citations(empty_res)
            return empty_res

        sql = (
            "SELECT chunk_id, doc_id, titre, article_ref, source_type, chunk_text, embedding_json, "
            "updated_at, page_num, section_path, alinea_ref, regle_id, file_hash "
            "FROM rag_chunks WHERE 1=1"
        )
        params: list[Any] = []
        if source_type:
            sql += " AND source_type = ?"
            params.append(source_type)
        if doc_id:
            sql += " AND doc_id = ?"
            params.append(doc_id)

        fts_ranks: dict[str, int] = {}
        with self._connect() as conn:
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
            if rows and self._fts5_enabled:
                fts_query = _build_safe_fts5_query(clean_q)
                if fts_query:
                    try:
                        fts_sql = (
                            "SELECT f.chunk_id, bm25(rag_chunks_fts) AS bm25_score "
                            "FROM rag_chunks_fts f "
                            "JOIN rag_chunks c ON c.chunk_id = f.chunk_id "
                            "WHERE rag_chunks_fts MATCH ?"
                        )
                        fts_params: list[Any] = [fts_query]
                        if source_type:
                            fts_sql += " AND c.source_type = ?"
                            fts_params.append(source_type)
                        if doc_id:
                            fts_sql += " AND c.doc_id = ?"
                            fts_params.append(doc_id)
                        fts_sql += " ORDER BY bm25_score ASC LIMIT ?"
                        fts_params.append(max(50, top_k * 10))
                        fts_rows = conn.execute(fts_sql, fts_params).fetchall()
                        for rank_idx, fr in enumerate(fts_rows, start=1):
                            fts_ranks[fr["chunk_id"]] = rank_idx
                    except sqlite3.OperationalError as exc:
                        logger.debug(f"Requête FTS5 ignorée ({exc}).")

        if not rows:
            empty_res = {
                "status": "no_source",
                "answer": STRICT_NO_SOURCE_MESSAGE,
                "message": STRICT_NO_SOURCE_MESSAGE,
                "results": [],
                "sources": [],
            }
            empty_res["citation_verification"] = verify_rag_answer_citations(empty_res)
            return empty_res

        lex_scores = _compute_lexical_scores(clean_q, rows)
        effective_try_remote = (
            bool(try_remote_embedding)
            if try_remote_embedding is not None
            else bool(get_embedding_endpoint())
        )
        query_vec: list[float] = []
        if effective_try_remote:
            q_input = (
                f"query: {clean_q}"
                if self._uses_e5_or_mdenseon_prefix() and not clean_q.lower().startswith("query: ")
                else clean_q
            )
            query_vec = self.fetch_local_embedding(q_input)

        vec_scores: list[float] = []
        for row in rows:
            v_score = 0.0
            if query_vec:
                try:
                    chunk_vec = json.loads(row.get("embedding_json") or "[]")
                    if isinstance(chunk_vec, list) and len(chunk_vec) == len(query_vec):
                        v_score = cosine_similarity(query_vec, [float(x) for x in chunk_vec])
                except Exception:
                    v_score = 0.0
            vec_scores.append(v_score)

        vec_ranks: dict[str, int] = {}
        if query_vec:
            vec_ranked_pairs = sorted(
                ((row["chunk_id"], v_score) for row, v_score in zip(rows, vec_scores) if v_score > 0.0),
                key=lambda pair: pair[1],
                reverse=True,
            )
            for rank_idx, (cid, _) in enumerate(vec_ranked_pairs, start=1):
                vec_ranks[cid] = rank_idx

        rrf_k = 60
        scored_items: list[dict[str, Any]] = []
        for row, lex_score, vec_score in zip(rows, lex_scores, vec_scores):
            cid = row["chunk_id"]
            rank_fts = fts_ranks.get(cid)
            rank_vec = vec_ranks.get(cid)
            rrf_score = (
                (1.0 / (rrf_k + rank_fts) if rank_fts is not None else 0.0)
                + (1.0 / (rrf_k + rank_vec) if rank_vec is not None else 0.0)
            )
            final_score = max(lex_score, vec_score) if query_vec else lex_score

            if final_score >= min_score:
                scored_items.append({
                    "chunk_id": cid,
                    "doc_id": row["doc_id"],
                    "titre": row["titre"],
                    "article_ref": row["article_ref"],
                    "source_type": row["source_type"],
                    "chunk_text": row["chunk_text"],
                    "page_num": row.get("page_num"),
                    "section_path": row.get("section_path", ""),
                    "alinea_ref": row.get("alinea_ref", ""),
                    "regle_id": row.get("regle_id", ""),
                    "file_hash": row.get("file_hash", ""),
                    "score": round(float(final_score), 4),
                    "lex_score": round(float(lex_score), 4),
                    "vec_score": round(float(vec_score), 4),
                    "fts_rank": rank_fts,
                    "rrf_score": round(float(rrf_score), 6),
                    "updated_at": row["updated_at"],
                })

        scored_items.sort(key=lambda item: (item["rrf_score"], item["score"]), reverse=True)
        reranked_items = self.rerank_candidates(clean_q, scored_items)
        top_results = reranked_items[: max(1, top_k)]

        if not top_results:
            empty_res = {
                "status": "no_source",
                "answer": STRICT_NO_SOURCE_MESSAGE,
                "message": STRICT_NO_SOURCE_MESSAGE,
                "results": [],
                "sources": [],
            }
            empty_res["citation_verification"] = verify_rag_answer_citations(empty_res)
            return empty_res

        citations = [
            f"[{r['doc_id']}" + (f" · {r['article_ref']}" if r.get("article_ref") else "") + f"] {r['chunk_text']}"
            for r in top_results
        ]
        answer = "\n".join(citations)

        ok_res = {
            "status": "ok",
            "answer": answer,
            "message": f"{len(top_results)} source(s) pertinente(s) trouvée(s).",
            "results": top_results,
            "sources": top_results,
        }
        ok_res["citation_verification"] = verify_rag_answer_citations(ok_res)
        return ok_res

    def seed_default_corpus(self) -> int:
        """
        Pré-remplit le store SQLite avec le socle de directives européennes et de règles
        constitutionnelles / Règlement AN si la base est vide.
        """
        if self.count_chunks() > 0:
            return 0

        baseline_docs = [
            {
                "doc_id": "32014L0024",
                "titre": "Directive 2014/24/UE sur la passation des marchés publics",
                "source_type": "directive_ue",
                "articles": [
                    {
                        "article_ref": "Article 18",
                        "titre": "Principes de la passation de marchés",
                        "chunk_text": "Les pouvoirs adjudicateurs traitent les opérateurs économiques sur un pied d'égalité et sans discrimination et agissent d'une manière transparente et proportionnée.",
                    },
                    {
                        "article_ref": "Article 57",
                        "titre": "Motifs d'exclusion",
                        "chunk_text": "Les pouvoirs adjudicateurs excluent un opérateur économique de la participation à une procédure de passation de marché lorsqu'ils ont établi une condamnation définitive.",
                    },
                ],
            },
            {
                "doc_id": "32019L1937",
                "titre": "Directive (UE) 2019/1937 sur la protection des lanceurs d'alerte",
                "source_type": "directive_ue",
                "articles": [
                    {
                        "article_ref": "Article 9",
                        "titre": "Procédures de signalement interne et de suivi",
                        "chunk_text": "Un accusé de réception du signalement est adressé à l'auteur dans un délai de sept jours et un retour d'information dans un délai raisonnable n'excédant pas trois mois.",
                    },
                    {
                        "article_ref": "Article 19",
                        "titre": "Interdiction de représailles",
                        "chunk_text": "Les États membres prennent les mesures nécessaires pour interdire toute forme de représailles, y compris les menaces et tentatives de représailles envers les auteurs de signalement.",
                    },
                ],
            },
            {
                "doc_id": "32022L2464",
                "titre": "Directive (UE) 2022/2464 (CSRD) sur la publication d'informations en matière de durabilité",
                "source_type": "directive_ue",
                "articles": [
                    {
                        "article_ref": "Article 19 bis",
                        "titre": "Information en matière de durabilité",
                        "chunk_text": "Les grandes entreprises incluent dans le rapport de gestion des informations permettant de comprendre les incidences de l'entreprise sur les questions de durabilité.",
                    },
                ],
            },
            {
                "doc_id": "CONST-1958",
                "titre": "Constitution du 4 octobre 1958 — Recevabilité parlementaire",
                "source_type": "regle_irrecevabilite",
                "articles": [
                    {
                        "article_ref": "Article 40",
                        "titre": "Irrecevabilité financière",
                        "chunk_text": "Les propositions et amendements formulés par les membres du Parlement ne sont pas recevables lorsque leur adoption aurait pour conséquence soit une diminution des ressources publiques, soit la création ou l'aggravation d'une charge publique.",
                    },
                    {
                        "article_ref": "Article 45",
                        "titre": "Lien avec le texte et cavaliers législatifs",
                        "chunk_text": "Tout projet ou proposition de loi est examiné successivement dans les deux assemblées. Sans préjudice du premier alinéa de l'article 44, tout amendement est recevable en première lecture dès lors qu'il présente un lien, même indirect, avec le texte déposé ou transmis.",
                    },
                ],
            },
            {
                "doc_id": "RAN-2026",
                "titre": "Règlement de l'Assemblée nationale",
                "source_type": "regle_irrecevabilite",
                "articles": [
                    {
                        "article_ref": "Article 98",
                        "titre": "Dépôt, recevabilité et ordre d'appel des amendements",
                        "chunk_text": "Les amendements sont mis en discussion en commençant par ceux qui demandent la suppression de l'article, puis par ceux qui s'écartent le plus du texte proposé et dans l'ordre des alinéas.",
                    },
                ],
            },
        ]
        return self.ingest_documents(baseline_docs, try_remote_embedding=False)


_DEFAULT_STORE: Optional[PersistentRAGStore] = None


def get_default_rag_store(db_path: Optional[str | Path] = None) -> PersistentRAGStore:
    """Retourne l'instance singleton du store SQLite (ou une instance dédiée si db_path est fourni)."""
    global _DEFAULT_STORE
    if db_path is not None:
        return PersistentRAGStore(db_path=db_path)
    resolved = resolve_sqlite_db_path()
    if _DEFAULT_STORE is None or _DEFAULT_STORE.db_path != resolved:
        _DEFAULT_STORE = PersistentRAGStore(db_path=resolved)
        _DEFAULT_STORE.seed_default_corpus()
    return _DEFAULT_STORE


def query_rag(
    question: str,
    top_k: int = 5,
    min_score: float = 0.45,
    db_path: Optional[str | Path] = None,
    source_type: Optional[str] = None,
    doc_id: Optional[str] = None,
    store: Optional[PersistentRAGStore] = None,
    try_remote_embedding: Optional[bool] = None,
) -> dict[str, Any]:
    """
    Fonction principale de recherche RAG sourcée avec seuil de confiance strict (`min_score=0.45`).
    Retourne explicitement `"Information non disponible dans les sources"` si aucun chunk ne dépasse le seuil.
    """
    target_store = store or get_default_rag_store(db_path=db_path)
    return target_store.query_rag(
        question=question,
        top_k=top_k,
        min_score=min_score,
        source_type=source_type,
        doc_id=doc_id,
        try_remote_embedding=try_remote_embedding,
    )
