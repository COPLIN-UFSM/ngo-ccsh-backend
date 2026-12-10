"""
Operações que escrevem no razão (e nas bolsas).

Regras gerais
-------------
* Toda operação roda dentro de ``transaction.atomic()`` e trava a linha do ``Centro``
  (``select_for_update``) para que duas pessoas não debitem o mesmo saldo ao mesmo
  tempo. Falhou uma invariante -> nada é gravado.
* Erros de regra de negócio levantam ``RegraDeNegocio`` (e subclasses); dados mal
  formados levantam ``django.core.exceptions.ValidationError``.
* O razão nunca é editado: corrigir é estornar e relançar (``corrigir_transacao``).
* Um exercício (centro + ano fiscal) fechado não aceita nenhum lançamento.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_UP, Decimal
from typing import Iterable, Sequence

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from entidades.models import Centro, Pessoa, Unidade

from . import saldos
from .models import (
    ZERO,
    Empenho,
    ExercicioCentro,
    Finalidade,
    Lancamento,
    ListaSIAFI,
    Natureza,
    ParcelaBolsa,
    TipoDocumento,
    TipoMovimento,
    Transacao,
    ValorDocumento,
    VinculoBolsa,
)

Codigo = TipoMovimento.Codigo
Operacao = Transacao.Operacao

TRANSPORTAR = "transportar"
DEVOLVER = "devolver"

_MANTER = object()  # "não mexa" em parâmetros que também aceitam None


# ---------------------------------------------------------------------------
# Erros
# ---------------------------------------------------------------------------


class RegraDeNegocio(Exception):
    """Violação de uma regra de negócio."""


class ExercicioFechado(RegraDeNegocio):
    """O ano fiscal do centro está fechado."""


class SaldoInsuficiente(RegraDeNegocio):
    """A operação deixaria algum saldo negativo."""


class ErroValidacaoDocumentos(ValidationError):
    """Erros de documentos que precisam manter a identificação de cada campo."""

    def __init__(self, erros):
        super().__init__({"documentos": [str(e) for e in erros]})
        self.detalhe = {"documentos": erros}


def detalhe_validacao(exc: ValidationError) -> dict | list:
    """Converte um ValidationError sem perder a estrutura dos erros de documentos."""
    if isinstance(exc, ErroValidacaoDocumentos):
        return exc.detalhe
    if hasattr(exc, "error_dict"):
        return {
            campo: [mensagem.message for mensagem in mensagens]
            for campo, mensagens in exc.error_dict.items()
        }
    return exc.messages


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------


def _dinheiro(valor) -> Decimal:
    return Decimal(str(valor)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _positivo(valor, nome="montante") -> Decimal:
    valor = _dinheiro(valor)
    if valor <= 0:
        raise ValidationError(f"O {nome} precisa ser maior que zero.")
    return valor


def _travar_centros(ids: Iterable[int]) -> None:
    """Serializa as operações por centro (ordem fixa para evitar deadlock)."""
    ids = sorted(set(ids))
    if ids:
        list(Centro._base_manager.select_for_update().filter(pk__in=ids).order_by("pk"))


def _exigir_exercicio_aberto(centro_id: int, ano_fiscal: int) -> None:
    exercicio, _ = ExercicioCentro.objects.get_or_create(
        centro_id=centro_id, ano_fiscal=ano_fiscal
    )
    if exercicio.status == ExercicioCentro.Status.FECHADO:
        raise ExercicioFechado(
            f"O ano fiscal {ano_fiscal} está fechado para este centro. Para corrigir, "
            "um administrador precisa reabrir o exercício."
        )


@dataclass(frozen=True)
class LinhaSpec:
    """Descrição de uma linha do razão a ser criada."""

    tipo: str
    centro: Centro
    ano_fiscal: int
    natureza: Natureza
    montante: Decimal
    empenho: Empenho | None = None
    unidade: Unidade | None = None
    finalidade: Finalidade | None = None

    def com(self, **mudancas) -> "LinhaSpec":
        """Cópia com campos alterados (ex.: ``spec.com(montante=Decimal('-150'))``)."""
        return replace(self, **mudancas)

    @classmethod
    def de_lancamento(cls, lancamento: Lancamento, **mudancas) -> "LinhaSpec":
        return cls(
            tipo=lancamento.tipo_movimento.codigo,
            centro=lancamento.centro,
            ano_fiscal=lancamento.ano_fiscal,
            natureza=lancamento.natureza,
            montante=lancamento.montante,
            empenho=lancamento.empenho,
            unidade=lancamento.unidade,
            finalidade=lancamento.finalidade,
        ).com(**mudancas)


def linhas_vigentes(transacao: Transacao) -> list[LinhaSpec]:
    """As linhas que a transação 'afirma' (sem os estornos), como ``LinhaSpec``."""
    lancamentos = transacao.lancamentos_vigentes().select_related(
        "tipo_movimento", "centro", "natureza", "empenho", "unidade", "finalidade"
    )
    return [LinhaSpec.de_lancamento(item) for item in lancamentos.order_by("pk")]


def transacao_vigente(transacao: Transacao) -> Transacao:
    """Segue a cadeia de correções até a transação mais recente."""
    atual = transacao
    while True:
        seguinte = atual.correcoes.order_by("pk").first()
        if seguinte is None:
            return atual
        atual = seguinte


# ---------------------------------------------------------------------------
# Documentos (campos descritivos por finalidade)
# ---------------------------------------------------------------------------


def _validar_documentos(finalidade, documentos, exigir_obrigatorios):
    """
    Valida ``documentos`` (pares ``(TipoDocumento, valor)``) contra a finalidade e
    devolve ``[(tipo, valor_normalizado, ordem)]``.
    """
    documentos = list(documentos or [])
    if finalidade is None:
        if documentos:
            raise ValidationError(
                "Esta operação não tem finalidade, então não aceita documentos."
            )
        return []

    ligacoes = {
        item.tipo_documento_id: item
        for item in finalidade.tipodocumentoparafinalidade_set.filter(
            ativo=True, tipo_documento__ativo=True
        )
    }
    ordem = defaultdict(int)
    normalizados = []
    erros_validacao = []

    for tipo, valor in documentos:
        if tipo.pk not in ligacoes:
            erros_validacao.append(
                {
                    "id_tipo_documento": f"O campo '{tipo.nome}({tipo.pk})' não é aceito na finalidade '{finalidade.nome}'."
                }
            )
        else:
            normalizados.append((tipo, tipo.validar_valor(valor), ordem[tipo.pk]))
            ordem[tipo.pk] += 1

    if exigir_obrigatorios:
        faltando = [
            {
                "id_tipo_documento": f"O campo "
                f"'{item.tipo_documento}({item.tipo_documento_id})' é obrigatório para finalidade '{finalidade.nome}'"
            }
            for index, item in ligacoes.items()
            if item.obrigatorio and item.tipo_documento_id not in ordem
        ]
        if faltando:
            erros_validacao += faltando
    if erros_validacao:
        raise ErroValidacaoDocumentos(erros_validacao)
    return normalizados


def _finalidade_unica(linhas: Sequence[LinhaSpec]):
    finalidades = {
        item.finalidade.pk: item.finalidade for item in linhas if item.finalidade
    }
    if len(finalidades) > 1:
        raise ValidationError(
            "Uma despesa comum só pode ter uma finalidade (para a Lista SIAFI, use "
            "pagar_lista)."
        )
    return next(iter(finalidades.values()), None)


# ---------------------------------------------------------------------------
# Núcleo: gravar uma transação com suas linhas
# ---------------------------------------------------------------------------


def _verificar_invariantes(lancamentos: Sequence[Lancamento]) -> None:
    """Confere os saldos tocados pelas linhas recém gravadas (dentro da transação)."""
    chaves = {
        (item.centro_id, item.ano_fiscal, item.natureza_id) for item in lancamentos
    }
    for centro_id, ano, natureza_id in chaves:
        total = saldos.total_centro(centro_id, ano, natureza_id)
        # contexto = f"(centro {centro_id}, ano {ano}, natureza {natureza_id})"
        if total < 0:
            raise SaldoInsuficiente("O centro ficaria com recurso negativo!")
        if saldos.empenhado_centro(centro_id, ano, natureza_id) > total:
            raise SaldoInsuficiente("Não há recurso livre suficiente para empenhar!")
        if saldos.distribuido_centro(centro_id, ano, natureza_id) > total:
            raise SaldoInsuficiente(
                "O centro não tem recurso suficiente para distribuir!"
            )

    for empenho in {item.empenho for item in lancamentos if item.empenho_id}:
        if saldos.saldo_empenho(empenho) < 0:
            raise SaldoInsuficiente(f"O empenho {empenho} ficaria com saldo negativo.")

    unidades = {
        (item.unidade, item.ano_fiscal, item.natureza)
        for item in lancamentos
        if item.unidade_id
    }
    for unidade, ano, natureza in unidades:
        if saldos.saldo_unidade(unidade, ano, natureza) < 0:
            raise SaldoInsuficiente(
                f"A unidade '{unidade}' ficaria com saldo negativo em {ano} "
                f"({natureza})."
            )
        if saldos.disponivel_unidade(unidade, ano, natureza) < 0:
            raise SaldoInsuficiente(
                f"A unidade '{unidade}' não tem saldo disponível em {ano} "
                f"({natureza}): o restante está alocado para bolsas."
            )


@transaction.atomic
def _gravar(
    *,
    operacao: str,
    usuario,
    linhas: Sequence[LinhaSpec],
    data: dt.date | None = None,
    justificativa: str = "",
    estimada: bool = False,
    beneficiario: Pessoa | None = None,
    corrige: Transacao | None = None,
    estornos: Sequence[Lancamento] = (),
    documentos: Sequence[tuple[TipoDocumento, str, int]] = (),
    ignorar_exercicio: frozenset = frozenset(),
) -> Transacao:
    centros = {item.centro.pk for item in linhas} | {e.centro_id for e in estornos}
    _travar_centros(centros)

    transacao = Transacao.objects.create(
        operacao=operacao,
        data=data or dt.date.today(),
        usuario=usuario,
        justificativa=justificativa,
        corrige=corrige,
        estimada=estimada,
        beneficiario=beneficiario,
    )

    novos: list[Lancamento] = []
    for original in estornos:
        novos.append(
            Lancamento(
                transacao=transacao,
                tipo_movimento_id=original.tipo_movimento_id,
                centro_id=original.centro_id,
                ano_fiscal=original.ano_fiscal,
                natureza_id=original.natureza_id,
                empenho_id=original.empenho_id,
                unidade_id=original.unidade_id,
                finalidade_id=original.finalidade_id,
                montante=-original.montante,
                estorna=original,
            )
        )
    for spec in linhas:
        novos.append(
            Lancamento(
                transacao=transacao,
                tipo_movimento=TipoMovimento.obter(spec.tipo),
                centro=spec.centro,
                ano_fiscal=spec.ano_fiscal,
                natureza=spec.natureza,
                empenho=spec.empenho,
                unidade=spec.unidade,
                finalidade=spec.finalidade,
                montante=_dinheiro(spec.montante),
            )
        )

    for chave in {(item.centro_id, item.ano_fiscal) for item in novos}:
        if chave not in ignorar_exercicio:
            _exigir_exercicio_aberto(*chave)

    for lancamento in novos:
        lancamento.save()
    _verificar_invariantes(novos)

    for tipo, valor, ordem in documentos:
        ValorDocumento.objects.create(
            transacao=transacao, tipo_documento=tipo, ordem=ordem, valor=valor
        )
    return transacao


def numero_empenho_ficticio(centro: Centro, finalidade: Finalidade, ano_fiscal: int):
    return f"FAKE_{finalidade.pk:02d}_{centro.pk:02d}_{ano_fiscal}"


def obter_ou_criar_empenho_ficticio(
    centro: Centro, finalidade: Finalidade, ano_fiscal: int
) -> tuple[Empenho, bool]:
    """
    Empenho que não existe no SIAFI (ex.: almoxarifado), usado só para amarrar
    despesas. É único por (centro, finalidade, ano fiscal): se já existe, é reaproveitado.
    """
    empenho, criado = Empenho.objects.get_or_create(
        ano_fiscal=ano_fiscal,
        numero_empenho_sie=numero_empenho_ficticio(centro, finalidade, ano_fiscal),
        defaults={
            "centro": centro,
            "natureza": finalidade.natureza,
            "finalidade": finalidade,
            "is_ficticio": True,
        },
    )
    return empenho, criado


# ---------------------------------------------------------------------------
# Créditos, empenhos e distribuição
# ---------------------------------------------------------------------------


def creditar(
    centro: Centro,
    ano_fiscal: int,
    natureza: Natureza,
    montante,
    usuario,
    *,
    extraordinario: bool = False,
    data=None,
    justificativa: str = "",
) -> Transacao:
    """Recurso recebido da PROPLAN (ordinário ou extraordinário)."""
    tipo = Codigo.CREDITO_EXTRAORDINARIO if extraordinario else Codigo.CREDITO_ORDINARIO
    linha = LinhaSpec(tipo, centro, ano_fiscal, natureza, _positivo(montante))
    return _gravar(
        operacao=Operacao.CREDITO,
        usuario=usuario,
        linhas=[linha],
        data=data,
        justificativa=justificativa,
    )


def reforcar_empenho(
    empenho: Empenho, montante, usuario, *, data=None, justificativa: str = ""
) -> Transacao:
    """
    Empenha (reserva) mais recurso livre do centro. Atenção: no SIAFI isso é um
    compromisso irreversível; aqui, para desfazer, só corrigindo a transação.
    """
    linha = LinhaSpec(
        Codigo.REFORCO_EMPENHO,
        empenho.centro,
        empenho.ano_fiscal,
        empenho.natureza,
        _positivo(montante),
        empenho=empenho,
    )
    return _gravar(
        operacao=Operacao.REFORCO,
        usuario=usuario,
        linhas=[linha],
        data=data,
        justificativa=justificativa,
    )


def anular_empenho(
    empenho: Empenho, montante, usuario, *, data=None, justificativa: str = ""
) -> Transacao:
    """Devolve ao centro parte do saldo disponível de um empenho."""
    linha = LinhaSpec(
        Codigo.ANULACAO,
        empenho.centro,
        empenho.ano_fiscal,
        empenho.natureza,
        -_positivo(montante),
        empenho=empenho,
    )
    return _gravar(
        operacao=Operacao.ANULACAO,
        usuario=usuario,
        linhas=[linha],
        data=data,
        justificativa=justificativa,
    )


def distribuir(
    centro: Centro,
    ano_fiscal: int,
    natureza: Natureza,
    unidade: Unidade,
    montante,
    usuario,
    *,
    data=None,
    justificativa: str = "",
) -> Transacao:
    """O centro entrega um 'cheque' à subunidade (sai do recurso não distribuído)."""
    linha = LinhaSpec(
        Codigo.DISTRIBUICAO,
        centro,
        ano_fiscal,
        natureza,
        _positivo(montante),
        unidade=unidade,
    )
    return _gravar(
        operacao=Operacao.DISTRIBUICAO,
        usuario=usuario,
        linhas=[linha],
        data=data,
        justificativa=justificativa,
    )


def recolher_de_unidade(
    centro: Centro,
    ano_fiscal: int,
    natureza: Natureza,
    unidade: Unidade,
    montante,
    usuario,
    *,
    data=None,
    justificativa: str = "",
) -> Transacao:
    """Devolve ao centro parte do 'cheque' de uma subunidade (só o que está disponível)."""
    linha = LinhaSpec(
        Codigo.DISTRIBUICAO,
        centro,
        ano_fiscal,
        natureza,
        -_positivo(montante),
        unidade=unidade,
    )
    return _gravar(
        operacao=Operacao.DISTRIBUICAO,
        usuario=usuario,
        linhas=[linha],
        data=data,
        justificativa=justificativa,
    )


def transferir_entre_unidades(
    centro: Centro,
    ano_fiscal: int,
    natureza: Natureza,
    origem: Unidade,
    destino: Unidade,
    montante,
    usuario,
    *,
    involuntaria: bool = False,
    data=None,
    justificativa: str = "",
) -> Transacao:
    valor = _positivo(montante)
    tipo = (
        Codigo.TRANSFERENCIA_INVOLUNTARIA
        if involuntaria
        else Codigo.TRANSFERENCIA_VOLUNTARIA
    )
    linhas = [
        LinhaSpec(tipo, centro, ano_fiscal, natureza, -valor, unidade=origem),
        LinhaSpec(tipo, centro, ano_fiscal, natureza, valor, unidade=destino),
    ]
    return _gravar(
        operacao=Operacao.TRANSFERENCIA,
        usuario=usuario,
        linhas=linhas,
        data=data,
        justificativa=justificativa,
    )


# ---------------------------------------------------------------------------
# Despesas
# ---------------------------------------------------------------------------


def registrar_despesa(
    empenho: Empenho,
    unidade: Unidade | None,
    finalidade: Finalidade,
    montante,
    usuario,
    *,
    beneficiario: Pessoa | None = None,
    documentos: Sequence[tuple[TipoDocumento, str]] = (),
    estimada: bool = False,
    data=None,
    justificativa: str = "",
) -> Transacao:
    """
    Registra uma despesa: debita o empenho e (se informada) a unidade, na mesma linha.
    ``unidade=None`` significa que o centro paga com recurso próprio (não distribuído).

    ``estimada=True`` registra já o compromisso mesmo sem todos os documentos
    obrigatórios (diárias antes das notas fiscais, por exemplo); a correção posterior
    troca o valor e marca como definitiva.
    """
    valor = _positivo(montante)
    linhas = []
    if empenho.is_ficticio:
        linhas.append(
            LinhaSpec(
                Codigo.REFORCO_EMPENHO,
                empenho.centro,
                empenho.ano_fiscal,
                empenho.natureza,
                valor,
                empenho=empenho,
            )
        )
    linhas.append(
        LinhaSpec(
            Codigo.PAGAMENTO,
            empenho.centro,
            empenho.ano_fiscal,
            empenho.natureza,
            -valor,
            empenho=empenho,
            unidade=unidade,
            finalidade=finalidade,
        )
    )
    docs = _validar_documentos(finalidade, documentos, exigir_obrigatorios=not estimada)
    return _gravar(
        operacao=Operacao.DESPESA,
        usuario=usuario,
        linhas=linhas,
        data=data,
        justificativa=justificativa,
        estimada=estimada,
        beneficiario=beneficiario,
        documentos=docs,
    )


@transaction.atomic
def registrar_despesa_com_empenho_ficticio(
    centro: Centro,
    ano_fiscal: int,
    finalidade: Finalidade,
    montante,
    usuario,
    *,
    unidade: Unidade | None = None,
    beneficiario: Pessoa | None = None,
    documentos: Sequence[tuple[TipoDocumento, str]] = (),
    estimada: bool = False,
    data=None,
    justificativa: str = "",
) -> Transacao:
    """Cria ou reutiliza o empenho fictício e registra sua despesa atomicamente."""
    _travar_centros((centro.pk,))
    empenho, _ = obter_ou_criar_empenho_ficticio(centro, finalidade, ano_fiscal)
    return registrar_despesa(
        empenho,
        unidade,
        finalidade,
        montante,
        usuario,
        beneficiario=beneficiario,
        documentos=documentos,
        estimada=estimada,
        data=data,
        justificativa=justificativa,
    )


def converter_natureza(
    centro: Centro,
    ano_fiscal: int,
    natureza_origem: Natureza,
    natureza_destino: Natureza,
    montante,
    usuario,
    *,
    unidade: Unidade | None = None,
    data=None,
    justificativa: str = "",
) -> Transacao:
    """
    Converte recurso não empenhado do centro ou de uma unidade entre naturezas.
    """
    if natureza_origem.pk == natureza_destino.pk:
        raise ValidationError("A conversão exige naturezas diferentes.")
    valor = _positivo(montante)
    linhas = [
        LinhaSpec(
            Codigo.CONVERSAO_NATUREZA,
            centro,
            ano_fiscal,
            natureza_origem,
            -valor,
            unidade=unidade,
        ),
        LinhaSpec(
            Codigo.CONVERSAO_NATUREZA,
            centro,
            ano_fiscal,
            natureza_destino,
            valor,
            unidade=unidade,
        ),
    ]
    return _gravar(
        operacao=Operacao.CONVERSAO,
        usuario=usuario,
        linhas=linhas,
        data=data,
        justificativa=justificativa,
    )


# ---------------------------------------------------------------------------
# Correções
# ---------------------------------------------------------------------------

_NAO_CORRIGIVEIS = {Operacao.FECHAMENTO, Operacao.REABERTURA, Operacao.LISTA_SIAFI}


def _validar_linhas_conversao(linhas: Sequence[LinhaSpec]) -> None:
    if not linhas:
        return
    if len(linhas) != 2:
        raise ValidationError("A conversão deve ter dois lançamentos.")
    saidas = [linha for linha in linhas if linha.montante < 0]
    entradas = [linha for linha in linhas if linha.montante > 0]
    if len(saidas) != 1 or len(entradas) != 1:
        raise ValidationError("A conversão exige uma saída e uma entrada.")
    saida, entrada = saidas[0], entradas[0]
    if (
        any(linha.tipo != Codigo.CONVERSAO_NATUREZA for linha in linhas)
        or any(
            linha.empenho is not None or linha.finalidade is not None
            for linha in linhas
        )
        or saida.centro.pk != entrada.centro.pk
        or saida.ano_fiscal != entrada.ano_fiscal
        or saida.natureza.pk == entrada.natureza.pk
        or (saida.unidade.pk if saida.unidade else None)
        != (entrada.unidade.pk if entrada.unidade else None)
        or saida.montante != -entrada.montante
    ):
        raise ValidationError("Os lançamentos da conversão são incompatíveis.")


@transaction.atomic
def corrigir_transacao(
    transacao: Transacao,
    usuario,
    *,
    justificativa: str = "",
    linhas: Sequence[LinhaSpec] | None = None,
    documentos: Sequence[tuple[TipoDocumento, str]] | None = None,
    estimada: bool | None = None,
    beneficiario=_MANTER,
    data: dt.date | None = None,
) -> Transacao:
    """
    "Edita" uma transação: estorna as linhas vigentes e grava as novas, tudo em uma
    nova ``Transacao`` ligada à original por ``corrige``.

    * ``linhas=None`` mantém as linhas como estão (útil para só trocar documentos,
      data ou o flag ``estimada``); para mudar valores, parta de
      ``linhas_vigentes(transacao)`` e use ``spec.com(montante=...)``.
    * ``documentos=None`` copia os documentos da transação original.
    * Corrigir uma transação definitiva exige ``justificativa``; corrigir uma
      estimada (o caso das diárias) não.
    * Exercício fechado bloqueia a correção (reabra o exercício antes).
    * Pagamentos de Lista SIAFI, fechamentos e reaberturas não são corrigidos por
      aqui.
    """
    if transacao.operacao in _NAO_CORRIGIVEIS:
        raise RegraDeNegocio(
            f"Transações do tipo '{transacao.get_operacao_display()}' não são "
            "corrigidas por esta operação."
        )
    transacao = Transacao.objects.select_for_update().get(pk=transacao.pk)
    if transacao.correcoes.exists():
        raise RegraDeNegocio(
            "Esta transação já foi corrigida; corrija a transação mais recente "
            "(veja transacao_vigente)."
        )
    if not transacao.estimada and not justificativa.strip():
        raise ValidationError("Corrigir uma transação definitiva exige justificativa.")

    vigentes = list(
        transacao.lancamentos_vigentes().select_related(
            "tipo_movimento", "centro", "natureza", "empenho", "unidade", "finalidade"
        )
    )
    novas = (
        list(linhas)
        if linhas is not None
        else [LinhaSpec.de_lancamento(item) for item in vigentes]
    )
    original = transacao
    while original.corrige_id:
        original = original.corrige
    if original.operacao == Operacao.CONVERSAO:
        _validar_linhas_conversao(novas)
    elif any(linha.tipo == Codigo.CONVERSAO_NATUREZA for linha in novas):
        raise ValidationError("A correção não pode criar uma conversão.")
    estimada_final = transacao.estimada if estimada is None else estimada
    beneficiario_final = (
        transacao.beneficiario if beneficiario is _MANTER else beneficiario
    )

    if documentos is None:
        documentos = [
            (v.tipo_documento, v.valor)
            for v in transacao.documentos.select_related("tipo_documento")
        ]
    docs = _validar_documentos(
        _finalidade_unica(novas), documentos, exigir_obrigatorios=not estimada_final
    )

    return _gravar(
        operacao=Operacao.CORRECAO,
        usuario=usuario,
        linhas=novas,
        data=data or transacao.data,
        justificativa=justificativa,
        estimada=estimada_final,
        beneficiario=beneficiario_final,
        corrige=transacao,
        estornos=vigentes,
        documentos=docs,
    )


# ---------------------------------------------------------------------------
# Fechamento e reabertura do exercício
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DestinoSaldo:
    """
    Destino de uma parte do saldo no fechamento.

    ``acao`` é ``TRANSPORTAR`` (vai para ``novo_empenho``, do ano seguinte) ou
    ``DEVOLVER`` (volta à PROPLAN, o que conta como gasto). Informe de qual
    ``unidade`` sai a parte (o debito do 'cheque'); ``unidade=None`` debita o recurso
    do centro que não foi distribuído. ``empenho=None`` trata recurso não empenhado
    (nesse caso informe a ``natureza``).
    """

    acao: str
    montante: Decimal
    empenho: Empenho | None = None
    unidade: Unidade | None = None
    novo_empenho: Empenho | None = None
    natureza: Natureza | None = None


@transaction.atomic
def fechar_exercicio(
    centro: Centro,
    ano_fiscal: int,
    usuario,
    destinos: Sequence[DestinoSaldo],
    *,
    data=None,
) -> Transacao:
    """
    Fecha o ano fiscal de um centro. Cada empenho com saldo precisa de um destino
    (transportar ou devolver), e cada unidade com saldo precisa ser debitada (quem
    decide de qual unidade sai cada parte é a pessoa do centro, via ``destinos``).
    No fim tudo precisa estar zerado, senão nada é gravado.
    """
    _travar_centros([centro.pk])
    exercicio, _ = ExercicioCentro.objects.get_or_create(
        centro=centro, ano_fiscal=ano_fiscal
    )
    if exercicio.status == ExercicioCentro.Status.FECHADO:
        raise ExercicioFechado(f"O ano fiscal {ano_fiscal} já está fechado.")

    alocadas = ParcelaBolsa.objects.filter(
        status=ParcelaBolsa.Status.ALOCADA,
        ano_fiscal=ano_fiscal,
        vinculo__unidade__centro=centro,
    ).count()
    if alocadas:
        raise RegraDeNegocio(
            f"Existem {alocadas} parcelas de bolsa alocadas e não pagas em {ano_fiscal}. "
            "Pague (Lista SIAFI) ou cancele antes de fechar."
        )

    linhas: list[LinhaSpec] = []
    entradas: dict[int, list] = {}
    for destino in destinos:
        valor = _positivo(destino.montante)
        natureza = destino.natureza or (
            destino.empenho.natureza if destino.empenho else None
        )
        if natureza is None:
            raise ValidationError("Informe a natureza quando não há empenho.")
        if destino.empenho and (
            destino.empenho.centro_id != centro.pk
            or destino.empenho.ano_fiscal != ano_fiscal
        ):
            raise ValidationError("O empenho não é deste centro/ano fiscal.")
        if destino.unidade and destino.unidade.centro_id != centro.pk:
            raise ValidationError("A unidade não é deste centro.")

        if destino.acao == DEVOLVER:
            linhas.append(
                LinhaSpec(
                    Codigo.DEVOLUCAO,
                    centro,
                    ano_fiscal,
                    natureza,
                    -valor,
                    empenho=destino.empenho,
                    unidade=destino.unidade,
                )
            )
        elif destino.acao == TRANSPORTAR:
            novo = destino.novo_empenho
            if destino.empenho is None or novo is None:
                raise ValidationError(
                    "Transportar exige o empenho de origem e o novo empenho."
                )
            if novo.empenho_origem_id != destino.empenho.pk:
                raise ValidationError(
                    f"O empenho {novo} não declara {destino.empenho} como origem."
                )
            if novo.ano_fiscal != ano_fiscal + 1:
                raise ValidationError("O novo empenho precisa ser do ano seguinte.")
            if not destino.empenho.finalidade.permite_transporte:
                raise RegraDeNegocio(
                    f"A finalidade '{destino.empenho.finalidade}' não permite "
                    "transportar saldo: o valor deve ser devolvido à PROPLAN."
                )
            linhas.append(
                LinhaSpec(
                    Codigo.TRANSPORTE_SAIDA,
                    centro,
                    ano_fiscal,
                    natureza,
                    -valor,
                    empenho=destino.empenho,
                    unidade=destino.unidade,
                )
            )
            acumulado = entradas.setdefault(novo.pk, [novo, ZERO])
            acumulado[1] += valor
        else:
            raise ValidationError(f"Ação desconhecida: {destino.acao!r}.")

    for novo, valor in entradas.values():
        linhas.append(
            LinhaSpec(
                Codigo.TRANSPORTE_ENTRADA,
                centro,
                ano_fiscal + 1,
                novo.natureza,
                valor,
                empenho=novo,
            )
        )

    transacao = _gravar(
        operacao=Operacao.FECHAMENTO,
        usuario=usuario,
        linhas=linhas,
        data=data,
        justificativa=f"Fechamento do exercício {ano_fiscal}",
    )

    pendencias = saldos.pendencias_fechamento(centro, ano_fiscal)
    if not pendencias["ok"]:
        raise RegraDeNegocio(
            "O fechamento deixaria saldos abertos: "
            f"{len(pendencias['empenhos'])} empenho(s), "
            f"{len(pendencias['unidades'])} saldo(s) de unidade, "
            f"total do centro {pendencias['totais']}. "
            "Use saldos.pendencias_fechamento para detalhar."
        )

    exercicio.status = ExercicioCentro.Status.FECHADO
    exercicio.transacao_fechamento = transacao
    exercicio.save()
    return transacao


@transaction.atomic
def reabrir_exercicio(
    centro: Centro, ano_fiscal: int, usuario, justificativa: str, *, data=None
) -> Transacao:
    """
    Reabre um exercício fechado, estornando as linhas do fechamento. Falha (sem
    gravar nada) se, por exemplo, o saldo transportado já tiver sido gasto no ano
    seguinte: nesse caso, resolva o ano seguinte primeiro.
    """
    if not justificativa.strip():
        raise ValidationError("Reabrir um exercício exige justificativa.")
    _travar_centros([centro.pk])
    exercicio = (
        ExercicioCentro.objects.select_for_update()
        .filter(centro=centro, ano_fiscal=ano_fiscal)
        .first()
    )
    if exercicio is None or exercicio.status != ExercicioCentro.Status.FECHADO:
        raise RegraDeNegocio("O exercício não está fechado.")

    fechamento = exercicio.transacao_fechamento
    estornos = list(fechamento.lancamentos_vigentes().select_related("tipo_movimento"))
    transacao = _gravar(
        operacao=Operacao.REABERTURA,
        usuario=usuario,
        linhas=[],
        data=data,
        justificativa=justificativa,
        estornos=estornos,
        ignorar_exercicio=frozenset({(centro.pk, ano_fiscal)}),
    )
    exercicio.status = ExercicioCentro.Status.ABERTO
    exercicio.transacao_fechamento = None
    exercicio.save()
    return transacao


# ---------------------------------------------------------------------------
# Bolsas: parcelas, alocação e Lista SIAFI
# ---------------------------------------------------------------------------


@transaction.atomic
def gerar_parcelas(vinculo: VinculoBolsa) -> list[ParcelaBolsa]:
    """
    Cria as parcelas mensais de um vínculo, do mês de início ao mês de fim, inclusive,
    proporcionalizando meses parciais. Meses que já têm parcela são ignorados. Tenta
    alocar as novas parcelas em ordem cronológica, sem ultrapassar o saldo disponível.
    """
    existentes = set(vinculo.parcelas.values_list("competencia", flat=True))
    competencia = vinculo.inicio.replace(day=1)
    ultimo = vinculo.fim.replace(day=1)
    criadas = []
    while competencia <= ultimo:
        if competencia not in existentes:
            proximo_mes = (competencia + dt.timedelta(days=32)).replace(day=1)
            fim_mes = proximo_mes - dt.timedelta(days=1)
            inicio_ativo = max(vinculo.inicio, competencia)
            fim_ativo = min(vinculo.fim, fim_mes)
            dias_ativos = (fim_ativo - inicio_ativo).days + 1
            dias_no_mes = (proximo_mes - competencia).days
            valor = (
                vinculo.valor_mensal * Decimal(dias_ativos) / Decimal(dias_no_mes)
            ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if valor > ZERO:
                criadas.append(
                    ParcelaBolsa.objects.create(
                        vinculo=vinculo, competencia=competencia, valor=valor
                    )
                )
        competencia = (competencia + dt.timedelta(days=32)).replace(day=1)

    anos_sem_saldo = set()
    for parcela in criadas:
        if parcela.ano_fiscal in anos_sem_saldo:
            continue
        try:
            alocar_parcela(parcela)
        except (SaldoInsuficiente, ExercicioFechado):
            anos_sem_saldo.add(parcela.ano_fiscal)

    return criadas


def _validar_empenho_previsto(
    parcela: ParcelaBolsa, empenho_previsto: Empenho | None
) -> None:
    if empenho_previsto is None:
        return
    unidade = parcela.vinculo.unidade
    natureza = parcela.vinculo.finalidade.natureza
    if (
        empenho_previsto.centro_id != unidade.centro_id
        or empenho_previsto.ano_fiscal != parcela.ano_fiscal
        or empenho_previsto.natureza_id != natureza.pk
    ):
        raise ValidationError(
            "O empenho previsto precisa ser do mesmo centro, ano fiscal e natureza."
        )


@transaction.atomic
def alocar_parcela(
    parcela: ParcelaBolsa, empenho_previsto: Empenho | None = None
) -> ParcelaBolsa:
    """
    Reserva o valor da parcela no saldo da subunidade (plano, fora do razão). Só
    funciona se a subunidade tiver saldo *disponível* naquele ano e natureza; caso
    contrário a parcela continua PREVISTA (aparece no compromisso futuro).
    ``empenho_previsto`` indica qual empenho deve pagá-la (base do alerta de
    complemento do empenho).
    """
    unidade = parcela.vinculo.unidade
    natureza = parcela.vinculo.finalidade.natureza
    _travar_centros([unidade.centro_id])
    parcela.refresh_from_db()

    if parcela.status != ParcelaBolsa.Status.PREVISTA:
        raise RegraDeNegocio(f"A parcela está {parcela.get_status_display().lower()}.")
    _exigir_exercicio_aberto(unidade.centro_id, parcela.ano_fiscal)

    _validar_empenho_previsto(parcela, empenho_previsto)

    disponivel = saldos.disponivel_unidade(unidade, parcela.ano_fiscal, natureza)
    if disponivel < parcela.valor:
        raise SaldoInsuficiente(
            f"A unidade '{unidade}' tem {disponivel} disponível em {parcela.ano_fiscal} "
            f"({natureza}) e a parcela é de {parcela.valor}: ela permanece prevista."
        )

    parcela.status = ParcelaBolsa.Status.ALOCADA
    parcela.empenho_previsto = empenho_previsto
    parcela.save()
    return parcela


@transaction.atomic
def editar_alocacao_parcela(
    parcela: ParcelaBolsa,
    *,
    valor=None,
    empenho_previsto=_MANTER,
) -> ParcelaBolsa:
    """Edita valor/empenho previsto de uma parcela alocada no mês atual ou futuro."""
    centro_id = parcela.vinculo.unidade.centro_id
    _travar_centros([centro_id])
    parcela = ParcelaBolsa.objects.select_for_update().get(pk=parcela.pk)
    vinculo = parcela.vinculo
    unidade = vinculo.unidade
    natureza = vinculo.finalidade.natureza

    if parcela.status != ParcelaBolsa.Status.ALOCADA:
        raise RegraDeNegocio("Somente parcelas alocadas podem ter a alocação editada.")
    if parcela.competencia < timezone.localdate().replace(day=1):
        raise RegraDeNegocio(
            "Somente parcelas do mês atual ou de competências futuras podem ser editadas."
        )
    if parcela.lista_id is not None:
        raise RegraDeNegocio(
            "Remova a parcela da Lista SIAFI em rascunho antes de editar a alocação."
        )
    _exigir_exercicio_aberto(unidade.centro_id, parcela.ano_fiscal)

    novo_valor = parcela.valor if valor is None else _positivo(valor, "valor")
    novo_empenho = (
        parcela.empenho_previsto if empenho_previsto is _MANTER else empenho_previsto
    )
    _validar_empenho_previsto(parcela, novo_empenho)

    aumento = novo_valor - parcela.valor
    if aumento > ZERO:
        disponivel = saldos.disponivel_unidade(unidade, parcela.ano_fiscal, natureza)
        if disponivel < aumento:
            raise SaldoInsuficiente(
                f"A unidade '{unidade}' tem {disponivel} disponível em "
                f"{parcela.ano_fiscal} ({natureza}) e a alocação precisa de mais "
                f"{aumento}."
            )

    campos_alterados = []
    if parcela.valor != novo_valor:
        parcela.valor = novo_valor
        campos_alterados.append("valor")
    novo_empenho_id = novo_empenho.pk if novo_empenho is not None else None
    if parcela.empenho_previsto_id != novo_empenho_id:
        parcela.empenho_previsto = novo_empenho
        campos_alterados.append("empenho_previsto")
    if campos_alterados:
        parcela.save(update_fields=campos_alterados)
    return parcela


@transaction.atomic
def cancelar_parcela(parcela: ParcelaBolsa) -> ParcelaBolsa:
    """Cancela a parcela (bolsa cancelada, por exemplo), liberando a reserva."""
    _travar_centros([parcela.vinculo.unidade.centro_id])
    parcela = (
        ParcelaBolsa.objects.select_for_update()
        .select_related("lista")
        .get(pk=parcela.pk)
    )
    if parcela.status == ParcelaBolsa.Status.PAGA:
        raise RegraDeNegocio("Parcela já paga: corrija o pagamento, não cancele.")
    if (
        parcela.lista_id is not None
        and parcela.lista.status == ListaSIAFI.Status.RASCUNHO
    ):
        parcela.lista = None
    parcela.status = ParcelaBolsa.Status.CANCELADA
    parcela.save()
    return parcela


def criar_lista(centro: Centro, competencia: dt.date) -> ListaSIAFI:
    return ListaSIAFI.objects.create(centro=centro, competencia=competencia)


@transaction.atomic
def incluir_parcelas(
    lista: ListaSIAFI, parcelas: Iterable[ParcelaBolsa]
) -> list[ParcelaBolsa]:
    """Coloca parcelas ALOCADAS da competência da lista em uma Lista SIAFI (rascunho)."""
    lista = ListaSIAFI.objects.select_for_update().get(pk=lista.pk)
    if lista.status != ListaSIAFI.Status.RASCUNHO:
        raise RegraDeNegocio("A lista já foi paga.")
    adicionadas = []
    for parcela in parcelas:
        parcela = (
            ParcelaBolsa.objects.select_for_update()
            .select_related("vinculo__unidade")
            .get(pk=parcela.pk)
        )
        if parcela.status != ParcelaBolsa.Status.ALOCADA:
            raise RegraDeNegocio(
                f"A parcela {parcela} precisa estar alocada para entrar em uma lista."
            )
        if parcela.competencia != lista.competencia:
            raise ValidationError("A parcela é de outra competência.")
        if parcela.vinculo.unidade.centro_id != lista.centro_id:
            raise ValidationError("A parcela é de uma unidade de outro centro.")
        if parcela.lista_id is not None:
            raise RegraDeNegocio("A parcela já está em uma lista.")
        parcela.lista = lista
        parcela.save(update_fields=["lista"])
        adicionadas.append(parcela)
    return adicionadas


@transaction.atomic
def remover_parcela_da_lista(lista: ListaSIAFI, parcela: ParcelaBolsa) -> None:
    lista = ListaSIAFI.objects.select_for_update().get(pk=lista.pk)
    if lista.status != ListaSIAFI.Status.RASCUNHO:
        raise RegraDeNegocio("Não é possível alterar uma lista já paga.")
    parcela = ParcelaBolsa.objects.select_for_update().get(pk=parcela.pk, lista=lista)
    parcela.lista = None
    parcela.save(update_fields=["lista"])


@transaction.atomic
def pagar_lista(
    lista: ListaSIAFI,
    usuario,
    numero_siafi: str,
    *,
    divisoes: dict[int, Sequence[tuple[Empenho, Decimal]]] | None = None,
    data=None,
) -> Transacao:
    """
    Registra a Lista SIAFI como paga (o pagamento de fato aconteceu em outro sistema) e
    gera todos os lançamentos de uma vez.

    Por padrão cada parcela sai do ``empenho_previsto``. Para completar com outro
    empenho (fim de ano), passe ``divisoes={parcela.pk: [(empenho, valor), ...]}``;
    a soma das partes precisa ser igual ao valor da parcela. ``numero_siafi`` é a chave
    de conciliação com o outro sistema e é obrigatório.
    """
    numero = (numero_siafi or "").strip()
    if not numero:
        raise ValidationError("Informe o número da Lista no SIAFI para confirmar.")
    _travar_centros([lista.centro_id])
    lista = ListaSIAFI.objects.select_for_update().get(pk=lista.pk)
    if lista.status != ListaSIAFI.Status.RASCUNHO:
        raise RegraDeNegocio("A lista já foi paga.")

    parcelas = list(
        lista.parcelas.select_related(
            "vinculo__unidade",
            "vinculo__finalidade__natureza",
            "empenho_previsto",
        )
    )
    if not parcelas:
        raise RegraDeNegocio("A lista está vazia.")

    divisoes = divisoes or {}
    linhas: list[LinhaSpec] = []
    for parcela in parcelas:
        if parcela.status != ParcelaBolsa.Status.ALOCADA:
            raise RegraDeNegocio(f"A parcela {parcela} não está alocada.")
        if parcela.lista_id != lista.pk:
            raise RegraDeNegocio(f"A parcela {parcela} não pertence a esta lista.")
        partes = divisoes.get(parcela.pk)
        if partes is None:
            if parcela.empenho_previsto is None:
                raise RegraDeNegocio(
                    f"Informe de qual empenho sai a parcela de {parcela.vinculo.bolsista}."
                )
            partes = [(parcela.empenho_previsto, parcela.valor)]
        if sum((_dinheiro(v) for _, v in partes), ZERO) != parcela.valor:
            raise ValidationError(
                f"As partes da parcela de {parcela.vinculo.bolsista} não somam {parcela.valor}."
            )
        for empenho, valor in partes:
            if (
                empenho.centro_id != lista.centro_id
                or empenho.ano_fiscal != lista.ano_fiscal
            ):
                raise ValidationError(
                    f"O empenho {empenho} não é do centro/ano fiscal desta lista."
                )
            linhas.append(
                LinhaSpec(
                    Codigo.PAGAMENTO,
                    lista.centro,
                    lista.ano_fiscal,
                    empenho.natureza,
                    -_positivo(valor),
                    empenho=empenho,
                    unidade=parcela.vinculo.unidade,
                    finalidade=parcela.vinculo.finalidade,
                )
            )

    # As parcelas deixam de contar como "alocadas" antes de conferir os saldos: o
    # saldo da unidade e o alocado caem juntos, então o disponível não muda.
    for parcela in parcelas:
        parcela.status = ParcelaBolsa.Status.PAGA
        parcela.save(update_fields=["status"])

    transacao = _gravar(
        operacao=Operacao.LISTA_SIAFI,
        usuario=usuario,
        linhas=linhas,
        data=data,
        justificativa=f"Lista SIAFI {numero}",
    )
    lista.numero_siafi = numero
    lista.status = ListaSIAFI.Status.PAGA
    lista.transacao = transacao
    lista.save()
    return transacao
