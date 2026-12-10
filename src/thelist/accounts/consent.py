"""Policy acceptance: who has accepted the current privacy policy and terms."""

from django.conf import settings

from thelist.accounts.models import PolicyAcceptance, User

_CACHE_ATTR = "_thelist_policy_ok"


def has_any_acceptance(user: User) -> bool:
    """Whether the user has accepted any version of the policy (and thus confirmed their age)."""
    return PolicyAcceptance.objects.filter(user=user).exists()


def has_current_acceptance(user: User) -> bool:
    cached = getattr(user, _CACHE_ATTR, None)
    if cached is not None and cached[0] == settings.POLICY_VERSION:
        return bool(cached[1])
    ok = PolicyAcceptance.objects.filter(user=user, version=settings.POLICY_VERSION).exists()
    setattr(user, _CACHE_ATTR, (settings.POLICY_VERSION, ok))
    return ok


def record_acceptance(user: User) -> PolicyAcceptance:
    acceptance, _ = PolicyAcceptance.objects.get_or_create(
        user=user, version=settings.POLICY_VERSION
    )
    setattr(user, _CACHE_ATTR, (settings.POLICY_VERSION, True))
    return acceptance
