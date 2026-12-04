from collections import defaultdict
from datetime import date
from decimal import Decimal

from despesas.models import (
    Lancamento,
    ParcelaBolsa,
    TipoMovimento,
    Transacao,
    VinculoBolsa,
)
from despesas.serializers_beneficiarios import (
    BeneficiarioListaQuerySerializer,
    BeneficiarioResumoSerializer,
    BeneficiarioTimelineQuerySerializer,
    BeneficiarioTimelineSerializer,
)
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiExample, extend_schema
from entidades.models import Pessoa
from rest_framework import viewsets
from rest_framework.decorators import action
from utils.pagination import PaginationWithSize

ZERO = Decimal("0.00")
_OPERACOES_DESPESA = [Transacao.Operacao.DESPESA, Transacao.Operacao.CORRECAO]


def _event_base(
    *,
    event_id,
    source,
    benefit_type,
    status_value,
    event_date,
    year,
    value,
    beneficiary,
    center,
    unit=None,
    nature=None,
    purpose=None,
):
    return {
        "id_evento": event_id,
        "fonte": source,
        "tipo_beneficio": benefit_type,
        "status": status_value,
        "data": event_date,
        "competencia": None,
        "periodo_fim": None,
        "ano_fiscal": year,
        "valor": value,
        "id_beneficiario": beneficiary.pk,
        "beneficiario": beneficiary.nome_pessoa,
        "id_centro": center.pk,
        "centro": str(center),
        "id_unidade": unit.pk if unit else None,
        "unidade": str(unit) if unit else None,
        "id_natureza": nature.pk if nature else None,
        "natureza": str(nature) if nature else None,
        "id_finalidade": purpose.pk if purpose else None,
        "finalidade": str(purpose) if purpose else None,
        "id_vinculo_bolsa": None,
        "id_parcela_bolsa": None,
        "id_lista_siafi": None,
        "numero_siafi": None,
        "id_transacao": None,
        "id_transacao_origem": None,
        "estimada": None,
    }


def _bolsa_events(ano_fiscal, centro_id=None, beneficiario_id=None):
    inicio_ano = date(ano_fiscal, 1, 1)
    fim_ano = date(ano_fiscal, 12, 31)
    vinculos = VinculoBolsa.objects.filter(
        inicio__lte=fim_ano, fim__gte=inicio_ano
    ).select_related(
        "bolsista",
        "unidade__centro",
        "finalidade__natureza",
    )
    if centro_id is not None:
        vinculos = vinculos.filter(unidade__centro_id=centro_id)
    if beneficiario_id is not None:
        vinculos = vinculos.filter(bolsista_id=beneficiario_id)

    events = []
    vinculo_ids = []
    for vinculo in vinculos:
        vinculo_ids.append(vinculo.pk)
        event = _event_base(
            event_id=f"vinculo-bolsa:{vinculo.pk}",
            source="vinculo_bolsa",
            benefit_type="bolsa",
            status_value="periodo_compromisso",
            event_date=vinculo.inicio,
            year=ano_fiscal,
            value=vinculo.valor_mensal,
            beneficiary=vinculo.bolsista,
            center=vinculo.unidade.centro,
            unit=vinculo.unidade,
            nature=vinculo.finalidade.natureza,
            purpose=vinculo.finalidade,
        )
        event["periodo_fim"] = vinculo.fim
        event["id_vinculo_bolsa"] = vinculo.pk
        events.append(event)

    if not vinculo_ids:
        return events

    parcelas = (
        ParcelaBolsa.objects.filter(
            vinculo_id__in=vinculo_ids,
            ano_fiscal=ano_fiscal,
        )
        .select_related(
            "vinculo__bolsista",
            "vinculo__unidade__centro",
            "vinculo__finalidade__natureza",
            "lista",
        )
        .order_by("competencia", "id_parcela_bolsa")
    )
    for parcela in parcelas:
        vinculo = parcela.vinculo
        event = _event_base(
            event_id=f"parcela-bolsa:{parcela.pk}",
            source="parcela_bolsa",
            benefit_type="bolsa",
            status_value=parcela.status,
            event_date=parcela.competencia,
            year=parcela.ano_fiscal,
            value=parcela.valor,
            beneficiary=vinculo.bolsista,
            center=vinculo.unidade.centro,
            unit=vinculo.unidade,
            nature=vinculo.finalidade.natureza,
            purpose=vinculo.finalidade,
        )
        event["competencia"] = parcela.competencia
        event["id_vinculo_bolsa"] = vinculo.pk
        event["id_parcela_bolsa"] = parcela.pk
        if parcela.lista_id is not None:
            event["id_lista_siafi"] = parcela.lista_id
            event["numero_siafi"] = parcela.lista.numero_siafi
            event["id_transacao"] = parcela.lista.transacao_id
        events.append(event)
    return events


