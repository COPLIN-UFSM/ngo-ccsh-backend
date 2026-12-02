from despesas import saldos
from despesas.serializers import ConversaoUnidadeSerializer, TransacaoReadSerializer
from despesas.serializers_saldos import UnidadeComSaldoSerializer
from despesas.views.centros import _SaldoViewSetMixin
from drf_spectacular.utils import extend_schema
from entidades.models import Unidade
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response


class UnidadeSaldoViewSet(_SaldoViewSetMixin, viewsets.ReadOnlyModelViewSet):
    queryset = (
        Unidade.objects.all()
        .select_related("centro", "tipo_unidade", "situacao_unidade", "unidade_pai")
        .order_by("id_unidade_interna")
    )
    serializer_class = UnidadeComSaldoSerializer
    filterset_fields = ["centro", "id_unidade_interna"]

    @extend_schema(
        request=ConversaoUnidadeSerializer, responses={201: TransacaoReadSerializer}
    )
    @action(detail=False, methods=["post"])
    def converter(self, request):
        serializer = ConversaoUnidadeSerializer(
            data=request.data, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)
        return Response(
            TransacaoReadSerializer(serializer.save()).data,
            status=status.HTTP_201_CREATED,
        )

    def _filtrar_por_saldo_minimo(self, queryset, ano_fiscal, saldo_minimo):
        return saldos.filtrar_unidades_por_saldo_minimo(
            queryset, ano_fiscal, saldo_minimo
        )
