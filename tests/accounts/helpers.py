"""Test helpers for simulating social logins without contacting a provider."""

from allauth.account.models import EmailAddress
from allauth.core import context
from allauth.socialaccount.helpers import complete_social_login
from allauth.socialaccount.models import SocialAccount, SocialLogin
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.http import HttpRequest, HttpResponse
from django.test import RequestFactory

from thelist.accounts.models import User


def _request() -> HttpRequest:
    request = RequestFactory().get("/accounts/github/login/callback/")
    SessionMiddleware(lambda r: HttpResponse()).process_request(request)
    MessageMiddleware(lambda r: HttpResponse()).process_request(request)
    request.user = AnonymousUser()
    return request


def provider_login(provider: str, *, email: str, verified: bool, uid: str = "123") -> HttpRequest:
    """Run a social login for ``email`` through allauth's real completion flow."""
    request = _request()
    with context.request_context(request):
        account = SocialAccount(provider=provider, uid=uid, extra_data={"email": email})
        sociallogin = SocialLogin(
            user=User(email=email),
            account=account,
            email_addresses=[EmailAddress(email=email, verified=verified, primary=True)],
            provider=account.get_provider(request),
        )
        sociallogin.state = {"process": "login"}
        complete_social_login(request, sociallogin)
    return request
