"""GDPR self-service: account deletion (and, from Task 3, data export). Spec §12."""

from django.db import transaction

from thelist.accounts.models import User
from thelist.lists.models import MovieList
from thelist.lists.tasks import delete_og


def delete_account(user: User) -> None:
    """Hard-delete the user and everything that belongs to them.

    Cascades remove lists, items, social accounts, MFA devices, email addresses and
    policy acceptances. Preview images are files, so they are removed explicitly: once
    before the delete and once after commit, in case a render finished in between.
    """
    lists = list(MovieList.objects.filter(owner=user))
    for lst in lists:
        delete_og(lst)
    with transaction.atomic():
        user.delete()

        def _sweep() -> None:
            for lst in lists:
                delete_og(lst)

        transaction.on_commit(_sweep)