def _transaction_roots(candidate_ids):
    """Resolve candidate transactions to original DESPESA rows through corrections."""
    cache = {}
    pending = set(candidate_ids)
    while pending:
        batch = list(
            Transacao.objects.filter(pk__in=pending).values(
                "id_transacao", "corrige_id", "operacao"
            )
        )
        pending = set()
        for item in batch:
            transaction_id = item["id_transacao"]
            cache[transaction_id] = item
            if item["corrige_id"] is not None and item["corrige_id"] not in cache:
                pending.add(item["corrige_id"])
    return {
        item["id_transacao"]
        for item in cache.values()
        if item["operacao"] == Transacao.Operacao.DESPESA and item["corrige_id"] is None
    }


def _latest_transactions(root_ids):
    """Follow correction chains; a corrected expense remains one stable benefit."""
    children = defaultdict(list)
    frontier = set(root_ids)
    while frontier:
        rows = list(
            Transacao.objects.filter(corrige_id__in=frontier).values(
                "id_transacao", "corrige_id", "operacao"
            )
        )
        frontier = set()
        for row in rows:
            if row["operacao"] == Transacao.Operacao.CORRECAO:
                children[row["corrige_id"]].append(row["id_transacao"])
                frontier.add(row["id_transacao"])

    return dict(_latest_by_root(root_ids, children))


def _latest_by_root(root_ids, children):
    for root_id in root_ids:
        current_id = root_id
        while children.get(current_id):
            current_id = max(children[current_id])
        yield root_id, current_id


def _expense_events(ano_fiscal, centro_id=None, beneficiario_id=None):
    source_lines = Lancamento.objects.filter(
        ano_fiscal=ano_fiscal,
        tipo_movimento__codigo=TipoMovimento.Codigo.PAGAMENTO,
        transacao__operacao__in=_OPERACOES_DESPESA,
    )
    if centro_id is not None:
        source_lines = source_lines.filter(centro_id=centro_id)
    candidate_ids = list(source_lines.values_list("transacao_id", flat=True).distinct())
    roots = _transaction_roots(candidate_ids)
    if not roots:
        return []

    latest_by_root = _latest_transactions(roots)
    latest_ids = set(latest_by_root.values())
    transactions = {
        item.pk: item
        for item in Transacao.objects.filter(pk__in=latest_ids).select_related(
            "beneficiario"
        )
    }
    current_lines = Lancamento.objects.filter(
        transacao_id__in=latest_ids,
        ano_fiscal=ano_fiscal,
        tipo_movimento__codigo=TipoMovimento.Codigo.PAGAMENTO,
        estorna__isnull=True,
    ).select_related("centro", "unidade", "natureza", "finalidade")
    if centro_id is not None:
        current_lines = current_lines.filter(centro_id=centro_id)
    lines_by_transaction = defaultdict(list)
    for line in current_lines:
        lines_by_transaction[line.transacao_id].append(line)

    events = []
    for root_id, transaction_id in latest_by_root.items():
        transacao = transactions.get(transaction_id)
        lines = lines_by_transaction.get(transaction_id, [])
        if transacao is None or transacao.beneficiario_id is None or not lines:
            continue
        value = sum((-line.montante for line in lines if line.montante < ZERO), ZERO)
        if value <= ZERO:
            continue
        line = lines[0]
        event = _event_base(
            event_id=f"despesa:{root_id}",
            source="despesa",
            benefit_type="despesa",
            status_value="estimada" if transacao.estimada else "paga",
            event_date=transacao.data,
            year=ano_fiscal,
            value=value,
            beneficiary=transacao.beneficiario,
            center=line.centro,
            unit=line.unidade,
            nature=line.natureza,
            purpose=line.finalidade,
        )
        event["id_transacao"] = transacao.pk
        event["id_transacao_origem"] = root_id
        event["estimada"] = transacao.estimada
        events.append(event)
    return events


