from despesas import services
from despesas.filters import EmpenhoFilterSet
from despesas.models import ZERO, Empenho, Lancamento, ParcelaBolsa
from despesas.serializers import EmpenhoFicticioSerializer, EmpenhoSerializer
from despesas.views.ativoUtil import AtivoListDefaultMixin
from django.db.models import DecimalField, OuterRef, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.utils import extend_schema
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.filters import OrderingFilter
from rest_framework.response import Response


class EmpenhoViewSet(AtivoListDefaultMixin, viewsets.ModelViewSet):
    queryset = Empenho.objects.select_related(
        "centro", "natureza", "finalidade", "empenho_origem"
    )
    serializer_class = EmpenhoSerializer
    filter_backends = (DjangoFilterBackend, OrderingFilter)
    filterset_class = EmpenhoFilterSet
    ordering_fields = [
        "id_empenho",
        "numero_empenho_sie",
        "numero_empenho_siafi",
        "ano_fiscal",
    ]
    ordering = ["-ano_fiscal", "numero_empenho_sie"]
    http_method_names = ["get", "post", "patch", "delete"]

    @extend_schema(
        request=EmpenhoFicticioSerializer,
        responses={200: EmpenhoSerializer, 201: EmpenhoSerializer},
    )
    @action(detail=False, methods=["post"], url_path="ficticio")
    def ficticio(self, request):
        serializer = EmpenhoFicticioSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        empenho, criado = services.obter_ou_criar_empenho_ficticio(
            data["centro"], data["finalidade"], data["ano_fiscal"]
        )
        empenho = self.get_queryset().get(pk=empenho.pk)
        return Response(
            self.get_serializer(empenho).data,
            status=status.HTTP_201_CREATED if criado else status.HTTP_200_OK,
        )

    def get_queryset(self):
        decimal_field = DecimalField(max_digits=15, decimal_places=2)
        lancamentos = Lancamento.objects.filter(empenho_id=OuterRef("pk")).order_by()
        saldo = (
            lancamentos.values("empenho_id")
            .annotate(total=Sum("montante"))
            .values("total")[:1]
        )
        gasto = (
            lancamentos.filter(tipo_movimento__conta_como_gasto=True)
            .values("empenho_id")
            .annotate(total=Sum("montante"))
            .values("total")[:1]
        )
        previsto = (
            ParcelaBolsa.objects.filter(
                empenho_previsto_id=OuterRef("pk"),
                status=ParcelaBolsa.Status.ALOCADA,
            )
            .order_by()
            .values("empenho_previsto_id")
            .annotate(total=Sum("valor"))
            .values("total")[:1]
        )

        return (
            super()
            .get_queryset()
            .annotate(
                saldo_agregado=Coalesce(
                    Subquery(saldo, output_field=decimal_field),
                    Value(ZERO, output_field=decimal_field),
                    output_field=decimal_field,
                ),
                gasto_agregado=Coalesce(
                    Subquery(gasto, output_field=decimal_field),
                    Value(ZERO, output_field=decimal_field),
                    output_field=decimal_field,
                ),
                previsto_agregado=Coalesce(
                    Subquery(previsto, output_field=decimal_field),
                    Value(ZERO, output_field=decimal_field),
                    output_field=decimal_field,
                ),
            )
        )
