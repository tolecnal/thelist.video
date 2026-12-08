from django.urls import path, re_path

from thelist.accounts import auth_views, views

app_name = "accounts"

urlpatterns = [
    path("", views.account_settings, name="settings"),
    path("consent/", views.consent, name="consent"),
    path("delete/", views.delete_account_view, name="delete"),
    path("export/", views.export_start, name="export_start"),
    path("export/status/", views.export_status, name="export_status"),
    path("export/<int:pk>/download/", views.export_download, name="export_download"),
    # Served ahead of allauth's URLs of the same path (see auth_views).
    path("signup/", auth_views.signup),
    path("login/code/", auth_views.gone),
    path("login/code/confirm/", auth_views.gone),
    re_path(r"^password/", auth_views.gone),  # accounts have no passwords
    path("2fa/webauthn/keys/<int:pk>/remove/", auth_views.remove_passkey),
]
