"""Batch 13: certificate samples under samples/ expire at APP_SAMPLE_CACHE_DAYS (30)."""
from sqlalchemy import delete

from app.api.events import doc_cache_sweep as sweep
from app.api.models import ScheduledRuns
from app.config import settings
from app.core.storage.bucket import prefix
from tests.test_doc_cache_sweep import HEX, NOW, FakeBucket


async def test_old_samples_go_and_nothing_else(session, monkeypatch):
    monkeypatch.setattr(settings, "SAMPLE_CACHE_DAYS", 30)
    await session.execute(delete(ScheduledRuns).where(ScheduledRuns.name == sweep.SAMPLE_JOB))
    await session.commit()
    b = FakeBucket()
    base = prefix("samples")
    old_png = b.add(f"{base}certificate/12/3-{HEX}.png", 31)
    old_json = b.add(f"{base}certificate/12/3-{HEX}.json", 31)
    new = b.add(f"{base}certificate/12/4-{HEX}.png", 2)
    odd = b.add(f"{base}certificate/12/notes.txt", 90)
    doc = b.add(f"{prefix('docs')}certificate/x/1-{HEX}.pdf", 90)

    done = await sweep.run_samples_if_due(session, NOW, client=b, pause=0)
    assert done["deleted"] == 2 and done["newer"] == 1 and done["unknown"] == 1
    assert set(b.objects) == {new, odd, doc} and old_png not in b.objects and old_json not in b.objects
    assert all(call["Prefix"] == base for call in b.lists)
    # Once a day.
    assert await sweep.run_samples_if_due(session, NOW, client=b, pause=0) is None


async def test_off_at_zero(session, monkeypatch):
    monkeypatch.setattr(settings, "SAMPLE_CACHE_DAYS", 0)
    assert await sweep.run_samples_if_due(session, NOW, client=FakeBucket(), pause=0) is None
