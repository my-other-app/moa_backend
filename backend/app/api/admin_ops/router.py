"""Every route of the admin portal's operator tools, for app/api/router.py."""
from fastapi import APIRouter

from app.api.admin_ops import admins, disputes, password_reset, jobs_admin, payouts, refunds, settings_router, suppressions, whatsapp_templates
from app.api.admin_ops import club_reject as _club_reject  # noqa: F401 - registers the rejection mail's job
from app.api.club_balance.router import admin_router as payout_runs_router

router = APIRouter()
for sub in (
    settings_router.ops_router,
    settings_router.router,
    admins.router,
    admins.public_router,
    password_reset.router,
    payouts.router,
    payout_runs_router,
    disputes.router,
    refunds.router,
    jobs_admin.router,
    suppressions.router,
    whatsapp_templates.router,
):
    router.include_router(sub)
