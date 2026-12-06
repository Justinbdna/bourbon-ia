"""
api/routers/jobs.py — File de jobs batch asynchrones (/api/v2/jobs/*)
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException

try:
    from api.schemas import BatchJobSubmitPayload, BatchJobSubmitRequest
except ModuleNotFoundError:
    from schemas import BatchJobSubmitPayload, BatchJobSubmitRequest

router = APIRouter(tags=["jobs"])


def _get_manager():
    try:
        from api.services.batch_job_queue import get_default_job_manager
    except ModuleNotFoundError:
        from services.batch_job_queue import get_default_job_manager
    return get_default_job_manager()


@router.post("/api/v2/jobs/submit")
async def v2_jobs_submit(payload: BatchJobSubmitPayload):
    """Lance un job de traitement massif en lot et retourne immédiatement son `job_id`."""
    if isinstance(payload, BatchJobSubmitRequest):
        amendements = payload.amendements
        texte_loi_global = payload.texte_loi_global
        evaluer_regles = payload.evaluer_regles
        run_async = payload.run_async
    else:
        amendements = payload
        texte_loi_global = None
        evaluer_regles = True
        run_async = False

    manager = _get_manager()
    job_id = manager.submit_job(
        amendements=amendements,
        texte_loi_global=texte_loi_global,
        evaluer_regles=evaluer_regles,
        run_async=run_async,
    )
    job_info = manager.get_job(job_id) or {"job_id": job_id, "status": "pending"}
    return {
        "job_id": job_id,
        "status": job_info.get("status", "pending"),
        "total_count": job_info.get("total_count", len(amendements)),
    }


@router.get("/api/v2/jobs")
async def v2_jobs_list(limit: int = 50, status: Optional[str] = None):
    """Liste les jobs batch persistés (du plus récent au plus ancien)."""
    manager = _get_manager()
    jobs = manager.list_jobs(limit=limit, status=status)
    return {"jobs": jobs, "count": len(jobs)}


@router.get("/api/v2/jobs/{job_id}")
async def v2_jobs_status(job_id: str):
    """Retourne l'état d'avancement et les résultats d'un job batch."""
    manager = _get_manager()
    job = manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job introuvable : {job_id}")
    return job


@router.post("/api/v2/jobs/{job_id}/cancel")
async def v2_jobs_cancel(job_id: str):
    """Annule un job batch en attente ou en cours d'exécution."""
    manager = _get_manager()
    job = manager.cancel_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job introuvable : {job_id}")
    return job
