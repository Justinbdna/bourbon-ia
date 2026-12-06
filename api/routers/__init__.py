"""
api/routers/__init__.py — Agrégation des routeurs FastAPI Bourbon.IA
"""

try:
    from api.routers.classification import router as classification_router
    from api.routers.compliance import router as compliance_router
    from api.routers.dossiers import router as dossiers_router
    from api.routers.health import router as health_router
    from api.routers.jobs import router as jobs_router
except ModuleNotFoundError:
    from routers.classification import router as classification_router
    from routers.compliance import router as compliance_router
    from routers.dossiers import router as dossiers_router
    from routers.health import router as health_router
    from routers.jobs import router as jobs_router

__all__ = [
    "health_router",
    "dossiers_router",
    "classification_router",
    "compliance_router",
    "jobs_router",
]
