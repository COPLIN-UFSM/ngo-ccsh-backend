from django.urls import path

from autenticacao.views import (
    ActiveUserTokenRefreshView,
    LoginView,
    RecoverPasswordView,
    ResetPasswordView,
)

app_name = "autenticacao"

urlpatterns = [
    path("login/", LoginView.as_view(), name="login"),
    path(
        "token/refresh/",
        ActiveUserTokenRefreshView.as_view(),
        name="token_refresh",
    ),
    path("recuperar-senha/", RecoverPasswordView.as_view(), name="recuperar_senha"),
    path("redefinir-senha/", ResetPasswordView.as_view(), name="redefinir_senha"),
]
