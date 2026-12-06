from allauth.account.decorators import reauthentication_required
from allauth.socialaccount.models import SocialAccount
from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _

from thelist.accounts.consent import record_acceptance
from thelist.accounts.forms import ConsentForm
from thelist.accounts.gdpr import delete_account
from thelist.accounts.models import User

PROVIDER_NAMES = {"google": "Google", "github": "GitHub"}


class DisplayNameForm(forms.ModelForm):  # type: ignore[type-arg]
    class Meta:
        model = User
        fields = ("display_name",)


@login_required
def account_settings(request: HttpRequest) -> HttpResponse:
    user = request.user
    form = DisplayNameForm(request.POST or None, instance=user)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("Display name saved."))
        return HttpResponseRedirect(reverse("accounts:settings"))
    linked = set(SocialAccount.objects.filter(user=user).values_list("provider", flat=True))
    providers = [
        {"id": pid, "name": PROVIDER_NAMES.get(pid, pid.title()), "linked": pid in linked}
        for pid in settings.SOCIALACCOUNT_PROVIDERS
    ]
    return render(request, "accounts/settings.html", {"form": form, "providers": providers})


@login_required
def consent(request: HttpRequest) -> HttpResponse:
    next_url = request.GET.get("next") or request.POST.get("next") or ""
    if not url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        next_url = reverse("accounts:settings")
    form = ConsentForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        record_acceptance(request.user)  # type: ignore[arg-type]
        return HttpResponseRedirect(next_url)
    return render(request, "accounts/consent.html", {"form": form, "next": next_url})


@login_required
@reauthentication_required(allow_get=True)  # type: ignore[untyped-decorator]
def delete_account_view(request: HttpRequest) -> HttpResponse:
    """Delete the signed-in account after a recent sign-in check and a confirmation."""
    error = ""
    if request.method == "POST":
        if request.POST.get("confirm") == "yes":
            delete_account(request.user)  # type: ignore[arg-type]
            logout(request)
            messages.success(request, _("Your account and all your lists have been deleted."))
            return HttpResponseRedirect("/")
        error = _("Tick the box to confirm.")
    return render(request, "accounts/delete.html", {"error": error})
