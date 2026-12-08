"""Routes of the admin redesign's batch 3 (docs/scale/BATCH3.md)."""
from __future__ import annotations

from fastapi import APIRouter

from app.api.admin_console import needs_you as needs_you_mod
from app.core.auth.dependencies import AdminAuth
from app.db.core import SessionDep

router = APIRouter(prefix="/admin", tags=["admin-console"])


@router.get("/needs-you", summary="Every queue waiting on the team, with its oldest (cached 30 s)")
async def needs_you(session: SessionDep, user: AdminAuth) -> dict:
    return await needs_you_mod.needs_you(session)
