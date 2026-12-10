from decimal import Decimal

from despesas.filters import TransacaoFilterSet
from despesas.models import Lancamento, TipoMovimento, Transacao
from despesas.serializers import (
    OperationTransacaoDataSerializer,
    TipoMovimentoSerializer,
    TransacaoCorrecaoSerializer,
    TransacaoOperationSerializer,
    TransacaoReadSerializer,
)
from django.db.models import DecimalField, OuterRef, Prefetch, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.filters import OrderingFilter
from rest_framework.response import Response
from rest_framework.views import APIView

decimal_field = DecimalField(max_digits=15, decimal_places=2)
montantes_por_transacao = (
    Lancamento.objects.filter(transacao_id=OuterRef("pk"))
    .order_by()
    .values("transacao_id")
    .annotate(total=Sum("montante"))
    .values("total")
)


class TransacoesViewSet(viewsets.ModelViewSet):
    queryset = (
        Transacao.objects.select_related("usuario", "beneficiario", "corrige")
        .prefetch_related(
            Prefetch(
                "lancamentos",
                queryset=Lancamento.objects.select_related("tipo_movimento"),
            ),
            "documentos",
        )
        .annotate(
            montante=Coalesce(
                Subquery(montantes_por_transacao, output_field=decimal_field),
                Value(Decimal("0.00"), output_field=decimal_field),
                output_field=decimal_field,
            )
        )
    )
    serializer_class = TransacaoReadSerializer
    http_method_names = ["get", "post"]
    filter_backends = (DjangoFilterBackend, OrderingFilter)
    filterset_class = TransacaoFilterSet
    ordering_fields = ["id_transacao", "data", "criada_em"]
    ordering = ["-data", "-id_transacao"]

    def create(self, request, *args, **kwargs):
        operation = TransacaoOperationSerializer(
            data=request.data, context=self.get_serializer_context()
        )
        operation.is_valid(raise_exception=True)
        transacao = operation.save()
        result = self.get_serializer(transacao)
        return Response(
            result.data,
            status=status.HTTP_201_CREATED,
            headers=self.get_success_headers(result.data),
        )

    @action(detail=True, methods=["post"], url_path="corrigir")
    def corrigir(self, request, pk=None):
        transacao = self.get_object()
        correction = TransacaoCorrecaoSerializer(data=request.data)
        correction.is_valid(raise_exception=True)
        nova_transacao = correction.save(transacao=transacao, usuario=request.user)
        return Response(
            self.get_serializer(nova_transacao).data,
            status=status.HTTP_201_CREATED,
        )


class TipoMovimentoViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = TipoMovimento.objects.all().order_by("id_tipo_movimento")
    serializer_class = TipoMovimentoSerializer


class TransacaoOperationViewSet(APIView):
    serializer_class = OperationTransacaoDataSerializer

    def get(self, request):
        serializer = OperationTransacaoDataSerializer(data={})
        serializer.is_valid(raise_exception=True)
        return Response(serializer.data)
