"""Account background jobs: building and expiring data exports (spec §12)."""

from django.utils import timezone
from procrastinate.contrib.django import app

from thelist.accounts.gdpr import build_export
from thelist.accounts.models import DataExport


@app.task(name="accounts.export_data")
def export_data(export_id: int) -> None:
    export = DataExport.objects.select_related("user").filter(pk=export_id).first()
    if export is None:  # deleted along with its user
        return
    try:
        payload = build_export(export.user)
    except Exception:
        DataExport.objects.filter(pk=export_id).update(status=DataExport.Status.FAILED)
        raise
    DataExport.objects.filter(pk=export_id).update(
        status=DataExport.Status.READY, payload=payload, ready_at=timezone.now()
    )


@app.periodic(cron="0 * * * *")
@app.task(name="accounts.prune_exports", queueing_lock="accounts.prune_exports")
def prune_exports(timestamp: int) -> None:
    DataExport.objects.filter(expires_at__lt=timezone.now()).delete()
