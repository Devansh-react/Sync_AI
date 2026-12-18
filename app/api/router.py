"""Versioned API router composition."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.admin.companies import router as admin_companies_router
from app.api.routes.answers import router as answers_router
from app.api.routes.events import router as events_router
from app.api.routes.health import router as health_router

api_router = APIRouter()
api_router.include_router(health_router)
api_router.include_router(admin_companies_router)
api_router.include_router(events_router)
api_router.include_router(answers_router)
