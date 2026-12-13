"""GDPR self-service: account deletion and data export (spec §12)."""

from datetime import datetime
from typing import Any

from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from allauth.socialaccount.models import SocialAccount
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from thelist.accounts.models import User
from thelist.lists.access import HEAVY_MOVIE_FIELDS, can_have_preview
from thelist.lists.models import (
    ListBookmark,
    ListImport,
    MovieList,
    OwnedCopy,
    Report,
    WatchSession,
)
from thelist.lists.tasks import delete_og_many
from thelist.mail.tasks import purge_mail_to


def delete_account(user: User) -> None:
    """Hard-delete the user and everything that belongs to them.

    Cascades remove lists, items, social accounts, MFA devices, email addresses and
    policy acceptances. Preview images are files, so they are removed explicitly: once
    before the delete and once after commit, in case a render finished in between.
    """
    lists = list(MovieList.objects.filter(owner=user))
    delete_og_many(lists)
    addresses = {
        user.email,
        *EmailAddress.objects.filter(user=user).values_list("email", flat=True),
    }
    with transaction.atomic():
        purge_mail_to(addresses)  # sign-in codes and notices still in the job queue
        user.delete()
        transaction.on_commit(lambda: delete_og_many(lists))


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _still_public(lst: MovieList) -> bool:
    return lst.visibility == MovieList.Visibility.PUBLIC and can_have_preview(lst)


def build_export(user: User) -> dict[str, Any]:
    """Everything we hold about ``user``, without secrets (spec §12)."""
    base = settings.SITE_URL.rstrip("/")
    lists = []
    for lst in MovieList.objects.filter(owner=user).order_by("created_at"):
        items = [
            {
                "position": item.position,
                "tmdb_id": item.movie.tmdb_id,
                "title": item.movie.title,
                "note": item.note,
                "poster": item.poster.file_path if item.poster else None,
                "added_at": _iso(item.added_at),
            }
            for item in lst.items.select_related("movie", "poster").defer(*HEAVY_MOVIE_FIELDS)
        ]
        lists.append(
            {
                "title": lst.title,
                "description": lst.description,
                "visibility": lst.visibility,
                "hidden_at": _iso(lst.hidden_at),
                "hidden_reason": lst.hidden_reason,
                "created_at": _iso(lst.created_at),
                "updated_at": _iso(lst.updated_at),
                "url": base + lst.canonical_url(),
                "items": items,
            }
        )
    passkeys = [
        {
            "type": a.type,
            "name": (a.data or {}).get("name", "") if a.type == Authenticator.Type.WEBAUTHN else "",
            "created_at": _iso(a.created_at),
            "last_used_at": _iso(a.last_used_at),
        }
        for a in Authenticator.objects.filter(user=user).order_by("created_at")
    ]
    return {
        "generated_at": timezone.now().isoformat(),
        "profile": {
            "email": user.email,
            "display_name": user.display_name,
            "watch_region": user.watch_region,
            "show_owned_badges": user.show_owned_badges,
            "date_joined": _iso(user.date_joined),
            "last_login": _iso(user.last_login),
            "email_addresses": [
                {"email": e.email, "verified": e.verified, "primary": e.primary}
                for e in EmailAddress.objects.filter(user=user)
            ],
        },
        "sign_in_methods": {
            "providers": [
                {"provider": s.provider, "uid": s.uid, "date_joined": _iso(s.date_joined)}
                for s in SocialAccount.objects.filter(user=user)
            ],
            "passkeys": passkeys,
        },
        "policy_acceptances": [
            {"version": p.version, "accepted_at": _iso(p.accepted_at)}
            for p in user.policy_acceptances.order_by("accepted_at")
        ],
        "moderation": {
            "suspended_at": _iso(user.suspended_at),
            "suspension_reason": user.suspension_reason,
        },
        "lists": lists,
        "imports": [
            {
                "list": i.list.title,
                "status": i.status,
                "rows": i.total_rows,
                "added": i.added_count,
                "skipped": i.skipped_count,
                "failed": i.failed_count,
                "created_at": _iso(i.created_at),
                "finished_at": _iso(i.finished_at),
            }
            for i in ListImport.objects.filter(user=user).select_related("list")
        ],
        "reports_made": [
            {
                # Another user's list: name it only while anyone may still see it.
                "list": r.list.title if _still_public(r.list) else "(no longer public)",
                "reason": r.reason,
                "details": r.details,
                "created_at": _iso(r.created_at),
                "resolution": r.resolution,
            }
            for r in Report.objects.filter(reporter=user).select_related("list__owner")
        ],
        "saved_lists": [
            {
                "list": (
                    b.list.title
                    if b.list.owner_id == user.pk or _still_public(b.list)
                    else "(no longer public)"
                ),
                "saved_at": _iso(b.created_at),
            }
            for b in ListBookmark.objects.filter(user=user).select_related("list__owner")
        ],
        "watch_checklists": [
            {
                "name": s.name,
                "track_dates": s.track_dates,
                "created_at": _iso(s.created_at),
                "list": (
                    s.list.title
                    if s.list.owner_id == user.pk or _still_public(s.list)
                    else "(no longer public)"
                ),
                "entries": [
                    {
                        "tmdb_id": e.movie.tmdb_id,
                        "title": e.movie.title,
                        "watched_on": e.watched_on.isoformat() if e.watched_on else None,
                        "created_at": _iso(e.created_at),
                    }
                    for e in s.entries.select_related("movie")
                    .defer(*HEAVY_MOVIE_FIELDS)
                    .order_by("created_at")
                ],
            }
            for s in WatchSession.objects.filter(user=user).select_related("list__owner")
        ],
        "owned_copies": [
            {
                "tmdb_id": c.movie.tmdb_id,
                "title": c.movie.title,
                "format": c.format,
                "format_label": str(c.get_format_display()),
                "is_steelbook": c.is_steelbook,
                "is_collectors": c.is_collectors,
                "location": c.location,
                "note": c.note,
                "created_at": _iso(c.created_at),
                "updated_at": _iso(c.updated_at),
            }
            for c in OwnedCopy.objects.filter(user=user)
            .select_related("movie")
            .defer(*HEAVY_MOVIE_FIELDS)
            .order_by("created_at", "pk")
        ],
    }
