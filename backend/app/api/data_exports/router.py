"""“Download my data” (app/api/data_exports/service.py)."""
import uuid

from fastapi import APIRouter, Request, Response

from app.api.data_exports import service
from app.core.auth.dependencies import UserAuth
from app.core.rate_limit import limiter
from app.db.core import SessionDep

router = APIRouter(prefix="/user", tags=["user"])


@router.post("/data-export", summary="Ask for a copy of everything held about me")
@limiter.limit("5/hour")
async def ask_for_my_data(request: Request, response: Response, session: SessionDep, user: UserAuth) -> dict:
    """Made in the background; an email says when it is ready (7 days to
    download). One at a time (409 EXPORT_IN_PROGRESS), three a day (429
    EXPORT_DAILY_LIMIT)."""
    response.headers["Cache-Control"] = "no-store"
    return await service.request_export(session, user)


@router.get("/data-export", summary="My data exports, newest first")
async def my_data_exports(response: Response, session: SessionDep, user: UserAuth) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return {"items": await service.mine(session, user.id)}


@router.get("/data-export/{export_id}/download", summary="A short-lived link to download my data")
@limiter.limit("20/hour")
async def download_my_data(request: Request, response: Response, session: SessionDep, user: UserAuth, export_id: uuid.UUID) -> dict:
    """`url`: good for 10 minutes. 404 for anyone else's; 409 EXPORT_NOT_READY
    while it is being made or once it expired."""
    response.headers["Cache-Control"] = "no-store"
    return {"url": await service.download(session, user.id, export_id), "expires_in": service.LINK_SECONDS}
