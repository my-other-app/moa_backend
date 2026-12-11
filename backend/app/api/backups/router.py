from fastapi import APIRouter, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.api.audit import service as audit
from app.core.auth.permissions import ExportDataAuth
from app.core.rate_limit import limiter
from app.core.response.base_model import CustomBaseModel
from app.db.core import SessionDep
from app.api.backups import offsite, service

router = APIRouter(prefix="/admin/backups", tags=["backups"])


class BackupOut(CustomBaseModel):
    name: str
    size_bytes: int
    created_at: str
    # Where the off-site copy went (s3 key), or why it did not; both None
    # when off-site copies are off (APP_BACKUP_S3_BUCKET unset).
    offsite_key: str | None = None
    offsite_error: str | None = None
    # Kept by the nightly prune and refused by DELETE until unpinned.
    pinned: bool = False
    # Batch 22 (S7): the admin's label, who took it (null: the nightly run),
    # and when the prune will remove it (null: pinned, or no age limit).
    label: str | None = None
    created_by: dict | None = None
    expires_at: str | None = None


class NightlyOut(CustomBaseModel):
    # ok | failed | late (no good run in 26 h) | never
    state: str
    last_run_at: str | None = None
    last_ok_at: str | None = None
    ok: bool | None = None
    name: str | None = None
    size_bytes: int | None = None
    last_ok_size_bytes: int | None = None
    error: str | None = None


class BackupListOut(CustomBaseModel):
    items: list[BackupOut]
    directory: str
    # So the dashboard can say "this is on the same disk as the database"
    # without hard-coding an assumption about where that is.
    is_offsite: bool = False
    # The scheduled 03:00 IST run (scripts/backup.py); state "never" until it
    # has run once with this version.
    nightly: NightlyOut | None = None
    # Batch 22 (S7): APP_BACKUP_KEEP_DAYS; null when snapshots are not pruned by age.
    keep_days: int | None = None


class BackupIn(BaseModel):
    label: str | None = Field(None, max_length=120)


def _out(backup: service.Backup, copy: service.OffsiteResult | None = None) -> BackupOut:
    return BackupOut(
        name=backup.name,
        size_bytes=backup.size_bytes,
        created_at=backup.created_at.isoformat(),
        offsite_key=copy.key if copy else None,
        offsite_error=copy.error if copy else None,
        pinned=backup.pinned,
        label=backup.label,
        created_by=backup.created_by,
        expires_at=(lambda at: at.isoformat() if at else None)(service.expires_at(backup)),
    )


@router.get("", summary="List database snapshots (admin)")
async def list_backups(admin: ExportDataAuth) -> BackupListOut:
    return BackupListOut(
        items=[_out(b) for b in service.list_backups()],
        directory=str(service.backup_dir()),
        is_offsite=offsite.enabled(),
        nightly=NightlyOut(**service.nightly_status()),
        keep_days=service.keep_days(),
    )


@router.post("", summary="Take a database snapshot (admin)")
# Dumping is IO-heavy on a small instance, and nothing is gained by running
# several at once.
@limiter.limit("3/hour")
async def create_backup(
    request: Request, session: SessionDep, admin: ExportDataAuth, body: BackupIn | None = None,
) -> BackupOut:
    backup = await service.create_backup()
    label = " ".join(((body.label if body else None) or "").split()) or None
    service.write_meta(backup.name, label=label,
                       created_by={"id": admin.id, "name": getattr(admin, "full_name", None) or getattr(admin, "email", None)})
    backup.label = label
    backup.created_by = service.read_meta(backup.name).get("created_by")
    copy = await service.copy_offsite(backup)
    await audit.record(session, actor=admin, entity_type="backup", action="backup.create",
        entity_id=backup.name, details={"label": label},
        request=request,
    )
    await session.commit()
    return _out(backup, copy)


@router.get("/{name}", summary="Download a database snapshot (admin)")
async def download_backup(
    name: str, request: Request, session: SessionDep, admin: ExportDataAuth
) -> FileResponse:
    """
    Hands over the entire database in one response, so it is logged before the
    file is sent rather than after -- a download that fails halfway still
    happened as far as anyone reviewing the log is concerned.
    """
    path = service.path_for_download(name)
    await audit.record(session, actor=admin, entity_type="backup", action="backup.download", entity_id=name, request=request
    )
    await session.commit()
    return FileResponse(
        path, media_type="application/octet-stream", filename=name
    )


@router.delete("/{name}", summary="Delete a database snapshot (admin)")
async def delete_backup(
    name: str, request: Request, session: SessionDep, admin: ExportDataAuth
) -> dict:
    service.delete_backup(name)
    await audit.record(session, actor=admin, entity_type="backup", action="backup.delete", entity_id=name, request=request
    )
    await session.commit()
    return {"deleted": name}


@router.post("/{name}/pin", summary="Pin a database snapshot (admin)")
async def pin_backup(
    name: str, request: Request, session: SessionDep, admin: ExportDataAuth
) -> BackupOut:
    backup = service.set_pin(name, True)
    await audit.record(session, actor=admin, entity_type="backup", action="backup.pin", entity_id=name, request=request)
    await session.commit()
    return _out(backup)


@router.delete("/{name}/pin", summary="Unpin a database snapshot (admin)")
async def unpin_backup(
    name: str, request: Request, session: SessionDep, admin: ExportDataAuth
) -> BackupOut:
    backup = service.set_pin(name, False)
    await audit.record(session, actor=admin, entity_type="backup", action="backup.unpin", entity_id=name, request=request)
    await session.commit()
    return _out(backup)
