from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme

from thelist.accounts.consent import record_acceptance
from thelist.accounts.forms import ConsentForm


@login_required
def account_settings(request: HttpRequest) -> HttpResponse:
    return render(request, "accounts/settings.html")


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
