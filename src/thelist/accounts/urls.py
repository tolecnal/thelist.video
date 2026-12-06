from django.urls import path

from thelist.accounts import auth_views, views

app_name = "accounts"

urlpatterns = [
    path("", views.account_settings, name="settings"),
    path("consent/", views.consent, name="consent"),
    path("delete/", views.delete_account_view, name="delete"),
    # Served ahead of allauth's URLs of the same path (see auth_views).
    path("signup/", auth_views.signup),
    path("login/code/", auth_views.gone),
    path("login/code/confirm/", auth_views.gone),
    path("2fa/webauthn/keys/<int:pk>/remove/", auth_views.remove_passkey),
]
