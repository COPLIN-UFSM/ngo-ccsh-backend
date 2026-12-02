import datetime as dt
from dataclasses import replace
from decimal import Decimal as D
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.urls import reverse
from entidades.models import Centro
from rest_framework.test import APIClient

from despesas import saldos, services
from despesas.models import (
    ExercicioCentro,
    Lancamento,
    TipoMovimento,
    Transacao,
    VinculoBolsa,
)
from despesas.services import ExercicioFechado, SaldoInsuficiente
from despesas.tests.helpers import BaseRazao


class ConversaoTests(BaseRazao):
    def setUp(self):
        super().setUp()
        self.api = APIClient()
        self.api.force_authenticate(user=self.usuario)
        self.creditar(1000)

    def converter(self, valor, unidade=None, origem=None, destino=None):
        return services.converter_natureza(
            self.centro,
            2026,
            origem or self.custeio,
            destino or self.capital,
            valor,
            self.usuario,
            unidade=unidade,
        )

    def saldos_api(self):
        response = self.api.get(
            reverse("despesas:centros-list"),
            {"ano_fiscal": 2026, "id_centro_interno": self.centro.pk},
        )
        self.assertEqual(response.status_code, 200, response.data)
        return {
            item["id_natureza"]: item for item in response.data["data"][0]["saldos"]
        }

    def test_saldo_disponivel_para_distribuir_apos_conversao_centro(self):
        self.creditar(9000, natureza=self.capital)
        self.creditar(1000, natureza=self.capital)
        conversao = self.converter(5000, origem=self.capital, destino=self.custeio)
        valores = self.saldos_api()
        self.assertEqual(
            valores[self.capital.pk]["nao_distribuido_unidades"], "5000.00"
        )
        self.assertEqual(
            valores[self.custeio.pk]["nao_distribuido_unidades"], "6000.00"
        )

        payload = {
            "operacao": "distribuicao",
            "id_centro": self.centro.pk,
            "ano_fiscal": 2026,
            "id_natureza": self.capital.pk,
            "id_unidade": self.A.pk,
            "montante": "5000.01",
        }
        url = reverse("despesas:transacoes-list")
        self.assertEqual(self.api.post(url, payload, format="json").status_code, 400)
        payload["montante"] = "5000.00"
        self.assertEqual(self.api.post(url, payload, format="json").status_code, 201)
        self.assertEqual(
            self.saldos_api()[self.capital.pk]["nao_distribuido_unidades"], "0.00"
        )
        self.assertEqual(conversao.lancamentos.count(), 2)

    def test_saldo_nao_distribuido_apos_conversao_unidade_e_correcao(self):
        self.distribuir(self.A, 600)
        conversao = self.converter(200, unidade=self.A)
        valores = self.saldos_api()
        self.assertEqual(valores[self.custeio.pk]["nao_distribuido_unidades"], "400.00")
        self.assertEqual(valores[self.capital.pk]["nao_distribuido_unidades"], "0.00")
        self.assertEqual(valores[self.custeio.pk]["distribuido_unidades"], "600.00")
        self.assertEqual(valores[self.capital.pk]["distribuido_unidades"], "0.00")

        linhas = services.linhas_vigentes(conversao)
        corrigida = services.corrigir_transacao(
            conversao,
            self.usuario,
            justificativa="Ajuste",
            linhas=[
                linhas[0].com(montante=D("-100")),
                linhas[1].com(montante=D("100")),
            ],
        )
        valores = self.saldos_api()
        self.assertEqual(valores[self.custeio.pk]["nao_distribuido_unidades"], "400.00")
        self.assertEqual(valores[self.capital.pk]["nao_distribuido_unidades"], "0.00")
        services.corrigir_transacao(
            corrigida, self.usuario, justificativa="Cancelamento", linhas=[]
        )
        valores = self.saldos_api()
        self.assertEqual(valores[self.custeio.pk]["nao_distribuido_unidades"], "400.00")
        self.assertEqual(valores[self.capital.pk]["nao_distribuido_unidades"], "0.00")

    def test_saldo_nao_distribuido_apos_correcao_de_conversao_centro(self):
        conversao = self.converter(200)
        linhas = services.linhas_vigentes(conversao)
        corrigida = services.corrigir_transacao(
            conversao,
            self.usuario,
            justificativa="Ajuste",
            linhas=[
                linhas[0].com(montante=D("-100")),
                linhas[1].com(montante=D("100")),
            ],
        )
        valores = self.saldos_api()
        self.assertEqual(valores[self.custeio.pk]["nao_distribuido_unidades"], "900.00")
        self.assertEqual(valores[self.capital.pk]["nao_distribuido_unidades"], "100.00")
        services.corrigir_transacao(
            corrigida, self.usuario, justificativa="Cancelamento", linhas=[]
        )
        valores = self.saldos_api()
        self.assertEqual(
            valores[self.custeio.pk]["nao_distribuido_unidades"], "1000.00"
        )
        self.assertEqual(valores[self.capital.pk]["nao_distribuido_unidades"], "0.00")

    def test_centro_respeita_os_dois_limites_sem_soma_los(self):
        empenho = self.novo_empenho("001", self.bolsa2a)
        services.reforcar_empenho(empenho, 600, self.usuario)
        self.distribuir(self.A, 700)
        antes = (Transacao.objects.count(), Lancamento.objects.count())
        with self.assertRaises(SaldoInsuficiente):
            self.converter("300.01")
        self.assertEqual((Transacao.objects.count(), Lancamento.objects.count()), antes)
        transacao = self.converter("300.00")
        self.assertEqual(transacao.lancamentos.count(), 2)
        self.assertTrue(
            all(
                item.empenho_id is None and item.unidade_id is None
                for item in transacao.lancamentos.all()
            )
        )
        self.assertEqual(empenho.saldo, D("600"))
        self.assertEqual(saldos.total_centro(self.centro, 2026, self.custeio), D("700"))
        self.assertEqual(saldos.total_centro(self.centro, 2026, self.capital), D("300"))
        self.assertEqual(saldos.saldo_unidade(self.A, 2026, self.custeio), D("700"))

    def test_centro_nao_converte_valor_empenhado(self):
        empenho = self.novo_empenho("001", self.bolsa2a)
        services.reforcar_empenho(empenho, 800, self.usuario)
        with self.assertRaises(SaldoInsuficiente):
            self.converter("200.01")
        self.converter("200.00")

    def test_converter_no_sentido_inverso(self):
        self.converter("125.50")
        self.converter("25.50", origem=self.capital, destino=self.custeio)
        self.assertEqual(saldos.total_centro(self.centro, 2026, self.custeio), D("900"))
        self.assertEqual(saldos.total_centro(self.centro, 2026, self.capital), D("100"))

    def test_unidade_limita_recurso_livre_compartilhado_e_reservas(self):
        empenho = self.novo_empenho("001", self.bolsa2a)
        services.reforcar_empenho(empenho, 600, self.usuario)
        self.distribuir(self.A, 700)
        self.distribuir(self.B, 200)
        vinculo = VinculoBolsa.objects.create(
            bolsista=self.bolsista(),
            unidade=self.A,
            finalidade=self.bolsa2a,
            valor_mensal=D("350"),
            inicio=dt.date(2026, 1, 1),
            fim=dt.date(2026, 1, 31),
        )
        services.gerar_parcelas(vinculo)
        with self.assertRaises(SaldoInsuficiente):
            self.converter("350.01", unidade=self.A)
        transacao = self.converter("350", unidade=self.A)
        self.assertTrue(
            all(
                item.empenho_id is None and item.unidade_id == self.A.pk
                for item in transacao.lancamentos.all()
            )
        )
        self.assertEqual(saldos.disponivel_unidade(self.A, 2026, self.custeio), D("0"))
        self.assertEqual(saldos.saldo_unidade(self.A, 2026, self.capital), D("350"))
        self.assertEqual(saldos.saldo_unidade(self.B, 2026, self.custeio), D("200"))
        self.assertEqual(empenho.saldo, D("600"))
        with self.assertRaises(SaldoInsuficiente):
            self.converter("50.01", unidade=self.B)
        self.converter("50.00", unidade=self.B)

    def test_unidade_de_outro_centro_exercicio_fechado_e_valores_invalidos(self):
        outro = Centro.objects.create(
            nome_centro="Outro", sigla_centro="OUT", cod_estruturado="12"
        )
        unidade = self.nova_unidade("Outra", "12.01", centro=outro)
        for valor, origem, destino, alvo in [
            (0, self.custeio, self.capital, None),
            (-1, self.custeio, self.capital, None),
            (1, self.custeio, self.custeio, None),
            (1, self.custeio, self.capital, unidade),
        ]:
            with (
                self.subTest(valor=valor, alvo=alvo),
                self.assertRaises(ValidationError),
            ):
                self.converter(valor, alvo, origem, destino)
        ExercicioCentro.objects.filter(centro=self.centro, ano_fiscal=2026).update(
            status=ExercicioCentro.Status.FECHADO
        )
        with self.assertRaises(ExercicioFechado):
            self.converter(1)

    def test_correcao_deve_preservar_formato_e_saldos(self):
        original = self.converter(200)
        linhas = services.linhas_vigentes(original)
        antes = (Transacao.objects.count(), Lancamento.objects.count())
        invalidas = [
            [linhas[0]],
            [linhas[0], linhas[1].com(montante=D("199"))],
            [linhas[0], linhas[1].com(unidade=self.A)],
            [linhas[0].com(empenho=self.novo_empenho("001", self.bolsa2a)), linhas[1]],
        ]
        for novas in invalidas:
            with self.subTest(novas=novas), self.assertRaises(ValidationError):
                services.corrigir_transacao(
                    original, self.usuario, justificativa="erro", linhas=novas
                )
        self.assertEqual((Transacao.objects.count(), Lancamento.objects.count()), antes)
        corrigida = services.corrigir_transacao(
            original,
            self.usuario,
            justificativa="ajuste",
            linhas=[
                linhas[0].com(montante=D("-100")),
                linhas[1].com(montante=D("100")),
            ],
        )
        self.assertEqual(saldos.total_centro(self.centro, 2026, self.capital), D("100"))
        services.corrigir_transacao(
            corrigida, self.usuario, justificativa="cancelar", linhas=[]
        )
        self.assertEqual(saldos.total_centro(self.centro, 2026, self.capital), D("0"))

    def test_correcao_de_outra_operacao_nao_pode_criar_conversao(self):
        credito = services.creditar(self.centro, 2026, self.custeio, 10, self.usuario)
        linha = services.LinhaSpec(
            TipoMovimento.Codigo.CONVERSAO_NATUREZA,
            self.centro,
            2026,
            self.custeio,
            D("-1"),
        )
        with self.assertRaises(ValidationError):
            services.corrigir_transacao(
                credito, self.usuario, justificativa="erro", linhas=[linha]
            )

    def test_correcao_nao_estorna_recursos_ja_empenhados_no_destino(self):
        transacao = self.converter(200)
        empenho = self.novo_empenho("002", self.obra)
        services.reforcar_empenho(empenho, 200, self.usuario)
        antes = (Transacao.objects.count(), Lancamento.objects.count())
        with self.assertRaises(SaldoInsuficiente):
            services.corrigir_transacao(
                transacao, self.usuario, justificativa="cancelar", linhas=[]
            )
        self.assertEqual((Transacao.objects.count(), Lancamento.objects.count()), antes)
        self.assertEqual(saldos.total_centro(self.centro, 2026, self.capital), D("200"))

    def test_estorno_de_conversao_antiga_com_empenho(self):
        origem = self.novo_empenho("001", self.bolsa2a)
        destino = self.novo_empenho("002", self.obra)
        services.reforcar_empenho(origem, 100, self.usuario)
        codigo = TipoMovimento.Codigo.CONVERSAO_NATUREZA
        antiga = replace(TipoMovimento.DEFINICOES[codigo], empenho="obrigatorio")
        with patch.dict(TipoMovimento.DEFINICOES, {codigo: antiga}):
            transacao = services._gravar(
                operacao=Transacao.Operacao.CONVERSAO,
                usuario=self.usuario,
                linhas=[
                    services.LinhaSpec(
                        codigo,
                        self.centro,
                        2026,
                        self.custeio,
                        D("-50"),
                        empenho=origem,
                    ),
                    services.LinhaSpec(
                        codigo,
                        self.centro,
                        2026,
                        self.capital,
                        D("50"),
                        empenho=destino,
                    ),
                ],
            )
        with self.assertRaises(ValidationError):
            services.corrigir_transacao(transacao, self.usuario, justificativa="erro")
        correcao = services.corrigir_transacao(
            transacao, self.usuario, justificativa="cancelar", linhas=[]
        )
        self.assertEqual(correcao.lancamentos.count(), 2)
        self.assertEqual(origem.saldo, D("100"))
        self.assertEqual(destino.saldo, D("0"))

    def test_api_corrige_conversao_e_rejeita_linhas_incompativeis(self):
        transacao = self.converter(100)
        url = reverse("despesas:transacoes-corrigir", args=[transacao.pk])
        linhas = [
            {
                "tipo": "conversao_natureza",
                "centro": self.centro.pk,
                "ano_fiscal": 2026,
                "natureza": self.custeio.pk,
                "montante": "-50.00",
            },
            {
                "tipo": "conversao_natureza",
                "centro": self.centro.pk,
                "ano_fiscal": 2026,
                "natureza": self.capital.pk,
                "montante": "49.00",
            },
        ]
        resposta = self.api.post(
            url, {"justificativa": "Ajuste", "linhas": linhas}, format="json"
        )
        self.assertEqual(resposta.status_code, 400, resposta.data)
        self.assertFalse(transacao.correcoes.exists())
        linhas[1]["montante"] = "50.00"
        resposta = self.api.post(
            url, {"justificativa": "Ajuste", "linhas": linhas}, format="json"
        )
        self.assertEqual(resposta.status_code, 201, resposta.data)
        self.assertEqual(resposta.data["id_transacao_corrigida"], transacao.pk)
        self.assertEqual(saldos.total_centro(self.centro, 2026, self.capital), D("50"))

    def test_endpoints_autenticacao_validacao_e_retorno(self):
        dados = {
            "ano_fiscal": 2026,
            "id_natureza_origem": self.custeio.pk,
            "id_natureza_destino": self.capital.pk,
            "montante": "100.00",
        }
        centro_url = reverse("despesas:centros-converter")
        unidade_url = reverse("despesas:unidades-converter")
        self.distribuir(self.A, 300)
        resposta = self.api.post(
            centro_url, {**dados, "id_centro": self.centro.pk}, format="json"
        )
        self.assertEqual(resposta.status_code, 201, resposta.data)
        self.assertEqual(resposta.data["operacao"], "conversao")
        self.assertEqual(len(resposta.data["lancamentos"]), 2)
        resposta = self.api.post(
            unidade_url, {**dados, "id_unidade": self.A.pk}, format="json"
        )
        self.assertEqual(resposta.status_code, 201, resposta.data)
        self.assertEqual(
            {linha["id_unidade"] for linha in resposta.data["lancamentos"]}, {self.A.pk}
        )
        resposta = self.api.post(
            unidade_url,
            {**dados, "id_unidade": self.A.pk, "montante": "200.01"},
            format="json",
        )
        self.assertEqual(resposta.status_code, 400, resposta.data)
        self.assertEqual(saldos.saldo_unidade(self.A, 2026, self.custeio), D("200"))
        centros = self.api.get(reverse("despesas:centros-list"), {"ano_fiscal": 2026})
        centro = centros.data["data"][0]
        saldos_centro = {item["id_natureza"]: item for item in centro["saldos"]}
        self.assertEqual(saldos_centro[self.custeio.pk]["saldo"], "800.00")
        self.assertEqual(saldos_centro[self.capital.pk]["saldo"], "200.00")
        unidades = self.api.get(reverse("despesas:unidades-list"), {"ano_fiscal": 2026})
        unidade = next(
            item
            for item in unidades.data["data"]
            if item["id_unidade_interna"] == self.A.pk
        )
        saldos_unidade = {item["id_natureza"]: item for item in unidade["saldos"]}
        self.assertEqual(saldos_unidade[self.custeio.pk]["saldo"], "200.00")
        self.assertEqual(saldos_unidade[self.capital.pk]["saldo"], "100.00")
        for mudanca in [
            {"id_natureza_destino": self.custeio.pk},
            {"id_natureza_destino": 999999},
            {"ano_fiscal": 0},
            {"montante": "0"},
            {"id_empenho": 1},
            {"id_centro": 999999},
        ]:
            resposta = self.api.post(
                centro_url,
                {**dados, "id_centro": self.centro.pk, **mudanca},
                format="json",
            )
            self.assertEqual(resposta.status_code, 400, resposta.data)
        resposta = self.api.post(
            unidade_url, {**dados, "id_unidade": 999999}, format="json"
        )
        self.assertEqual(resposta.status_code, 400, resposta.data)
        resposta = self.api.post(centro_url, [], format="json")
        self.assertEqual(resposta.status_code, 400, resposta.data)
        resposta = self.api.post(
            reverse("despesas:transacoes-list"),
            {
                "operacao": "conversao",
                "id_empenho_origem": 1,
                "id_empenho_destino": 2,
                "montante": "10.00",
            },
            format="json",
        )
        self.assertEqual(resposta.status_code, 400, resposta.data)
        self.api.force_authenticate(user=None)
        for url in (centro_url, unidade_url):
            self.assertEqual(self.api.post(url, {}, format="json").status_code, 401)
