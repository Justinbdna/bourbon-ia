"""
api/services/batch_job_queue.py — File de Jobs Asynchrone Persistance SQLite (Serveur GPU)
==========================================================================================
Permet de soumettre des liasses massives (jusqu'à `BOURBON_MAX_AMENDEMENTS = 25000`)
en tâche de fond avec persistance SQLite (mode WAL) sans bloquer la requête HTTP :
  - `POST /api/v2/jobs/submit`       : crée le job, lance le traitement par lots et retourne `job_id`.
  - `GET /api/v2/jobs`               : liste les jobs persistés (avec filtre optionnel `status`).
  - `GET /api/v2/jobs/{job_id}`      : retourne l'état (`pending`, `running`, `completed`, `failed`,
    `cancelled`, `processed_count`, `total_count`, `statistiques`, `results`).
  - `POST /api/v2/jobs/{job_id}/cancel` : annule un job en attente ou en cours.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

try:
    from api.services.deterministic_classifier import classer_par_regles
    from api.services.rag_store import enable_sqlite_wal, resolve_sqlite_db_path
    from api.services.rules_engine import get_default_rules_engine
except ModuleNotFoundError:
    from services.deterministic_classifier import classer_par_regles  # type: ignore
    from services.rag_store import enable_sqlite_wal, resolve_sqlite_db_path  # type: ignore
    from services.rules_engine import get_default_rules_engine  # type: ignore

DEFAULT_JOB_TTL_SECONDS: int = 86400
DEFAULT_JOB_MAX_WORKERS: int = 2


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _resolve_job_ttl_seconds(ttl_seconds: Optional[int]) -> int:
    if ttl_seconds is not None:
        return max(0, int(ttl_seconds))
    raw = os.getenv("BOURBON_JOB_TTL_SECONDS", str(DEFAULT_JOB_TTL_SECONDS)).strip()
    try:
        return max(0, int(raw))
    except ValueError:
        return DEFAULT_JOB_TTL_SECONDS


class BatchJobManager:
    """Gestionnaire thread-safe et persistant (SQLite WAL) de jobs batch."""

    def __init__(self, db_path: Optional[str | Path] = None, max_workers: int = DEFAULT_JOB_MAX_WORKERS):
        self.db_path: Path = Path(db_path) if db_path is not None else resolve_sqlite_db_path()
        self._lock = threading.RLock()
        self._cancel_events: dict[str, threading.Event] = {}
        self._executor = ThreadPoolExecutor(
            max_workers=max(1, int(max_workers)),
            thread_name_prefix="bourbon-batch-job",
        )
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        enable_sqlite_wal(conn, self.db_path)
        return conn

    def _init_db(self) -> None:
        with self._lock, closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS batch_jobs (
                        job_id TEXT PRIMARY KEY,
                        status TEXT NOT NULL,
                        processed_count INTEGER NOT NULL DEFAULT 0,
                        total_count INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        duree_ms INTEGER NOT NULL DEFAULT 0,
                        statistiques_json TEXT NOT NULL DEFAULT '{}',
                        results_json TEXT NOT NULL DEFAULT '[]',
                        error TEXT
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_batch_jobs_created_at ON batch_jobs(created_at DESC)"
                )

    @staticmethod
    def _row_to_dict(row: sqlite3.Row, *, include_results: bool = True) -> dict[str, Any]:
        try:
            statistiques = json.loads(row["statistiques_json"] or "{}")
        except (ValueError, TypeError):
            statistiques = {}
        data: dict[str, Any] = {
            "job_id": row["job_id"],
            "status": row["status"],
            "processed_count": int(row["processed_count"] or 0),
            "total_count": int(row["total_count"] or 0),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "duree_ms": int(row["duree_ms"] or 0),
            "statistiques": statistiques,
            "error": row["error"],
        }
        if include_results:
            try:
                data["results"] = json.loads(row["results_json"] or "[]")
            except (ValueError, TypeError):
                data["results"] = []
        return data

    def _is_cancelled(self, job_id: str, cancel_event: Optional[threading.Event] = None) -> bool:
        if cancel_event is not None and cancel_event.is_set():
            return True
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT status FROM batch_jobs WHERE job_id = ?", (job_id,)).fetchone()
            return bool(row and row["status"] == "cancelled")

    def submit_job(
        self,
        amendements: list[dict[str, Any]],
        texte_loi_global: Optional[str] = None,
        evaluer_regles: bool = True,
        run_async: bool = False,
    ) -> str:
        job_id = f"job-{uuid.uuid4().hex[:12]}"
        total = len(amendements or [])
        now_iso = _now_iso()
        cancel_event = threading.Event()

        with self._lock:
            self._cancel_events[job_id] = cancel_event
            with closing(self._connect()) as conn:
                with conn:
                    conn.execute(
                        """
                        INSERT INTO batch_jobs (
                            job_id, status, processed_count, total_count,
                            created_at, updated_at, duree_ms,
                            statistiques_json, results_json, error
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (job_id, "pending", 0, total, now_iso, now_iso, 0, "{}", "[]", None),
                    )

        if run_async:
            self._executor.submit(
                self._execute_job,
                job_id,
                amendements,
                texte_loi_global,
                evaluer_regles,
                cancel_event,
            )
        else:
            self._execute_job(job_id, amendements, texte_loi_global, evaluer_regles, cancel_event)

        return job_id

    def _execute_job(
        self,
        job_id: str,
        amendements: list[dict[str, Any]],
        texte_loi_global: Optional[str],
        evaluer_regles: bool,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        t0 = time.perf_counter()
        try:
            if self._is_cancelled(job_id, cancel_event):
                return

            with self._lock, closing(self._connect()) as conn:
                with conn:
                    conn.execute(
                        """
                        UPDATE batch_jobs
                        SET status = ?, updated_at = ?
                        WHERE job_id = ? AND status != 'cancelled'
                        """,
                        ("running", _now_iso(), job_id),
                    )

            classified_payload = classer_par_regles(amendements)
            classified_list = classified_payload.get("amendements", [])
            rules_engine = get_default_rules_engine() if evaluer_regles else None

            results: list[dict[str, Any]] = []
            for idx, item in enumerate(classified_list, start=1):
                if self._is_cancelled(job_id, cancel_event):
                    duree_ms = max(1, int(round((time.perf_counter() - t0) * 1000)))
                    with self._lock, closing(self._connect()) as conn:
                        with conn:
                            conn.execute(
                                """
                                UPDATE batch_jobs
                                SET status = 'cancelled',
                                    processed_count = ?,
                                    duree_ms = ?,
                                    results_json = ?,
                                    updated_at = ?
                                WHERE job_id = ?
                                """,
                                (
                                    len(results),
                                    duree_ms,
                                    json.dumps(results, ensure_ascii=False),
                                    _now_iso(),
                                    job_id,
                                ),
                            )
                    return

                if rules_engine is not None:
                    eval_res = rules_engine.evaluate_amendment(item, texte_loi_global=texte_loi_global)
                    item["evaluation_regles"] = eval_res
                results.append(item)

                if idx % 50 == 0 or idx == len(classified_list):
                    with self._lock, closing(self._connect()) as conn:
                        with conn:
                            conn.execute(
                                """
                                UPDATE batch_jobs
                                SET processed_count = ?, updated_at = ?
                                WHERE job_id = ? AND status != 'cancelled'
                                """,
                                (idx, _now_iso(), job_id),
                            )

            if self._is_cancelled(job_id, cancel_event):
                return

            duree_ms = max(1, int(round((time.perf_counter() - t0) * 1000)))
            stats_json = json.dumps(classified_payload.get("statistiques", {}), ensure_ascii=False)
            results_json = json.dumps(results, ensure_ascii=False)
            with self._lock, closing(self._connect()) as conn:
                with conn:
                    conn.execute(
                        """
                        UPDATE batch_jobs
                        SET status = ?,
                            processed_count = ?,
                            total_count = ?,
                            duree_ms = ?,
                            statistiques_json = ?,
                            results_json = ?,
                            updated_at = ?
                        WHERE job_id = ? AND status != 'cancelled'
                        """,
                        (
                            "completed",
                            len(results),
                            len(results),
                            duree_ms,
                            stats_json,
                            results_json,
                            _now_iso(),
                            job_id,
                        ),
                    )
        except Exception as exc:
            with self._lock, closing(self._connect()) as conn:
                with conn:
                    conn.execute(
                        """
                        UPDATE batch_jobs
                        SET status = ?, error = ?, updated_at = ?
                        WHERE job_id = ? AND status != 'cancelled'
                        """,
                        ("failed", str(exc), _now_iso(), job_id),
                    )
        finally:
            with self._lock:
                self._cancel_events.pop(job_id, None)

    def get_job(self, job_id: str) -> Optional[dict[str, Any]]:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM batch_jobs WHERE job_id = ?", (job_id,)).fetchone()
            return self._row_to_dict(row, include_results=True) if row else None

    def list_jobs(self, limit: int = 50, status: Optional[str] = None) -> list[dict[str, Any]]:
        bounded_limit = max(1, min(int(limit), 500))
        with self._lock, closing(self._connect()) as conn:
            if status and status.strip():
                rows = conn.execute(
                    """
                    SELECT job_id, status, processed_count, total_count,
                           created_at, updated_at, duree_ms, statistiques_json, error
                    FROM batch_jobs
                    WHERE status = ?
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (status.strip(), bounded_limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT job_id, status, processed_count, total_count,
                           created_at, updated_at, duree_ms, statistiques_json, error
                    FROM batch_jobs
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (bounded_limit,),
                ).fetchall()
            return [self._row_to_dict(row, include_results=False) for row in rows]

    def cancel_job(self, job_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            ev = self._cancel_events.get(job_id)
            if ev is not None:
                ev.set()
            with closing(self._connect()) as conn:
                row = conn.execute("SELECT status FROM batch_jobs WHERE job_id = ?", (job_id,)).fetchone()
                if row is None:
                    return None
                if row["status"] in ("pending", "running"):
                    with conn:
                        conn.execute(
                            """
                            UPDATE batch_jobs
                            SET status = 'cancelled', updated_at = ?
                            WHERE job_id = ? AND status IN ('pending', 'running')
                            """,
                            (_now_iso(), job_id),
                        )
        return self.get_job(job_id)

    def purge_expired_jobs(self, ttl_seconds: Optional[int] = None) -> int:
        ttl = _resolve_job_ttl_seconds(ttl_seconds)
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=ttl)).isoformat()
        with self._lock, closing(self._connect()) as conn:
            with conn:
                cursor = conn.execute(
                    """
                    DELETE FROM batch_jobs
                    WHERE status IN ('completed', 'failed', 'cancelled')
                      AND updated_at <= ?
                    """,
                    (cutoff,),
                )
                return int(cursor.rowcount or 0)


_DEFAULT_JOB_MANAGER: Optional[BatchJobManager] = None
_DEFAULT_JOB_MANAGER_LOCK = threading.Lock()


def get_default_job_manager(db_path: Optional[str | Path] = None) -> BatchJobManager:
    global _DEFAULT_JOB_MANAGER
    target_path = Path(db_path) if db_path is not None else resolve_sqlite_db_path()
    with _DEFAULT_JOB_MANAGER_LOCK:
        if _DEFAULT_JOB_MANAGER is None or Path(_DEFAULT_JOB_MANAGER.db_path) != target_path:
            _DEFAULT_JOB_MANAGER = BatchJobManager(db_path=target_path)
        return _DEFAULT_JOB_MANAGER
