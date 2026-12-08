from fastapi import APIRouter, Request

from app.api.security import service
from app.api.security.schemas import PreferencesPatch, SecurityOverview
from app.core.auth.dependencies import DependsAuth
from app.db.core import SessionDep

router = APIRouter(prefix="/auth/security")


@router.get("/overview", summary="Who is signed in, from where, and what happened at the door")
async def security_overview(request: Request, session: SessionDep, user: DependsAuth) -> SecurityOverview:
    return SecurityOverview(**await service.overview(session, user, service.sid_of(request)))


@router.post("/sign-out-others", summary="End every session but this one")
async def sign_out_others(request: Request, session: SessionDep, user: DependsAuth) -> dict:
    return {"signed_out": await service.sign_out_others(session, user, service.sid_of(request))}


@router.patch("/preferences", summary="Whether a new device earns an email")
async def preferences(session: SessionDep, user: DependsAuth, body: PreferencesPatch) -> dict:
    user.notify_new_device = body.notify_new_device
    await session.commit()
    return {"notify_new_device": user.notify_new_device}


# ─── Trusted computers (admin O4): listed and revoked from My security ──────

from uuid import UUID  # noqa: E402

from app.api.audit import service as audit  # noqa: E402
from app.api.auth import trusted_devices as trusted  # noqa: E402
from app.core.rate_limit import account_or_address, limiter  # noqa: E402
from app.response import CustomHTTPException  # noqa: E402


@router.get("/trusted-devices", summary="Computers this admin trusted for 30 days (skip the two-factor code)")
@limiter.limit("60/minute", key_func=account_or_address)
async def list_trusted_devices(request: Request, session: SessionDep, user: DependsAuth) -> dict:
    rows = await trusted.list_live(session, user.id)
    this_id = trusted.current_id(request)
    return {"items": [trusted.as_dict(r, this_id) for r in rows], "trust_days": trusted.TRUST_DAYS}


@router.delete("/trusted-devices/{device_id}", summary="Stop trusting one computer")
@limiter.limit("30/minute", key_func=account_or_address)
async def revoke_trusted_device(request: Request, device_id: UUID, session: SessionDep, user: DependsAuth) -> dict:
    if not await trusted.revoke(session, user.id, device_id):
        raise CustomHTTPException(404, message="No such trusted computer", error_code="TRUSTED_DEVICE_NOT_FOUND")
    await audit.record(session, actor=user, action="admin.trusted_device_revoked", entity_type="user", entity_id=user.id,
                       summary="Stopped trusting a computer", details={"device_id": str(device_id)}, request=request)
    await session.commit()
    return {"revoked": 1}


@router.delete("/trusted-devices", summary="Stop trusting every computer")
@limiter.limit("10/minute", key_func=account_or_address)
async def revoke_all_trusted_devices(request: Request, session: SessionDep, user: DependsAuth) -> dict:
    count = await trusted.revoke_all(session, user.id, "user")
    await audit.record(session, actor=user, action="admin.trusted_devices_revoked_all", entity_type="user", entity_id=user.id,
                       summary=f"Stopped trusting {count} computer(s)", request=request)
    await session.commit()
    return {"revoked": count}