def _benefit_events(ano_fiscal, centro_id=None, beneficiario_id=None):
    return _bolsa_events(ano_fiscal, centro_id, beneficiario_id) + _expense_events(
        ano_fiscal, centro_id, beneficiario_id
    )


def _summary_rows(events):
    rows = {}
    purposes = defaultdict(dict)
    centers = defaultdict(dict)
    types = defaultdict(set)
    for event in events:
        beneficiary_id = event["id_beneficiario"]
        row = rows.setdefault(
            beneficiary_id,
            {
                "id_beneficiario": beneficiary_id,
                "ano_fiscal": event["ano_fiscal"],
                "beneficiario": event["beneficiario"],
                "reservado": ZERO,
                "pago": ZERO,
            },
        )
        types[beneficiary_id].add(event["tipo_beneficio"])
        purposes[beneficiary_id][(event["id_finalidade"], event["finalidade"])] = {
            "id_finalidade": event["id_finalidade"],
            "finalidade": event["finalidade"],
        }
        centers[beneficiary_id][(event["id_centro"], event["centro"])] = {
            "id_centro": event["id_centro"],
            "centro": event["centro"],
        }
        if event["fonte"] == "parcela_bolsa":
            if event["status"] == ParcelaBolsa.Status.ALOCADA:
                row["reservado"] += event["valor"]
            elif event["status"] == ParcelaBolsa.Status.PAGA:
                row["pago"] += event["valor"]
        elif event["fonte"] == "despesa" and event["status"] == "paga":
            row["pago"] += event["valor"]

    for beneficiary_id, row in rows.items():
        row["tipos_beneficio"] = sorted(types[beneficiary_id])
        row["finalidades"] = sorted(
            purposes[beneficiary_id].values(),
            key=lambda purpose: (purpose["finalidade"] or "").casefold(),
        )
        row["centros"] = sorted(
            centers[beneficiary_id].values(),
            key=lambda center: center["centro"].casefold(),
        )
    return list(rows.values())


def _matches_search(value, search, fields):
    if not search:
        return True
    term = search.casefold()
    return any(term in str(value[field]).casefold() for field in fields)


