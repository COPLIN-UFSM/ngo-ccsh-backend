from django.db.models import Q
from django_filters import (
    BaseInFilter,
    BooleanFilter,
    CharFilter,
    FilterSet,
    NumberFilter,
)

from entidades.managers import import_sie_contacts
from entidades.models import Centro, Pessoa, Servidor, Unidade


class CentroSaldoFilterSet(FilterSet):
    id_centro_interno = NumberFilter(field_name="id_centro_interno")
    nome_centro = CharFilter(method="filter_categories")
    sigla_centro = CharFilter(method="filter_categories")
    cod_estruturado = CharFilter(method="filter_categories")

    def filter_categories(self, queryset, name, value):
        categories = [
            category.strip() for category in value.split(",") if category.strip()
        ]
        if not categories:
            return queryset

        condition = Q()
        for category in categories:
            condition |= Q(**{f"{name}__iexact": category})
        return queryset.filter(condition)

    class Meta:
        model = Centro
        fields = []


class NumberInFilter(BaseInFilter, NumberFilter):
    pass


class UnidadeFilterSet(FilterSet):
    nome_unidade = CharFilter(field_name="nome_unidade", method="filter_categories")
    cod_estruturado = CharFilter(
        field_name="cod_estruturado", method="filter_categories"
    )
    tipo_unidade = CharFilter(
        field_name="tipo_unidade__tipo_unidade", method="filter_categories"
    )
    centro = CharFilter(field_name="centro__nome_centro", method="filter_categories")

    situacao_unidade = CharFilter(
        field_name="situacao_unidade__situacao_unidade",
        method="filter_categories",
    )

    id_unidade_interna = NumberInFilter(
        field_name="id_unidade_interna", lookup_expr="in"
    )
    id_unidade_pai = NumberFilter(field_name="unidade_pai_id")
    id_centro = NumberFilter(field_name="centro_id")
    id_tipo_unidade = NumberFilter(field_name="tipo_unidade_id")
    id_situacao_unidade = NumberFilter(field_name="situacao_unidade_id")

    def filter_categories(self, queryset, name, value):
        categories = [
            category.strip() for category in value.split(",") if category.strip()
        ]
        if not categories:
            return queryset

        condition = Q()
        for category in categories:
            condition |= Q(**{f"{name}__iexact": category})
        return queryset.filter(condition)

    class Meta:
        model = Unidade
        fields = []


class ServidorFilterSet(FilterSet):
    cpf = CharFilter(method="filter_cpf")
    ativo = BooleanFilter(field_name="ativo")

    def filter_cpf(self, queryset, name, value):
        pessoa = Pessoa._base_manager.filter(cpf=value).first()
        if pessoa is None:
            pessoa = Pessoa.objects.filter(cpf=value).first()
        elif pessoa.pessoa_sie_id is not None:
            import_sie_contacts(pessoa, pessoa.pessoa_sie)
        if pessoa is None:
            return queryset.none()
        return queryset.filter(pessoa=pessoa)

    class Meta:
        model = Servidor
        fields = []


class PessoaFilterSet(FilterSet):
    cpf = CharFilter(field_name="cpf", lookup_expr="exact")

    class Meta:
        model = Pessoa
        fields = []
