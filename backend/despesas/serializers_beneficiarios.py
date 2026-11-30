from entidades.models import Centro
from rest_framework import serializers


class BeneficiarioCentroSerializer(serializers.Serializer):
    id_centro = serializers.IntegerField()
    centro = serializers.CharField()


class BeneficiarioFinalidadeSerializer(serializers.Serializer):
    id_finalidade = serializers.IntegerField(allow_null=True)
    finalidade = serializers.CharField(allow_null=True)


class BeneficiarioResumoSerializer(serializers.Serializer):
    id_beneficiario = serializers.IntegerField()
    ano_fiscal = serializers.IntegerField()
    beneficiario = serializers.CharField()
    reservado = serializers.DecimalField(max_digits=15, decimal_places=2)
    pago = serializers.DecimalField(max_digits=15, decimal_places=2)
    tipos_beneficio = serializers.ListField(child=serializers.CharField())
    finalidades = BeneficiarioFinalidadeSerializer(many=True)
    centros = BeneficiarioCentroSerializer(many=True)


class BeneficiarioTimelineSerializer(serializers.Serializer):
    id_evento = serializers.CharField()
    fonte = serializers.ChoiceField(
        choices=["vinculo_bolsa", "parcela_bolsa", "despesa"]
    )
    tipo_beneficio = serializers.ChoiceField(choices=["bolsa", "despesa"])
    status = serializers.CharField()
    data = serializers.DateField()
    competencia = serializers.DateField(allow_null=True)
    periodo_fim = serializers.DateField(allow_null=True)
    ano_fiscal = serializers.IntegerField()
    valor = serializers.DecimalField(max_digits=15, decimal_places=2)
    id_beneficiario = serializers.IntegerField()
    beneficiario = serializers.CharField()
    id_centro = serializers.IntegerField()
    centro = serializers.CharField()
    id_unidade = serializers.IntegerField(allow_null=True)
    unidade = serializers.CharField(allow_null=True)
    id_natureza = serializers.IntegerField(allow_null=True)
    natureza = serializers.CharField(allow_null=True)
    id_finalidade = serializers.IntegerField(allow_null=True)
    finalidade = serializers.CharField(allow_null=True)
    id_vinculo_bolsa = serializers.IntegerField(allow_null=True)
    id_parcela_bolsa = serializers.IntegerField(allow_null=True)
    id_lista_siafi = serializers.IntegerField(allow_null=True)
    numero_siafi = serializers.CharField(allow_null=True)
    id_transacao = serializers.IntegerField(allow_null=True)
    id_transacao_origem = serializers.IntegerField(allow_null=True)
    estimada = serializers.BooleanField(allow_null=True)


class BeneficiarioListaQuerySerializer(serializers.Serializer):
    ano_fiscal = serializers.IntegerField(min_value=1, max_value=32767)
    centro = serializers.PrimaryKeyRelatedField(
        queryset=Centro.objects.all(), required=False
    )
    search = serializers.CharField(required=False, allow_blank=False)
    ordering = serializers.ChoiceField(
        choices=[
            "beneficiario",
            "-beneficiario",
            "reservado",
            "-reservado",
            "pago",
            "-pago",
        ],
        required=False,
        default="beneficiario",
    )


class BeneficiarioTimelineQuerySerializer(serializers.Serializer):
    ano_fiscal = serializers.IntegerField(min_value=1, max_value=32767)
    centro = serializers.PrimaryKeyRelatedField(
        queryset=Centro.objects.all(), required=False
    )
    search = serializers.CharField(required=False, allow_blank=False)
    ordering = serializers.ChoiceField(
        choices=["data", "-data", "valor", "-valor", "tipo_beneficio"],
        required=False,
        default="-data",
    )