class BeneficiarioViewSet(viewsets.GenericViewSet):
    queryset = Pessoa.objects.all().order_by("id_pessoa_interna")
    serializer_class = BeneficiarioResumoSerializer
    pagination_class = PaginationWithSize
    http_method_names = ["get"]

    @extend_schema(
        parameters=[BeneficiarioListaQuerySerializer],
        responses={
            200: BeneficiarioResumoSerializer(many=True),
            400: OpenApiTypes.OBJECT,
        },
        summary="Listar beneficiários e valores agregados",
        description=(
            "Retorna uma linha por beneficiário no ano fiscal consultado, combinando "
            "parcelas de bolsa e despesas lançadas para beneficiários. As finalidades "
            "e centros distintos permanecem enumerados na resposta. "
            "`reservado` soma somente parcelas de bolsa alocadas; `pago` soma "
            "parcelas pagas por Lista SIAFI e despesas não estimadas. O empenho "
            "previsto de uma parcela não é tratado como reserva nem como empenho "
            "efetivo. `ano_fiscal` é obrigatório; `centro` é opcional."
        ),
        examples=[
            OpenApiExample(
                "Beneficiária com reserva e pagamento",
                value={
                    "count": 1,
                    "prev": None,
                    "next": None,
                    "data": [
                        {
                            "id_beneficiario": 12,
                            "ano_fiscal": 2026,
                            "beneficiario": "Ana Exemplo",
                            "reservado": "700.00",
                            "pago": "350.00",
                            "tipos_beneficio": ["bolsa"],
                            "finalidades": [
                                {"id_finalidade": 2, "finalidade": "Bolsa 2A"}
                            ],
                            "centros": [{"id_centro": 1, "centro": "CCSH"}],
                        }
                    ],
                },
                response_only=True,
                status_codes=["200"],
            ),
            OpenApiExample(
                "Ano fiscal obrigatório",
                value={"ano_fiscal": ["Este campo é obrigatório."]},
                response_only=True,
                status_codes=["400"],
            ),
        ],
    )
    def list(self, request, *args, **kwargs):
        query = BeneficiarioListaQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        params = query.validated_data
        center = params.get("centro")
        center_id = center.pk if center else None
        events = _benefit_events(params["ano_fiscal"], center_id)
        rows = _summary_rows(events)

        search = params.get("search")
        rows = [
            row
            for row in rows
            if _matches_search(
                row,
                search,
                ["beneficiario", "tipos_beneficio"],
            )
            or any(
                search.casefold() in purpose["finalidade"].casefold()
                for purpose in row["finalidades"]
                if purpose["finalidade"]
            )
        ]
        ordering = params["ordering"]
        reverse = ordering.startswith("-")
        field = ordering.lstrip("-")
        rows.sort(
            key=lambda row: (
                row["beneficiario"].casefold()
                if field == "beneficiario"
                else row[field]
            ),
            reverse=reverse,
        )
        page = self.paginate_queryset(rows)
        return self.get_paginated_response(
            BeneficiarioResumoSerializer(page, many=True).data
        )

    @extend_schema(
        parameters=[BeneficiarioTimelineQuerySerializer],
        responses={
            200: BeneficiarioTimelineSerializer(many=True),
            400: OpenApiTypes.OBJECT,
        },
        summary="Consultar a linha do tempo de um beneficiário",
        description=(
            "Retorna eventos identificados por fonte: período do vínculo de bolsa, "
            "parcela mensal, ou despesa com beneficiário. Eventos de despesa estimada "
            "são exibidos, mas não entram no total pago. Para parcelas pagas, "
            "`id_transacao` referencia os detalhes de pagamento SIAFI e seus "
            "lançamentos/empenhos. O vínculo não permite atribuir esses empenhos a "
            "uma parcela individual, então a resposta não infere essa divisão."
        ),
        examples=[
            OpenApiExample(
                "Parcela de bolsa reservada",
                value={
                    "count": 1,
                    "prev": None,
                    "next": None,
                    "data": [
                        {
                            "id_evento": "parcela-bolsa:55",
                            "fonte": "parcela_bolsa",
                            "tipo_beneficio": "bolsa",
                            "status": "alocada",
                            "data": "2026-09-01",
                            "competencia": "2026-09-01",
                            "periodo_fim": None,
                            "ano_fiscal": 2026,
                            "valor": "700.00",
                            "id_beneficiario": 12,
                            "beneficiario": "Ana Exemplo",
                            "id_centro": 1,
                            "centro": "CCSH",
                            "id_unidade": 4,
                            "unidade": "Departamento",
                            "id_natureza": 1,
                            "natureza": "Custeio",
                            "id_finalidade": 2,
                            "finalidade": "Bolsa 2A",
                            "id_vinculo_bolsa": 8,
                            "id_parcela_bolsa": 55,
                            "id_lista_siafi": None,
                            "numero_siafi": None,
                            "id_transacao": None,
                            "id_transacao_origem": None,
                            "estimada": None,
                        }
                    ],
                },
                response_only=True,
                status_codes=["200"],
            ),
            OpenApiExample(
                "Ano fiscal obrigatório",
                value={"ano_fiscal": ["Este campo é obrigatório."]},
                response_only=True,
                status_codes=["400"],
            ),
        ],
    )
    @action(detail=True, methods=["get"], url_path="timeline")
    def timeline(self, request, pk=None):
        beneficiary = self.get_object()
        query = BeneficiarioTimelineQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        params = query.validated_data
        center = params.get("centro")
        center_id = center.pk if center else None
        events = _benefit_events(
            params["ano_fiscal"],
            center_id,
            beneficiario_id=beneficiary.pk,
        )

        search = params.get("search")
        if search:
            term = search.casefold()
            events = [
                event
                for event in events
                if any(
                    term in str(event[field]).casefold()
                    for field in ("tipo_beneficio", "status", "finalidade", "centro")
                    if event[field] is not None
                )
            ]
        ordering = params["ordering"]
        reverse = ordering.startswith("-")
        field = ordering.lstrip("-")
        events.sort(
            key=lambda event: (
                event["data"].isoformat()
                if field == "data"
                else (
                    event["tipo_beneficio"]
                    if field == "tipo_beneficio"
                    else event["valor"]
                )
            ),
            reverse=reverse,
        )
        page = self.paginate_queryset(events)
        return self.get_paginated_response(
            BeneficiarioTimelineSerializer(page, many=True).data
        )
