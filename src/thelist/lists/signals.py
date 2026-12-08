"""Keep link previews in step with posters that finish downloading after a render."""

from typing import Any

from django.db.models import Q
from django.db.models.signals import post_save
from django.dispatch import receiver

from thelist.catalog.models import Poster
from thelist.lists import access
from thelist.lists.models import MovieList
from thelist.lists.tasks import queue_og


@receiver(post_save, sender=Poster, dispatch_uid="lists.poster_ready_refreshes_og")
def poster_ready(
    sender: type[Poster], instance: Poster, update_fields: Any = None, **kwargs: Any
) -> None:
    if instance.status != Poster.Status.READY:
        return
    if update_fields is not None and "status" not in update_fields:
        return
    shows_it = Q(items__poster=instance) | Q(
        items__poster__isnull=True, items__movie__default_poster=instance
    )
    lists = (
        MovieList.objects.filter(access.UNMODERATED)
        .exclude(visibility=MovieList.Visibility.PRIVATE)
        .filter(shows_it)
        .select_related("owner")
    )
    # The render task compares content hashes, so lists where it isn't in the first four
    # cost one cheap no-op job.
    for lst in lists.distinct():
        queue_og(lst)
