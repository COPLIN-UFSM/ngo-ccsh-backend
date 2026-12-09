from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from utils import response
from utils.filters import AliasOrderingFilter
from utils.pagination import PaginationWithSize

from usuarios.filters import UserFilterSet
from usuarios.models import Usuario

from .serializers import (
    ChangePasswordSerializer,
    PasswordChangeResponseSerializer,
    UserDetailsSerializer,
    UserListSerializer,
)


class UserListView(GenericAPIView):
    """
    View para listar usuários e criar um novo usuário
    """

    filter_backends = (DjangoFilterBackend, AliasOrderingFilter)
    serializer_class = UserListSerializer
    filterset_class = UserFilterSet
    ordering_fields = [
        "id",
        "cpf",
        "email",
        "data_criacao",
        "nome_pessoa",
        "administrador",
        "ativo",
    ]
    ordering_aliases = {
        "nome_pessoa": "pessoa__nome_pessoa",
        "administrador": "is_superuser",
    }

    @extend_schema(
        summary="Lista usuários",
        description="Retorna a lista de usuários, ativos ou inativos",
        operation_id="usuarios_list",
        responses={
            200: OpenApiResponse(description="Lista de usuários retornada com sucesso"),
            401: OpenApiResponse(description="Usuário não autenticado"),
            403: OpenApiResponse(
                description="Apenas administradores podem listar usuários"
            ),
        },
        tags=["usuários"],
    )
    def get(self, request):
        if not request.user.is_superuser:
            return response.not_admin_user()

        queryset = Usuario.objects.all().order_by("pessoa__id_pessoa_interna")
        if not request.query_params.get("ativo"):
            queryset = queryset.filter(ativo=True)
        queryset = self.filter_queryset(queryset)

        paginator = PaginationWithSize()
        page = paginator.paginate_queryset(queryset, request, self)
        serializer = self.serializer_class(page, many=True)

        if page is not None:
            return paginator.get_paginated_response(serializer.data)

        return Response(serializer.data, status=status.HTTP_200_OK)

    @extend_schema(
        summary="Cria novo usuário",
        description="Cria um novo usuário. Disponível apenas para administradores",
        responses={
            201: OpenApiResponse(description="Usuário criado com sucesso"),
            400: OpenApiResponse(description="Dados inválidos para criação do usuário"),
            403: OpenApiResponse(
                description="Apenas administradores podem criar usuários"
            ),
        },
        tags=["usuários"],
    )
    def post(self, request):
        if not request.user.is_superuser:
            return response.not_admin_user()

        serializer = self.serializer_class(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status.HTTP_400_BAD_REQUEST)
        serializer.save()
        return response.created("Usuário criado com sucesso.")


