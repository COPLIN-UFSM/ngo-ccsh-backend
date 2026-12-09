from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import status, viewsets
from rest_framework.exceptions import MethodNotAllowed, PermissionDenied
from rest_framework.filters import SearchFilter
from rest_framework.response import Response
from utils.filters import AliasOrderingFilter

from entidades.filters import PessoaFilterSet, ServidorFilterSet, UnidadeFilterSet
from entidades.models import (
    Centro,
    Curso,
    Discente,
    Email,
    Pessoa,
    Servidor,
    SituacaoUnidade,
    Telefone,
    TipoUnidade,
    Unidade,
)
from entidades.serializers import (
    CentroSerializer,
    CursoSerializer,
    DiscenteSerializer,
    EmailSerializer,
    PessoaSerializer,
    ServidorSerializer,
    SituacaoUnidadeSerializer,
    TelefoneSerializer,
    TipoUnidadeSerializer,
    UnidadeSerializer,
)

detailNotAllowed = "Método não permitido para elementos cadastrados no SIE."


class _SIESyncListMixin:
    def list(self, request, *args, **kwargs):
        self.get_queryset().model.objects.synchronize_sie_records(missing_only=True)
        return super().list(request, *args, **kwargs)


class TipoUnidadeViewSet(viewsets.ModelViewSet):
    queryset = TipoUnidade.objects.all().order_by("id_tipo_unidade")
    serializer_class = TipoUnidadeSerializer
    http_method_names = ["get"]


class SituacaoUnidadeViewSet(viewsets.ModelViewSet):
    queryset = SituacaoUnidade.objects.all().order_by("id_situacao_unidade")
    serializer_class = SituacaoUnidadeSerializer
    http_method_names = ["get"]


class CentroViewSet(_SIESyncListMixin, viewsets.ModelViewSet):
    queryset = Centro.objects.all().order_by("nome_centro")
    serializer_class = CentroSerializer
    http_method_names = ["get", "post", "patch"]

    def partial_update(self, request, *args, **kwargs):
        centro: Centro = self.get_object()

        if centro.centro_sie is not None:
            raise MethodNotAllowed(detail=detailNotAllowed, method="PATCH")

        serializer = self.get_serializer(centro, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)

        serializer.save()
        return Response(serializer.data)


class UnidadeViewSet(_SIESyncListMixin, viewsets.ModelViewSet):
    queryset = (
        Unidade.objects.all()
        .select_related("centro", "tipo_unidade", "situacao_unidade")
        .order_by("id_unidade_interna")
    )

    http_method_names = ["get", "post", "patch"]

    ordering_fields = [
        "id_unidade_interna",
        "nome_unidade",
        "cod_estruturado",
        "centro",
        "tipo_unidade",
        "situacao_unidade",
    ]
    ordering_aliases = {
        "centro": "centro__nome_centro",
        "tipo_unidade": "tipo_unidade__tipo_unidade",
        "situacao_unidade": "situacao_unidade__situacao_unidade",
    }
    filter_backends = (DjangoFilterBackend, AliasOrderingFilter)
    serializer_class = UnidadeSerializer
    filterset_class = UnidadeFilterSet

    def partial_update(
        self, request: object, *args: object, **kwargs: object
    ) -> Response:
        unidade: Unidade = self.get_object()
        unidade_fields = [
            "id_unidade_interna",
            "nome_unidade",
            "cod_estruturado",
            "id_centro",
            "id_tipo_unidade",
            "id_situacao_unidade",
        ]
        data_sent = request.data.keys()
        field_errors = []
        if unidade.unidade_sie is not None:
            for field in data_sent:
                if field in unidade_fields:
                    field_errors.append(
                        {
                            field: "Este campo não pode ser alterado em uma Unidade do SIE"
                        }
                    )
            if field_errors:
                return Response(field_errors, status=status.HTTP_400_BAD_REQUEST)

        serializer = self.get_serializer(unidade, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)

        serializer.save()
        return Response(serializer.data)


class CursoViewSet(viewsets.ModelViewSet):
    queryset = Curso.objects.all().select_related("centro").order_by("id_curso")
    serializer_class = CursoSerializer
    http_method_names = ["get"]

    search_fields = ["nome_curso"]
    filter_backends = (SearchFilter,)


class PessoaViewSet(_SIESyncListMixin, viewsets.ModelViewSet):
    queryset = (
        Pessoa.objects.all()
        .prefetch_related("telefone_set", "email_set")
        .order_by("id_pessoa_interna")
    )
    serializer_class = PessoaSerializer
    http_method_names = ["get", "post", "patch"]
    filter_backends = (DjangoFilterBackend,)
    filterset_class = PessoaFilterSet

    def partial_update(self, request, *args, **kwargs):
        pessoa = self.get_object()
        if pessoa.pessoa_sie is not None:
            raise MethodNotAllowed(detail=detailNotAllowed, method="PATCH")

        serializer = PessoaSerializer(instance=pessoa, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()

        return Response(serializer.data)


class DiscenteViewSet(viewsets.ModelViewSet):
    queryset = (
        Discente.objects.all()
        .select_related("pessoa", "pessoa__pessoa_sie", "curso")
        .order_by("pessoa__id_pessoa_interna")
    )
    serializer_class = DiscenteSerializer
    http_method_names = ["get"]
    search_fields = ["matricula"]
    filter_backends = (SearchFilter,)


class ServidorViewSet(viewsets.ModelViewSet):
    queryset = (
        Servidor.objects.all()
        .select_related("pessoa", "cargo")
        .prefetch_related("pessoa__telefone_set", "pessoa__email_set")
        .order_by("pessoa__id_pessoa_interna")
    )
    serializer_class = ServidorSerializer
    http_method_names = ["get"]
    filter_backends = (DjangoFilterBackend,)
    filterset_class = ServidorFilterSet

    def filter_queryset(self, queryset):
        if "cpf" in self.request.query_params and not self.request.user.is_superuser:
            raise PermissionDenied(
                "Apenas administradores podem buscar servidores por CPF."
            )
        return super().filter_queryset(queryset)


class TelefoneViewSet(viewsets.ModelViewSet):
    queryset = Telefone.objects.all().order_by("id_telefone")
    serializer_class = TelefoneSerializer
    http_method_names = ["get", "post", "patch", "delete"]


class EmailViewSet(viewsets.ModelViewSet):
    queryset = Email.objects.all().order_by("id_email")
    serializer_class = EmailSerializer
    http_method_names = ["get", "post", "patch", "delete"]
