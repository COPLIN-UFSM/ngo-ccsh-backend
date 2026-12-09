from datetime import datetime

from django.contrib.auth import authenticate
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils.encoding import force_str
from django.utils.http import urlsafe_base64_decode
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from rest_framework_simplejwt.settings import api_settings
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenRefreshView
from usuarios.models import Usuario

from autenticacao.serializers import (
    DetailResponseSerializer,
    EmailRequestSerializer,
    LoginRequestSerializer,
    LoginResponseSerializer,
    PasswordResetConfirmSerializer,
)
from autenticacao.services import trigger_password_reset_flow


class LoginView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "login"

    @extend_schema(
        summary="Login",
        description="Autentica o usuário e retorna os tokens JWT de acesso e atualização.",
        request=LoginRequestSerializer,
        responses={
            200: OpenApiResponse(
                response=LoginResponseSerializer,
                description="Login realizado com sucesso.",
            ),
            400: OpenApiResponse(
                response=DetailResponseSerializer,
                description="CPF ou senha não informados.",
            ),
            401: OpenApiResponse(
                response=DetailResponseSerializer,
                description="Credenciais inválidas ou usuário inativo.",
            ),
            429: OpenApiResponse(description="Limite de tentativas excedido."),
        },
        auth=[],
        tags=["autenticacao"],
    )
    def post(self, request):
        username = request.data.get("cpf")
        password = request.data.get("senha")

        if not username or not password:
            return Response(
                {"detail": "Por favor insira o cpf e a senha."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user = authenticate(username=username, password=password)
        if user is None:
            return Response(
                {
                    "detail": "Falha na autenticação.",
                },
                status=status.HTTP_401_UNAUTHORIZED,
            )

        if not user.ativo:
            return Response(
                {
                    "detail": "O usuário está inativo e não pode fazer login no sistema.",
                },
                status=status.HTTP_401_UNAUTHORIZED,
            )

        user.last_login = datetime.now()
        user.save()

        refresh = RefreshToken.for_user(user=user)
        refresh["is_superuser"] = user.is_superuser
        refresh["cpf"] = user.get_username()

        return Response(
            {
                "refresh": str(refresh),
                "token": str(refresh.access_token),
            },
            status=status.HTTP_200_OK,
        )


class RecoverPasswordView(APIView):
    """Recupera a senha com email"""

    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "password_recovery"

    @extend_schema(
        summary="Recupera senha",
        description=(
            "Inicia o fluxo de recuperação de senha via email. A resposta não "
            "revela se o endereço está cadastrado."
        ),
        request=EmailRequestSerializer,
        responses={
            200: OpenApiResponse(
                response=DetailResponseSerializer,
                description="Se houver uma conta ativa, enviaremos um link.",
            ),
            400: OpenApiResponse(
                response=DetailResponseSerializer,
                description="Email não informado.",
            ),
            429: OpenApiResponse(description="Limite de tentativas excedido."),
        },
        auth=[],
        tags=["autenticacao"],
    )
    def post(self, request):
        serializer = EmailRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data["email"]
        user = Usuario.objects.filter(email=email).first()
        if user is not None and user.is_active:
            trigger_password_reset_flow(user=user)

        return Response(
            {
                "detail": (
                    "Se houver uma conta ativa associada a este e-mail, enviaremos "
                    "um link para redefinir a senha."
                )
            },
            status=status.HTTP_200_OK,
        )


class ResetPasswordView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    @extend_schema(
        summary="Confirma a redefinição de senha",
        description=(
            "Valida um token de redefinição de uso único e define uma nova senha."
        ),
        request=PasswordResetConfirmSerializer,
        responses={
            200: DetailResponseSerializer,
            400: DetailResponseSerializer,
        },
        auth=[],
        tags=["autenticacao"],
    )
    def post(self, request):
        serializer = PasswordResetConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            user_id = int(force_str(urlsafe_base64_decode(data["uid"])))
        except (TypeError, ValueError, OverflowError, UnicodeDecodeError):
            user_id = None

        user = (
            Usuario.objects.filter(pk=user_id).first() if user_id is not None else None
        )
        if (
            user is None
            or not user.is_active
            or not default_token_generator.check_token(user, data["token"])
        ):
            return Response(
                {"detail": "Link inválido ou expirado."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            validate_password(data["senha"], user=user)
        except DjangoValidationError as exc:
            return Response(
                {"senha": exc.messages},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user.set_password(data["senha"])
        user.save(update_fields=["password"])
        return Response(
            {"detail": "Senha redefinida com sucesso."},
            status=status.HTTP_200_OK,
        )


class ActiveUserTokenRefreshSerializer(TokenRefreshSerializer):
    def validate(self, attrs):
        refresh = RefreshToken(attrs["refresh"])
        user_id = refresh.get(api_settings.USER_ID_CLAIM)
        user = Usuario.objects.filter(**{api_settings.USER_ID_FIELD: user_id}).first()
        if user is None or not user.is_active:
            raise AuthenticationFailed("Usuário inativo ou inexistente.")
        return super().validate(attrs)


class ActiveUserTokenRefreshView(TokenRefreshView):
    serializer_class = ActiveUserTokenRefreshSerializer
