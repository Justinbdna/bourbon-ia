"""
api/routers/jobs.py — File de jobs batch asynchrones (/api/v2/jobs/*)
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

try:
    from api.schemas import BatchJobSubmitPayload, BatchJobSubmitRequest
except ModuleNotFoundError:
    from schemas import BatchJobSubmitPayload, BatchJobSubmitRequest

router = APIRouter(tags=["jobs"])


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

    try:
        from api.services.batch_job_queue import get_default_job_manager
    except ModuleNotFoundError:
        from services.batch_job_queue import get_default_job_manager

    manager = get_default_job_manager()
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


@router.get("/api/v2/jobs/{job_id}")
async def v2_jobs_status(job_id: str):
    """Retourne l'état d'avancement et les résultats d'un job batch."""
    try:
        from api.services.batch_job_queue import get_default_job_manager
    except ModuleNotFoundError:
        from services.batch_job_queue import get_default_job_manager

    manager = get_default_job_manager()
    job = manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job introuvable : {job_id}")
    return job
