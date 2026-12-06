from typing import Any

from django.http import Http404, HttpRequest, HttpResponse
from django.urls import URLPattern, path

app_name = "lists"


def _pending(request: HttpRequest, **kwargs: Any) -> HttpResponse:  # replaced in Task 2
    raise Http404


urlpatterns: list[URLPattern] = [
    path("l/<slug:slug>-<str:short_id>/", _pending, name="detail"),
    path("u/<str:token>/", _pending, name="shared"),
]