class UserDetailsView(APIView):
    """Retorna informações sobre um usuário em específico, dado seu ID"""

    permission_classes = [IsAuthenticated]
    serializer_class = UserDetailsSerializer

    @extend_schema(
        summary="Busca usuário",
        description="Retorna os dados de um usuário pelo ID.",
        operation_id="usuarios_retrieve_by_id",
        parameters=[
            OpenApiParameter(
                name="id",
                type=int,
                location="path",
                description="ID do usuário",
                required=True,
            )
        ],
        responses={
            200: OpenApiResponse(description="Dados do usuário retornados com sucesso"),
            403: OpenApiResponse(
                description="Usuários comuns só podem consultar a própria conta"
            ),
            404: OpenApiResponse(description="Usuário não encontrado"),
        },
        tags=["usuários"],
    )
    def get(self, request, *args, **kwargs):
        """
        Mostra dados de um usuário
        """

        id_usuario = kwargs["id"]
        if not request.user.is_superuser and id_usuario != request.user.id:
            return Response(
                {"detail": "Não é possível consultar os dados de outro usuário."},
                status=status.HTTP_403_FORBIDDEN,
            )

        try:
            user = Usuario.objects.get(id=id_usuario)
        except Usuario.DoesNotExist:
            return Response(
                {"detail": "Usuário não encontrado."},
                status=status.HTTP_404_NOT_FOUND,
            )
        serializer = self.serializer_class(user)
        return Response(serializer.data, status=status.HTTP_200_OK)

    @extend_schema(
        summary="Atualiza dados de um usuário",
        description="Atualiza parcialmente os dados de um usuário pelo ID.",
        parameters=[
            OpenApiParameter(
                name="id",
                type=int,
                location="path",
                description="ID do usuário",
                required=True,
            )
        ],
        responses={
            200: OpenApiResponse(
                description="Dados do usuário atualizados com sucesso"
            ),
            400: OpenApiResponse(description="Dados inválidos para atualização"),
            403: OpenApiResponse(
                description="Não é possível alterar dados de outro usuário"
            ),
            404: OpenApiResponse(description="Usuário não encontrado"),
        },
        tags=["usuários"],
    )
    def patch(self, request, *args, **kwargs):
        id_usuario = kwargs["id"]

        try:
            user = Usuario.objects.get(id=id_usuario)
        except Usuario.DoesNotExist:
            return Response(
                {"detail": "Usuário não encontrado!"}, status=status.HTTP_404_NOT_FOUND
            )

        serializer = self.serializer_class(user, data=request.data, partial=True)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        changes = {}
        for field, value in serializer.validated_data.items():
            if getattr(user, field) != value:
                changes[field] = value
        if not request.user.is_superuser:
            if user.id != request.user.id:
                return Response(
                    {
                        "detail": "Não é possível alterar dados de outro usuário sem ser administrador."
                    },
                    status=status.HTTP_403_FORBIDDEN,
                )
            elif "is_superuser" in changes:
                return Response(
                    {
                        "detail": "Não é possível conceder-se privilégio de administrador sem ser administrador!"
                    },
                    status=status.HTTP_403_FORBIDDEN,
                )
            elif "ativo" in changes:
                return Response(
                    {"detail": "Apenas um administrador pode (des)ativar sua conta!"},
                    status=status.HTTP_403_FORBIDDEN,
                )
            elif "cpf" in changes:
                return Response(
                    {"detail": "Apenas um administrador pode alterar o CPF."},
                    status=status.HTTP_403_FORBIDDEN,
                )
        elif user.id == request.user.id and "is_superuser" in changes:
            return Response(
                {
                    "detail": "Apenas outro usuário administrador pode remover seu privilégio de administrador!"
                },
                status=status.HTTP_403_FORBIDDEN,
            )
        serializer.save()
        return Response(
            {"changes": changes, "data": serializer.data},
            status.HTTP_200_OK,
        )

    @extend_schema(
        summary="Desativa usuário",
        description="Desativa um usuário utilizando seu ID.",
        parameters=[
            OpenApiParameter(
                name="id",
                type=int,
                location="path",
                description="ID do usuário a ser desativado",
                required=True,
            )
        ],
        responses={
            204: OpenApiResponse(description="Usuário desativado com sucesso"),
            401: OpenApiResponse(description="Não é possível desativar este usuário"),
            404: OpenApiResponse(description="Usuário não encontrado"),
        },
        tags=["usuários"],
    )
    def delete(self, request, *args, **kwargs):
        id_usuario = kwargs["id"]

        try:
            user = Usuario.objects.get(id=id_usuario)
        except Usuario.DoesNotExist:
            return Response(
                {"detail": "Usuário não encontrado."},
                status=status.HTTP_404_NOT_FOUND,
            )

        if user.id != request.user.id and not request.user.is_superuser:
            return response.not_admin_user()

        if user.id == request.user.id:
            return Response(
                {
                    "detail": "Apenas outro usuário administrador pode desativar sua conta!"
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        user.ativo = False
        user.save()

        return Response(status=status.HTTP_204_NO_CONTENT)


class ChangePasswordView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary="Altera senha",
        description=(
            "Altera a senha por ID. A própria conta exige a senha atual; "
            "administradores não precisam dela ao alterar a senha de outra conta."
        ),
        request=ChangePasswordSerializer,
        parameters=[
            OpenApiParameter(
                name="id",
                type=int,
                location="path",
                description="ID do usuário",
                required=True,
            )
        ],
        responses={
            200: OpenApiResponse(
                response=PasswordChangeResponseSerializer,
                description="Senha atualizada com sucesso",
            ),
            400: OpenApiResponse(description="Dados inválidos para alteração de senha"),
            401: OpenApiResponse(description="Senha atual incorreta"),
            403: OpenApiResponse(
                description="Não é possível alterar senha de outro usuário"
            ),
            404: OpenApiResponse(description="Usuário não cadastrado"),
        },
        tags=["usuários"],
    )
    def patch(self, request, *args, **kwargs):
        id_usuario = kwargs["id"]

        try:
            user = Usuario.objects.get(id=id_usuario)
        except Usuario.DoesNotExist:
            return Response(
                {"detail": "Usuário não encontrado!"}, status=status.HTTP_404_NOT_FOUND
            )

        is_admin = request.user.is_superuser
        changing_other = id_usuario != request.user.id

        if not is_admin and changing_other:
            return Response(
                {
                    "detail": "Apenas administradores podem trocar a senha de outros "
                    "usuários."
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        serializer = ChangePasswordSerializer(
            data=request.data,
            context={"user": user},
        )
        serializer.is_valid(raise_exception=True)

        if not changing_other:
            current_password = serializer.validated_data.get("senha_atual")
            if not current_password:
                return Response(
                    {"senha_atual": ["Informe a senha atual."]},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if not user.check_password(current_password):
                return Response(
                    {"detail": "Senha atual incorreta."},
                    status=status.HTTP_401_UNAUTHORIZED,
                )

        user.set_password(serializer.validated_data["senha"])
        user.save()

        return Response(
            {"detail": "Senha atualizada com sucesso!"},
            status=status.HTTP_200_OK,
        )
