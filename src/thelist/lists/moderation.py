"""Moderation actions: hide lists, suspend users (spec §11).

Visibility itself is enforced in thelist.lists.access; these functions set the state,
remove link-preview images and tell suspended users by email.
"""

from django.conf import settings
from django.core.mail import EmailMessage
from django.db import transaction
from django.db.models import QuerySet
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext as _

from thelist.accounts.admin_access import sync_staff_flags
from thelist.accounts.models import User
from thelist.lists.models import MovieList, Report
from thelist.lists.tasks import delete_og, delete_og_many, queue_og


def hide_list(lst: MovieList, reason: str) -> None:
    lst.hidden_at, lst.hidden_reason = timezone.now(), reason[:500]
    MovieList.objects.filter(pk=lst.pk).update(
        hidden_at=lst.hidden_at, hidden_reason=lst.hidden_reason
    )
    delete_og(lst)
    Report.objects.filter(list=lst, resolved_at__isnull=True).update(
        resolved_at=lst.hidden_at, resolution=Report.Resolution.HIDDEN
    )


def dismiss_reports(reports: QuerySet[Report]) -> int:
    return reports.filter(resolved_at__isnull=True).update(
        resolved_at=timezone.now(), resolution=Report.Resolution.DISMISSED
    )


def unhide_list(lst: MovieList) -> None:
    lst.hidden_at, lst.hidden_reason = None, ""
    MovieList.objects.filter(pk=lst.pk).update(hidden_at=None, hidden_reason="")
    queue_og(lst)


def _notify(user: User, subject: str, template: str, reason: str = "") -> None:
    context = {
        "user": user,
        "reason": reason,
        "settings_url": settings.SITE_URL.rstrip("/") + reverse("accounts:settings"),
    }
    body = render_to_string(template, context)
    msg = EmailMessage(subject, body, None, [user.email], reply_to=[settings.LEGAL_CONTACT_EMAIL])
    transaction.on_commit(msg.send)


def _site_language() -> translation.override:
    """Emails go out in the site's language, not in the moderator's admin language."""
    return translation.override(settings.LANGUAGE_CODE)


def suspend_user(user: User, reason: str) -> None:
    user.suspended_at, user.suspension_reason = timezone.now(), reason[:500]
    user.save(update_fields=["suspended_at", "suspension_reason"])
    sync_staff_flags(user)
    delete_og_many(list(MovieList.objects.filter(owner=user)))
    with _site_language():
        subject = _("Your thelist.video account has been suspended")
        _notify(user, subject, "accounts/email/suspended.txt", reason)


def unsuspend_user(user: User) -> None:
    user.suspended_at, user.suspension_reason = None, ""
    user.save(update_fields=["suspended_at", "suspension_reason"])
    sync_staff_flags(user)
    for lst in (
        MovieList.objects.select_related("owner")
        .filter(owner=user, hidden_at__isnull=True)
        .exclude(visibility=MovieList.Visibility.PRIVATE)
    ):
        queue_og(lst)
    with _site_language():
        subject = _("Your thelist.video account has been restored")
        _notify(user, subject, "accounts/email/restored.txt")
