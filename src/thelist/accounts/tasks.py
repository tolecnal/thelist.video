"""Account background jobs: data exports (spec §12) and admin flag upkeep."""

from allauth.account.models import EmailAddress
from django.db.models import Q
from django.utils import timezone
from procrastinate.contrib.django import app

from thelist.accounts import admin_access
from thelist.accounts.gdpr import build_export
from thelist.accounts.models import DataExport, User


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
        status=DataExport.Status.READY,
        payload=DataExport.encrypt_payload(payload),
        ready_at=timezone.now(),
    )


@app.periodic(cron="0 * * * *")
@app.task(name="accounts.prune_exports", queueing_lock="accounts.prune_exports")
def prune_exports(timestamp: int) -> None:
    DataExport.objects.filter(expires_at__lt=timezone.now()).delete()


@app.periodic(cron="23 * * * *")
@app.task(name="accounts.sync_staff_flags", queueing_lock="accounts.sync_staff_flags")
def sync_staff_flags(timestamp: int) -> None:
    """Catch changes no signal sees, such as ADMIN_EMAILS edited between deploys."""
    emails = Q()
    for email in admin_access.admin_emails():
        emails |= Q(email__iexact=email)
    allowlisted = (
        list(EmailAddress.objects.filter(emails, verified=True).values_list("user_id", flat=True))
        if emails
        else []
    )
    staff_or_allowlisted = Q(is_staff=True) | Q(is_superuser=True) | Q(pk__in=allowlisted)
    for user in User.objects.filter(staff_or_allowlisted):
        admin_access.sync_staff_flags(user)
