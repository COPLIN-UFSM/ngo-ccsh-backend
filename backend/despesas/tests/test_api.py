import datetime as dt
from decimal import Decimal

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from entidades.models import Centro, CentroSIE, Unidade, UnidadeSIE
from rest_framework.test import APIClient

from despesas import saldos, services
from despesas.models import (
    Empenho,
    Lancamento,
    ListaSIAFI,
    ParcelaBolsa,
    Transacao,
    VinculoBolsa,
)
from despesas.services import TRANSPORTAR, DestinoSaldo
from despesas.tests.helpers import BaseRazao


class TransactionApiTests(BaseRazao):
    def setUp(self):
        super().setUp()
        self.api = APIClient()
        self.api.force_authenticate(user=self.usuario)

    def test_create_credit_returns_transaction_and_ledger_lines(self):
        response = self.api.post(
            reverse("despesas:transacoes-list"),
            {
                "operacao": "credito",
                "id_centro": self.centro.pk,
                "ano_fiscal": 2026,
                "id_natureza": self.custeio.pk,
                "montante": "500.00",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["operacao"], Transacao.Operacao.CREDITO)
        self.assertEqual(response.data["id_usuario"], self.usuario.pk)
        self.assertEqual(len(response.data["lancamentos"]), 1)
        self.assertEqual(response.data["lancamentos"][0]["id_centro"], self.centro.pk)
        self.assertEqual(response.data["lancamentos"][0]["montante"], "500.00")

    def test_balance_lists_import_new_sie_centers_and_units(self):
        centro_sie = CentroSIE.objects.create(
            nome_centro="Centro SIE",
            sigla_centro="SIE-C",
            cod_estruturado="SIE-C",
        )
        unidade_sie = UnidadeSIE.objects.create(
            nome_unidade="Unidade SIE",
            cod_estruturado="SIE-C.01",
            centro_id=centro_sie.pk,
            tipo_unidade=self.tipo_unidade,
            situacao_unidade=self.situacao,
        )
        centers = self.api.get(reverse("despesas:centros-list"), {"ano_fiscal": 2026})
        units = self.api.get(reverse("despesas:unidades-list"), {"ano_fiscal": 2026})

        self.assertEqual(centers.status_code, 200, centers.data)
        self.assertEqual(units.status_code, 200, units.data)
        centro = Centro._base_manager.get(centro_sie=centro_sie)
        unidade = Unidade._base_manager.get(unidade_sie=unidade_sie)
        self.assertIn(
            centro.pk,
            {item["id_centro_interno"] for item in centers.data["data"]},
        )
        self.assertIn(
            unidade.pk,
            {item["id_unidade_interna"] for item in units.data["data"]},
        )

    def test_invalid_balance_query_does_not_import_sie_centers(self):
        centro_sie = CentroSIE.objects.create(
            nome_centro="Centro SIE",
            sigla_centro="SIE-C",
            cod_estruturado="SIE-C",
        )

        response = self.api.get(reverse("despesas:centros-list"))

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Centro._base_manager.filter(centro_sie=centro_sie).exists())

    def test_unit_and_center_balance_endpoints_separate_distribution_and_transfer(self):
        self.creditar(300)
        self.distribuir(self.A, 200)
        services.transferir_entre_unidades(
            self.centro,
            2026,
            self.custeio,
            self.A,
            self.B,
            50,
            self.usuario,
        )

        units = self.api.get(reverse("despesas:unidades-list"), {"ano_fiscal": 2026})
        self.assertEqual(units.status_code, 200, units.data)
        unit_rows = units.data["data"] if isinstance(units.data, dict) else units.data
        by_id = {row["id_unidade_interna"]: row for row in unit_rows}
        a_balance = next(
            item
            for item in by_id[self.A.pk]["saldos"]
            if item["id_natureza"] == self.custeio.pk
        )
        b_balance = next(
            item
            for item in by_id[self.B.pk]["saldos"]
            if item["id_natureza"] == self.custeio.pk
        )
        self.assertEqual(a_balance["entrada"], "200.00")
        self.assertEqual(a_balance["recebido"], "0.00")
        self.assertEqual(a_balance["transferido"], "50.00")
        self.assertEqual(a_balance["saldo"], "150.00")
        self.assertEqual(b_balance["entrada"], "0.00")
        self.assertEqual(b_balance["recebido"], "50.00")
        self.assertEqual(b_balance["transferido"], "0.00")
        self.assertEqual(b_balance["saldo"], "50.00")

        centers = self.api.get(reverse("despesas:centros-list"), {"ano_fiscal": 2026})
        self.assertEqual(centers.status_code, 200, centers.data)
        center_rows = (
            centers.data["data"] if isinstance(centers.data, dict) else centers.data
        )
        center_balance = next(
            item
            for item in center_rows[0]["saldos"]
            if item["id_natureza"] == self.custeio.pk
        )
        self.assertEqual(center_balance["orcamento"], "300.00")
        self.assertEqual(center_balance["gasto"], "0.00")
        self.assertEqual(center_balance["saldo"], "300.00")
        self.assertEqual(center_balance["distribuido_unidades"], "200.00")
        self.assertEqual(center_balance["nao_distribuido_unidades"], "100.00")

    def test_center_distribution_is_not_expense_and_spending_is_unit_scoped(self):
        self.creditar(1000)
        self.distribuir(self.A, 500)
        self.distribuir(self.B, 500)
        empenho = self.novo_empenho("001", self.bolsa2a)
        services.reforcar_empenho(empenho, 200, self.usuario)
        services.registrar_despesa(
            empenho,
            self.A,
            self.bolsa2a,
            200,
            self.usuario,
        )

        centers = self.api.get(reverse("despesas:centros-list"), {"ano_fiscal": 2026})
        self.assertEqual(centers.status_code, 200, centers.data)
        center_rows = (
            centers.data["data"] if isinstance(centers.data, dict) else centers.data
        )
        center_balance = next(
            item
            for item in center_rows[0]["saldos"]
            if item["id_natureza"] == self.custeio.pk
        )
        self.assertEqual(center_balance["orcamento"], "1000.00")
        self.assertEqual(center_balance["gasto"], "200.00")
        self.assertEqual(center_balance["saldo"], "800.00")
        self.assertEqual(center_balance["distribuido_unidades"], "1000.00")
        self.assertEqual(center_balance["nao_distribuido_unidades"], "0.00")

        units = self.api.get(reverse("despesas:unidades-list"), {"ano_fiscal": 2026})
        self.assertEqual(units.status_code, 200, units.data)
        unit_rows = units.data["data"] if isinstance(units.data, dict) else units.data
        by_id = {row["id_unidade_interna"]: row for row in unit_rows}
        a_balance = next(
            item
            for item in by_id[self.A.pk]["saldos"]
            if item["id_natureza"] == self.custeio.pk
        )
        b_balance = next(
            item
            for item in by_id[self.B.pk]["saldos"]
            if item["id_natureza"] == self.custeio.pk
        )
        self.assertEqual(a_balance["orcamento"], "500.00")
        self.assertEqual(a_balance["gasto"], "200.00")
        self.assertEqual(a_balance["saldo"], "300.00")
        self.assertEqual(b_balance["orcamento"], "500.00")
        self.assertEqual(b_balance["gasto"], "0.00")
        self.assertEqual(b_balance["saldo"], "500.00")

    def test_center_balance_metrics_are_reported_per_natureza(self):
        self.creditar(300)
        empenho_custeio = self.novo_empenho("001", self.bolsa2a)
        services.reforcar_empenho(empenho_custeio, 150, self.usuario)
        self.distribuir(self.A, 100)
        services.transferir_entre_unidades(
            self.centro,
            2026,
            self.custeio,
            self.A,
            self.B,
            20,
            self.usuario,
        )
        services.registrar_despesa(
            empenho_custeio,
            self.A,
            self.bolsa2a,
            50,
            self.usuario,
        )
        services.converter_natureza(
            self.centro,
            2026,
            self.custeio,
            self.capital,
            20,
            self.usuario,
        )

        response = self.api.get(
            reverse("despesas:centros-list"),
            {"ano_fiscal": 2026},
        )
        self.assertEqual(response.status_code, 200, response.data)
        center_rows = (
            response.data["data"] if isinstance(response.data, dict) else response.data
        )
        by_natureza = {row["id_natureza"]: row for row in center_rows[0]["saldos"]}

        custeio = by_natureza[self.custeio.pk]
        self.assertEqual(custeio["orcamento"], "300.00")
        self.assertEqual(custeio["gasto"], "70.00")
        self.assertEqual(custeio["empenhado"], "100.00")
        self.assertEqual(custeio["saldo"], "230.00")
        self.assertEqual(custeio["saldo_projetado"], "130.00")
        self.assertEqual(custeio["distribuido_unidades"], "100.00")
        self.assertEqual(custeio["nao_distribuido_unidades"], "180.00")
        self.assertNotIn("livre", custeio)
        self.assertNotIn("distribuido", custeio)
        self.assertNotIn("nao_distribuido", custeio)

        capital = by_natureza[self.capital.pk]
        self.assertEqual(capital["orcamento"], "20.00")
        self.assertEqual(capital["gasto"], "0.00")
        self.assertEqual(capital["empenhado"], "0.00")
        self.assertEqual(capital["saldo"], "20.00")
        self.assertEqual(capital["saldo_projetado"], "20.00")
        self.assertEqual(capital["distribuido_unidades"], "0.00")
        self.assertEqual(capital["nao_distribuido_unidades"], "20.00")

    def test_center_allocated_balance_sums_units_and_excludes_paid_installments(self):
        self.creditar(1000)
        self.distribuir(self.A, 300)
        self.distribuir(self.B, 200)
        empenho = self.novo_empenho("001", self.bolsa2a)
        services.reforcar_empenho(empenho, 300, self.usuario)

        vinculo_a = VinculoBolsa.objects.create(
            bolsista=self.bolsista("Bolsista A", "101"),
            unidade=self.A,
            finalidade=self.bolsa2a,
            valor_mensal=Decimal("100"),
            inicio=dt.date(2026, 7, 1),
            fim=dt.date(2026, 8, 31),
        )
        vinculo_b = VinculoBolsa.objects.create(
            bolsista=self.bolsista("Bolsista B", "102"),
            unidade=self.B,
            finalidade=self.bolsa2a,
            valor_mensal=Decimal("50"),
            inicio=dt.date(2026, 7, 1),
            fim=dt.date(2026, 8, 31),
        )
        services.gerar_parcelas(vinculo_a)
        services.gerar_parcelas(vinculo_b)

        def saldo_alocado_centro():
            response = self.api.get(
                reverse("despesas:centros-list"), {"ano_fiscal": 2026}
            )
            self.assertEqual(response.status_code, 200, response.data)
            center_rows = (
                response.data["data"]
                if isinstance(response.data, dict)
                else response.data
            )
            center = next(
                item
                for item in center_rows
                if item["id_centro_interno"] == self.centro.pk
            )
            return next(
                item["alocado"]
                for item in center["saldos"]
                if item["id_natureza"] == self.custeio.pk
            )

        self.assertEqual(saldo_alocado_centro(), "300.00")

        parcela = vinculo_a.parcelas.get(competencia=dt.date(2026, 7, 1))
        lista = services.criar_lista(self.centro, parcela.competencia)
        services.incluir_parcelas(lista, [parcela])
        services.pagar_lista(
            lista,
            self.usuario,
            "SIAFI-2026-001",
            divisoes={parcela.pk: [(empenho, parcela.valor)]},
        )

        self.assertEqual(saldo_alocado_centro(), "200.00")

    def test_saldo_nao_distribuido_considera_despesa_propria_e_estorno(self):
        self.creditar(1000)
        self.distribuir(self.A, 300)
        empenho = self.novo_empenho("001", self.bolsa2a)
        services.reforcar_empenho(empenho, 500, self.usuario)
        despesa = services.registrar_despesa(
            empenho, None, self.bolsa2a, 200, self.usuario
        )

        def verificar_ao_distribuir(esperado):
            response = self.api.get(
                reverse("despesas:centros-list"), {"ano_fiscal": 2026}
            )
            self.assertEqual(response.status_code, 200, response.data)
            natureza = next(
                item
                for item in response.data["data"][0]["saldos"]
                if item["id_natureza"] == self.custeio.pk
            )
            self.assertEqual(natureza["distribuido_unidades"], "300.00")
            self.assertEqual(natureza["nao_distribuido_unidades"], esperado)
            self.assertEqual(
                Decimal(esperado),
                saldos.nao_distribuido_centro(self.centro, 2026, self.custeio),
            )

        verificar_ao_distribuir("500.00")
        services.corrigir_transacao(
            despesa, self.usuario, justificativa="Cancelamento", linhas=[]
        )
        verificar_ao_distribuir("700.00")

    def test_saldo_nao_distribuido_considera_correcao_da_distribuicao(self):
        self.creditar(1000)
        distribuicao = self.distribuir(self.A, 300)
        linha = services.linhas_vigentes(distribuicao)[0]
        services.corrigir_transacao(
            distribuicao,
            self.usuario,
            justificativa="Ajuste",
            linhas=[linha.com(montante=Decimal("200"))],
        )
        response = self.api.get(reverse("despesas:centros-list"), {"ano_fiscal": 2026})
        self.assertEqual(response.status_code, 200, response.data)
        natureza = next(
            item
            for item in response.data["data"][0]["saldos"]
            if item["id_natureza"] == self.custeio.pk
        )
        self.assertEqual(natureza["distribuido_unidades"], "200.00")
        self.assertEqual(natureza["nao_distribuido_unidades"], "800.00")

    def test_unit_projected_balance_subtracts_allocations_not_shared_empenho(self):
        self.creditar(1000)
        empenho = self.novo_empenho("001", self.bolsa2a)
        services.reforcar_empenho(empenho, 500, self.usuario)
        self.distribuir(self.A, 600)
        self.distribuir(self.B, 200)
        vinculo = VinculoBolsa.objects.create(
            bolsista=self.bolsista(),
            unidade=self.A,
            finalidade=self.bolsa2a,
            valor_mensal=Decimal("100"),
            inicio=dt.date(2026, 1, 1),
            fim=dt.date(2026, 1, 31),
        )
        services.gerar_parcelas(vinculo)
        parcela = vinculo.parcelas.filter(ano_fiscal=2026).first()
        self.assertIsNotNone(parcela)
        services.registrar_despesa(
            empenho,
            self.A,
            self.bolsa2a,
            50,
            self.usuario,
        )

        response = self.api.get(
            reverse("despesas:unidades-list"),
            {"ano_fiscal": 2026},
        )
        self.assertEqual(response.status_code, 200, response.data)
        rows = (
            response.data["data"] if isinstance(response.data, dict) else response.data
        )
        by_id = {row["id_unidade_interna"]: row for row in rows}
        a = next(
            item
            for item in by_id[self.A.pk]["saldos"]
            if item["id_natureza"] == self.custeio.pk
        )
        b = next(
            item
            for item in by_id[self.B.pk]["saldos"]
            if item["id_natureza"] == self.custeio.pk
        )

        self.assertEqual(a["orcamento"], "600.00")
        self.assertEqual(a["gasto"], "50.00")
        self.assertEqual(a["alocado"], "100.00")
        self.assertEqual(a["saldo"], "550.00")
        self.assertEqual(a["saldo_projetado"], "450.00")
        self.assertEqual(b["saldo"], "200.00")
        self.assertEqual(b["saldo_projetado"], "200.00")
        self.assertNotIn("empenhado", a)

    def test_unit_balances_filter_by_center_and_unit_before_pagination(self):
        outro_centro = Centro.objects.create(
            nome_centro="Outro Centro",
            sigla_centro="OUTRO",
            cod_estruturado="12",
        )
        outra_unidade = self.nova_unidade("Outra", "12.01", centro=outro_centro)
        url = reverse("despesas:unidades-list")

        por_centro = self.api.get(
            url, {"ano_fiscal": 2026, "centro": outro_centro.pk, "page_size": 1}
        )
        self.assertEqual(por_centro.status_code, 200, por_centro.data)
        self.assertEqual(por_centro.data["count"], 1)
        self.assertEqual(
            por_centro.data["data"][0]["id_unidade_interna"], outra_unidade.pk
        )

        por_unidade = self.api.get(
            url, {"ano_fiscal": 2026, "id_unidade_interna": self.B.pk, "page_size": 1}
        )
        self.assertEqual(por_unidade.status_code, 200, por_unidade.data)
        self.assertEqual(por_unidade.data["count"], 1)
        self.assertEqual(por_unidade.data["data"][0]["id_unidade_interna"], self.B.pk)

    def test_centers_endpoint_applies_id_and_categorical_filters(self):
        outro_centro = Centro.objects.create(
            nome_centro="Outro Centro",
            sigla_centro="OUTRO",
            cod_estruturado="12",
        )
        url = reverse("despesas:centros-list")
        selected = self.api.get(
            url,
            {"ano_fiscal": 2026, "id_centro_interno": self.centro.pk},
        )
        self.assertEqual(selected.status_code, 200, selected.data)
        selected_rows = (
            selected.data["data"] if isinstance(selected.data, dict) else selected.data
        )
        self.assertEqual(
            [row["id_centro_interno"] for row in selected_rows],
            [self.centro.pk],
        )

        categories = self.api.get(
            url,
            {"ano_fiscal": 2026, "sigla_centro": "CCSH, OUTRO"},
        )
        self.assertEqual(categories.status_code, 200, categories.data)
        category_rows = (
            categories.data["data"]
            if isinstance(categories.data, dict)
            else categories.data
        )
        self.assertEqual(
            {row["id_centro_interno"] for row in category_rows},
            {self.centro.pk, outro_centro.pk},
        )

    def test_center_metrics_count_fiscal_year_transport(self):
        self.creditar(100)
        empenho_atual = self.novo_empenho("001", self.bolsa2a)
        services.reforcar_empenho(empenho_atual, 100, self.usuario)
        empenho_seguinte = self.novo_empenho(
            "001",
            self.bolsa2a,
            ano=2027,
            empenho_origem=empenho_atual,
        )
        services.fechar_exercicio(
            self.centro,
            2026,
            self.usuario,
            [
                DestinoSaldo(
                    TRANSPORTAR,
                    Decimal("100"),
                    empenho=empenho_atual,
                    novo_empenho=empenho_seguinte,
                )
            ],
        )

        centers = self.api.get(reverse("despesas:centros-list"), {"ano_fiscal": 2026})
        self.assertEqual(centers.status_code, 200, centers.data)
        center_rows = (
            centers.data["data"] if isinstance(centers.data, dict) else centers.data
        )
        outgoing = next(
            item
            for item in center_rows[0]["saldos"]
            if item["id_natureza"] == self.custeio.pk
        )
        self.assertEqual(outgoing["orcamento"], "100.00")
        self.assertEqual(outgoing["gasto"], "100.00")
        self.assertEqual(outgoing["saldo"], "0.00")
        self.assertEqual(outgoing["nao_distribuido_unidades"], "0.00")

        centers = self.api.get(reverse("despesas:centros-list"), {"ano_fiscal": 2027})
        self.assertEqual(centers.status_code, 200, centers.data)
        center_rows = (
            centers.data["data"] if isinstance(centers.data, dict) else centers.data
        )
        incoming = next(
            item
            for item in center_rows[0]["saldos"]
            if item["id_natureza"] == self.custeio.pk
        )
        self.assertEqual(incoming["orcamento"], "100.00")
        self.assertEqual(incoming["gasto"], "0.00")
        self.assertEqual(incoming["saldo"], "100.00")
        self.assertEqual(incoming["nao_distribuido_unidades"], "100.00")

    def test_balance_endpoints_require_fiscal_year(self):
        response = self.api.get(reverse("despesas:unidades-list"))
        self.assertEqual(response.status_code, 400)

    def test_balance_endpoints_filter_by_minimum_balance(self):
        self.creditar(300)
        self.distribuir(self.A, 200)

        with CaptureQueriesContext(connection) as unit_queries:
            units = self.api.get(
                reverse("despesas:unidades-list"),
                {"ano_fiscal": 2026, "saldo_minimo": "150.00"},
            )
        self.assertEqual(units.status_code, 200, units.data)
        self.assertLessEqual(len(unit_queries), 10)
        unit_rows = units.data["data"] if isinstance(units.data, dict) else units.data
        self.assertEqual(
            [row["id_unidade_interna"] for row in unit_rows],
            [self.A.pk],
        )

        with CaptureQueriesContext(connection) as center_queries:
            centers = self.api.get(
                reverse("despesas:centros-list"),
                {"ano_fiscal": 2026, "saldo_minimo": "250.00"},
            )
        self.assertEqual(centers.status_code, 200, centers.data)
        self.assertLessEqual(len(center_queries), 10)
        center_rows = (
            centers.data["data"] if isinstance(centers.data, dict) else centers.data
        )
        self.assertEqual(
            [row["id_centro_interno"] for row in center_rows],
            [self.centro.pk],
        )

    def test_balance_list_query_count_does_not_scale_with_rows(self):
        self.creditar(300)
        self.distribuir(self.A, 200)
        unit_url = reverse("despesas:unidades-list")
        center_url = reverse("despesas:centros-list")
        params = {"ano_fiscal": 2026, "page_size": 100}

        with CaptureQueriesContext(connection) as unit_queries:
            unit_response = self.api.get(unit_url, params)
        self.assertEqual(unit_response.status_code, 200, unit_response.data)

        for index in range(12):
            self.nova_unidade(
                f"Filha {index}",
                f"11.03.{index:02}",
                pai=self.A,
            )

        with CaptureQueriesContext(connection) as expanded_unit_queries:
            expanded_units = self.api.get(unit_url, params)
        self.assertEqual(expanded_units.status_code, 200, expanded_units.data)
        self.assertEqual(len(expanded_units.data["data"]), 14)
        self.assertEqual(len(expanded_unit_queries), len(unit_queries))

        with CaptureQueriesContext(connection) as center_queries:
            center_response = self.api.get(center_url, params)
        self.assertEqual(center_response.status_code, 200, center_response.data)

        for index in range(12):
            Centro.objects.create(
                nome_centro=f"Centro {index}",
                sigla_centro=f"C{index:02}",
                cod_estruturado=f"{20 + index}",
            )

        with CaptureQueriesContext(connection) as expanded_center_queries:
            expanded_centers = self.api.get(center_url, params)
        self.assertEqual(expanded_centers.status_code, 200, expanded_centers.data)
        self.assertEqual(len(expanded_centers.data["data"]), 13)
        self.assertEqual(len(expanded_center_queries), len(center_queries))

    def test_create_empenho_ficticio_is_idempotent(self):
        url = reverse("despesas:empenhos-ficticio")
        payload = {
            "id_centro": self.centro.pk,
            "id_finalidade": self.bolsa2a.pk,
            "ano_fiscal": 2026,
        }

        first = self.api.post(url, payload, format="json")
        second = self.api.post(url, payload, format="json")

        self.assertEqual(first.status_code, 201, first.data)
        self.assertEqual(second.status_code, 200, second.data)
        self.assertEqual(first.data["id_empenho"], second.data["id_empenho"])
        self.assertTrue(first.data["is_ficticio"])
        self.assertEqual(
            first.data["numero_empenho_sie"],
            f"FAKE_{self.bolsa2a.pk:02d}_{self.centro.pk:02d}_2026",
        )
        self.assertIsNone(first.data["numero_empenho_siafi"])
        self.assertEqual(first.data["id_natureza"], self.bolsa2a.natureza_id)

    def test_empenho_list_uses_aggregates_without_per_row_queries(self):
        self.creditar(1000)
        empenho = self.novo_empenho("001", self.bolsa2a)
        services.reforcar_empenho(empenho, 300, self.usuario)
        services.registrar_despesa(
            empenho,
            None,
            self.bolsa2a,
            50,
            self.usuario,
        )
        vinculo = VinculoBolsa.objects.create(
            bolsista=self.bolsista(),
            unidade=self.A,
            finalidade=self.bolsa2a,
            valor_mensal=Decimal("200"),
            inicio=dt.date(2026, 1, 1),
            fim=dt.date(2026, 2, 1),
        )
        ParcelaBolsa.objects.create(
            vinculo=vinculo,
            competencia=dt.date(2026, 1, 1),
            valor=Decimal("400"),
            status=ParcelaBolsa.Status.ALOCADA,
            empenho_previsto=empenho,
        )
        for index in range(11):
            self.novo_empenho(f"{index + 2:03}", self.bolsa2a)
        inactive = self.novo_empenho("999", self.bolsa2a)
        inactive.ativo = False
        inactive.save(update_fields=["ativo"])

        with CaptureQueriesContext(connection) as queries:
            response = self.api.get(
                reverse("despesas:empenhos-list"),
                {"page_size": 100},
            )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertLessEqual(len(queries), 6)
        rows = (
            response.data["data"] if isinstance(response.data, dict) else response.data
        )
        self.assertNotIn(inactive.pk, {row["id_empenho"] for row in rows})
        empenho_row = next(row for row in rows if row["id_empenho"] == empenho.pk)
        self.assertEqual(empenho_row["saldo"], Decimal("250.00"))
        self.assertEqual(empenho_row["gasto"], Decimal("50.00"))
        self.assertEqual(empenho_row["a_complementar"], Decimal("150.00"))

    def test_invalid_operation_does_not_create_transaction(self):
        for operacao in ("not-supported", "debito_administrativo"):
            response = self.api.post(
                reverse("despesas:transacoes-list"),
                {"operacao": operacao},
                format="json",
            )
            self.assertEqual(response.status_code, 400)
        self.assertEqual(Transacao.objects.count(), 0)

    def test_create_transfer_between_units(self):
        self.creditar(300)
        self.distribuir(self.A, 200)
        response = self.api.post(
            reverse("despesas:transacoes-list"),
            {
                "operacao": "transferencia",
                "id_centro": self.centro.pk,
                "ano_fiscal": 2026,
                "id_natureza": self.custeio.pk,
                "id_unidade_origem": self.A.pk,
                "id_unidade_destino": self.B.pk,
                "montante": "75.00",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["operacao"], Transacao.Operacao.TRANSFERENCIA)
        self.assertEqual(len(response.data["lancamentos"]), 2)
        self.assertEqual(
            [row["tipo_movimento"] for row in response.data["lancamentos"]],
            ["Transferência voluntária", "Transferência voluntária"],
        )
        self.assertEqual(
            [row["montante"] for row in response.data["lancamentos"]],
            ["-75.00", "75.00"],
        )

    def test_create_involuntary_transfer_between_units(self):
        self.creditar(300)
        self.distribuir(self.A, 200)
        response = self.api.post(
            reverse("despesas:transacoes-list"),
            {
                "operacao": "transferencia",
                "id_centro": self.centro.pk,
                "ano_fiscal": 2026,
                "id_natureza": self.custeio.pk,
                "id_unidade_origem": self.A.pk,
                "id_unidade_destino": self.B.pk,
                "montante": "75.00",
                "involuntaria": True,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(
            [row["tipo_movimento"] for row in response.data["lancamentos"]],
            ["Transferência involuntária", "Transferência involuntária"],
        )

    def test_create_expense_with_unit_uses_payment(self):
        empenho = self.novo_empenho("001", self.bolsa2a)
        self.creditar(500)
        services.reforcar_empenho(empenho, 500, self.usuario)
        self.distribuir(self.A, 200)
        response = self.api.post(
            reverse("despesas:transacoes-list"),
            {
                "operacao": "despesa",
                "id_empenho": empenho.pk,
                "id_finalidade": self.bolsa2a.pk,
                "id_unidade": self.A.pk,
                "montante": "50.00",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["operacao"], Transacao.Operacao.DESPESA)
        self.assertEqual(response.data["lancamentos"][0]["tipo_movimento"], "Pagamento")

    def test_create_expense_without_unit(self):
        empenho = self.novo_empenho("001", self.bolsa2a)
        self.creditar(500)
        services.reforcar_empenho(empenho, 500, self.usuario)
        response = self.api.post(
            reverse("despesas:transacoes-list"),
            {
                "operacao": "despesa",
                "id_empenho": empenho.pk,
                "id_finalidade": self.bolsa2a.pk,
                "montante": "50.00",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(len(response.data["lancamentos"]), 1)
        self.assertEqual(response.data["lancamentos"][0]["tipo_movimento"], "Pagamento")
        self.assertIsNone(response.data["lancamentos"][0]["id_unidade"])

    def test_create_fake_expense_reinforces_and_reuses_empenho_atomically(self):
        self.creditar(100)
        url = reverse("despesas:transacoes-list")
        payload = {
            "operacao": "despesa",
            "usar_empenho_ficticio": True,
            "id_centro": self.centro.pk,
            "ano_fiscal": 2026,
            "id_finalidade": self.bolsa2a.pk,
            "montante": "25.00",
        }

        first = self.api.post(url, payload, format="json")
        second = self.api.post(url, payload, format="json")

        self.assertEqual(first.status_code, 201, first.data)
        self.assertEqual(second.status_code, 201, second.data)
        self.assertEqual(len(first.data["lancamentos"]), 2)
        self.assertEqual(
            [row["tipo_movimento"] for row in first.data["lancamentos"]],
            ["Reforço", "Pagamento"],
        )
        self.assertEqual(
            [row["montante"] for row in first.data["lancamentos"]],
            ["25.00", "-25.00"],
        )
        empenho_id = first.data["lancamentos"][0]["id_empenho"]
        self.assertEqual(second.data["lancamentos"][0]["id_empenho"], empenho_id)
        self.assertEqual(
            Empenho.objects.filter(
                centro=self.centro,
                finalidade=self.bolsa2a,
                ano_fiscal=2026,
                is_ficticio=True,
            ).count(),
            1,
        )
        self.assertEqual(Empenho.objects.get(pk=empenho_id).saldo, Decimal("0.00"))

    def test_expense_for_existing_fake_empenho_reinforces_without_prior_balance(self):
        empenho, _ = services.obter_ou_criar_empenho_ficticio(
            self.centro, self.bolsa2a, 2026
        )
        self.creditar(100)
        self.assertEqual(empenho.saldo, Decimal("0.00"))

        response = self.api.post(
            reverse("despesas:transacoes-list"),
            {
                "operacao": "despesa",
                "id_empenho": empenho.pk,
                "id_finalidade": self.bolsa2a.pk,
                "montante": "25.00",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(
            [row["tipo_movimento"] for row in response.data["lancamentos"]],
            ["Reforço", "Pagamento"],
        )
        self.assertEqual(
            [row["montante"] for row in response.data["lancamentos"]],
            ["25.00", "-25.00"],
        )
        self.assertEqual(empenho.saldo, Decimal("0.00"))

    def test_fake_expense_with_insufficient_funds_rolls_back_fake_empenho(self):
        self.creditar(10)
        transaction_count = Transacao.objects.count()
        lancamento_count = Lancamento.objects.count()
        response = self.api.post(
            reverse("despesas:transacoes-list"),
            {
                "operacao": "despesa",
                "usar_empenho_ficticio": True,
                "id_centro": self.centro.pk,
                "ano_fiscal": 2026,
                "id_finalidade": self.bolsa2a.pk,
                "montante": "11.00",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.assertFalse(Empenho.objects.filter(is_ficticio=True).exists())
        self.assertEqual(Transacao.objects.count(), transaction_count)
        self.assertEqual(Lancamento.objects.count(), lancamento_count)

    def test_valid_expense_rejects_amount_over_empenho_balance(self):
        empenho = self.novo_empenho("001", self.bolsa2a)
        self.creditar(100)
        services.reforcar_empenho(empenho, 10, self.usuario)
        transaction_count = Transacao.objects.count()

        response = self.api.post(
            reverse("despesas:transacoes-list"),
            {
                "operacao": "despesa",
                "id_empenho": empenho.pk,
                "id_finalidade": self.bolsa2a.pk,
                "montante": "11.00",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(Transacao.objects.count(), transaction_count)
        self.assertEqual(empenho.saldo, Decimal("10.00"))

    def test_create_empenho_annulment(self):
        empenho = self.novo_empenho("001", self.bolsa2a)
        self.creditar(500)
        services.reforcar_empenho(empenho, 500, self.usuario)
        response = self.api.post(
            reverse("despesas:transacoes-list"),
            {
                "operacao": "anulacao",
                "id_empenho": empenho.pk,
                "montante": "125.00",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["operacao"], Transacao.Operacao.ANULACAO)
        self.assertEqual(response.data["lancamentos"][0]["tipo_movimento"], "Anulação")
        self.assertEqual(response.data["lancamentos"][0]["montante"], "-125.00")

    def test_correcting_an_expense_creates_a_new_transaction(self):
        empenho = self.novo_empenho("001", self.bolsa2a)
        self.creditar(500)
        services.reforcar_empenho(empenho, 500, self.usuario)
        original = services.registrar_despesa(
            empenho, None, self.bolsa2a, 100, self.usuario
        )

        response = self.api.post(
            f"/despesas/transacoes/{original.pk}/corrigir/",
            {
                "justificativa": "Ajuste do valor",
                "linhas": [
                    {
                        "tipo": "pagamento",
                        "centro": self.centro.pk,
                        "ano_fiscal": 2026,
                        "natureza": self.custeio.pk,
                        "montante": "-90.00",
                        "empenho": empenho.pk,
                        "finalidade": self.bolsa2a.pk,
                    }
                ],
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["id_transacao_corrigida"], original.pk)
        self.assertEqual(len(response.data["lancamentos"]), 2)
        original.refresh_from_db()
        self.assertEqual(
            original.correcoes.get().lancamentos_vigentes().get().montante,
            Decimal("-90.00"),
        )

    def test_correcting_fake_expense_updates_reinforcement_and_payment_lines(self):
        self.creditar(500)
        empenho, _ = services.obter_ou_criar_empenho_ficticio(
            self.centro, self.bolsa2a, 2026
        )
        original = services.registrar_despesa(
            empenho,
            None,
            self.bolsa2a,
            25,
            self.usuario,
            estimada=True,
        )
        response = self.api.post(
            f"/despesas/transacoes/{original.pk}/corrigir/",
            {
                "estimada": False,
                "linhas": [
                    {
                        "tipo": "reforco_empenho",
                        "centro": self.centro.pk,
                        "ano_fiscal": 2026,
                        "natureza": self.custeio.pk,
                        "montante": "30.00",
                        "empenho": empenho.pk,
                    },
                    {
                        "tipo": "pagamento",
                        "centro": self.centro.pk,
                        "ano_fiscal": 2026,
                        "natureza": self.custeio.pk,
                        "montante": "-30.00",
                        "empenho": empenho.pk,
                        "finalidade": self.bolsa2a.pk,
                    },
                ],
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertFalse(response.data["estimada"])
        correction_lines = [
            line
            for line in response.data["lancamentos"]
            if line["id_lancamento_estornado"] is None
        ]
        self.assertEqual(
            [line["codigo_tipo_movimento"] for line in correction_lines],
            ["reforco_empenho", "pagamento"],
        )
        self.assertEqual(
            [line["montante"] for line in correction_lines],
            ["30.00", "-30.00"],
        )

    def test_pending_filter_returns_only_latest_estimated_expenses(self):
        empenho = self.novo_empenho("001", self.bolsa2a)
        self.creditar(500)
        services.reforcar_empenho(empenho, 500, self.usuario)
        still_pending = services.registrar_despesa(
            empenho, None, self.bolsa2a, 100, self.usuario, estimada=True
        )
        current_pending = services.corrigir_transacao(
            still_pending, self.usuario, estimada=True
        )
        finalized = services.registrar_despesa(
            empenho, None, self.bolsa2a, 50, self.usuario, estimada=True
        )
        services.corrigir_transacao(finalized, self.usuario, estimada=False)

        response = self.api.get(
            reverse("despesas:transacoes-list"),
            {"pendente": "true"},
        )

        self.assertEqual(response.status_code, 200, response.data)
        rows = response.data["data"]
        self.assertEqual([row["id_transacao"] for row in rows], [current_pending.pk])
        active_lines = [
            line
            for line in rows[0]["lancamentos"]
            if line["id_lancamento_estornado"] is None
        ]
        self.assertEqual(
            [line["codigo_tipo_movimento"] for line in active_lines],
            ["pagamento"],
        )

    def test_create_vinculo_generate_allocate_and_cancel_parcela(self):
        bolsista = self.bolsista()
        response = self.api.post(
            reverse("despesas:vinculos-bolsa-list"),
            {
                "id_bolsista": bolsista.pk,
                "id_unidade": self.A.pk,
                "id_finalidade": self.bolsa2a.pk,
                "valor_mensal": "100.00",
                "inicio": "2026-07-14",
                "fim": "2026-08-31",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        vinculo = VinculoBolsa.objects.get(pk=response.data["id_vinculo_bolsa"])
        parcelas = list(vinculo.parcelas.order_by("competencia"))
        self.assertEqual(
            [parcela.competencia for parcela in parcelas],
            [dt.date(2026, 7, 1), dt.date(2026, 8, 1)],
        )
        self.assertEqual(
            [parcela.valor for parcela in parcelas],
            [Decimal("58.06"), Decimal("100.00")],
        )
        generated = self.api.post(
            reverse(
                "despesas:vinculos-bolsa-gerar-parcelas",
                args=[vinculo.pk],
            ),
            {},
            format="json",
        )
        self.assertEqual(generated.status_code, 200, generated.data)
        self.assertEqual(generated.data, [])
        repeated = self.api.post(
            reverse("despesas:vinculos-bolsa-gerar-parcelas", args=[vinculo.pk]),
            {},
            format="json",
        )
        self.assertEqual(repeated.status_code, 200)
        self.assertEqual(repeated.data, [])

        self.creditar(200)
        self.distribuir(self.A, 200)
        parcela_id = parcelas[0].pk
        allocated = self.api.post(
            reverse("despesas:parcelas-bolsa-alocar", args=[parcela_id]),
            {},
            format="json",
        )
        self.assertEqual(allocated.status_code, 200, allocated.data)
        self.assertEqual(allocated.data["status"], ParcelaBolsa.Status.ALOCADA)
        cancelled = self.api.post(
            reverse("despesas:parcelas-bolsa-cancelar", args=[parcela_id]),
            {},
            format="json",
        )
        self.assertEqual(cancelled.status_code, 200, cancelled.data)
        self.assertEqual(cancelled.data["status"], ParcelaBolsa.Status.CANCELADA)

    def test_create_vinculo_prorates_and_auto_allocates_with_available_balance(self):
        self.creditar(400)
        self.distribuir(self.A, 400)
        bolsista = self.bolsista()
        response = self.api.post(
            reverse("despesas:vinculos-bolsa-list"),
            {
                "id_bolsista": bolsista.pk,
                "id_unidade": self.A.pk,
                "id_finalidade": self.bolsa2a.pk,
                "valor_mensal": "700.00",
                "inicio": "2026-07-16",
                "fim": "2026-09-15",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        vinculo = VinculoBolsa.objects.get(pk=response.data["id_vinculo_bolsa"])
        parcelas = list(vinculo.parcelas.order_by("competencia"))
        self.assertEqual(
            [parcela.valor for parcela in parcelas],
            [Decimal("361.29"), Decimal("700.00"), Decimal("350.00")],
        )
        self.assertEqual(
            [parcela.status for parcela in parcelas],
            [
                ParcelaBolsa.Status.ALOCADA,
                ParcelaBolsa.Status.PREVISTA,
                ParcelaBolsa.Status.PREVISTA,
            ],
        )
        self.assertEqual(
            saldos.alocado_unidade(self.A, 2026, self.custeio),
            Decimal("361.29"),
        )
        self.assertEqual(
            saldos.disponivel_unidade(self.A, 2026, self.custeio),
            Decimal("38.71"),
        )

    def test_invalid_vinculo_is_rejected_without_database_error(self):
        bolsista = self.bolsista()
        response = self.api.post(
            reverse("despesas:vinculos-bolsa-list"),
            {
                "bolsista": bolsista.pk,
                "unidade": self.A.pk,
                "finalidade": self.bolsa2a.pk,
                "valor_mensal": "0.00",
                "inicio": "2026-08-01",
                "fim": "2026-07-01",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(VinculoBolsa.objects.count(), 0)

    def test_create_and_pay_siafi_list_through_api(self):
        bolsista = self.bolsista()
        vinculo = VinculoBolsa.objects.create(
            bolsista=bolsista,
            unidade=self.A,
            finalidade=self.bolsa2a,
            valor_mensal=Decimal("100"),
            inicio=dt.date(2026, 7, 1),
            fim=dt.date(2026, 7, 31),
        )
        parcela = services.gerar_parcelas(vinculo)[0]
        empenho = self.novo_empenho("001", self.bolsa2a)
        empenho_adicional = self.novo_empenho("002", self.bolsa2a)
        self.creditar(200)
        services.reforcar_empenho(empenho, 60, self.usuario)
        services.reforcar_empenho(empenho_adicional, 40, self.usuario)
        self.distribuir(self.A, 100)
        services.alocar_parcela(parcela, empenho)

        created = self.api.post(
            reverse("despesas:listas-siafi-list"),
            {"centro": self.centro.pk, "competencia": "2026-07-21"},
            format="json",
        )
        self.assertEqual(created.status_code, 201, created.data)
        lista_id = created.data["id_lista_siafi"]
        self.assertEqual(created.data["competencia"], "2026-07-01")

        included = self.api.post(
            reverse("despesas:listas-siafi-incluir-parcelas", args=[lista_id]),
            {"parcelas": [parcela.pk]},
            format="json",
        )
        self.assertEqual(included.status_code, 201, included.data)
        self.assertEqual(len(included.data["parcelas"]), 1)
        self.assertEqual(included.data["total"], "100.00")

        paid = self.api.post(
            reverse("despesas:listas-siafi-pagar", args=[lista_id]),
            {
                "numero_siafi": "2026LS000123",
                "divisoes": [
                    {
                        "parcela": included.data["parcelas"][0]["id_parcela_bolsa"],
                        "partes": [
                            {"empenho": empenho.pk, "valor": "60.00"},
                            {"empenho": empenho_adicional.pk, "valor": "40.00"},
                        ],
                    }
                ],
            },
            format="json",
        )
        self.assertEqual(paid.status_code, 201, paid.data)
        self.assertEqual(paid.data["operacao"], Transacao.Operacao.LISTA_SIAFI)
        lista = ListaSIAFI.objects.get(pk=lista_id)
        self.assertEqual(lista.status, ListaSIAFI.Status.PAGA)
        self.assertEqual(empenho.saldo, Decimal("0"))
        self.assertEqual(empenho_adicional.saldo, Decimal("0"))
        parcela.refresh_from_db()
        self.assertEqual(parcela.status, ParcelaBolsa.Status.PAGA)

    def test_removing_draft_list_item_does_not_cancel_allocation(self):
        bolsista = self.bolsista()
        vinculo = VinculoBolsa.objects.create(
            bolsista=bolsista,
            unidade=self.A,
            finalidade=self.bolsa2a,
            valor_mensal=Decimal("100"),
            inicio=dt.date(2026, 7, 1),
            fim=dt.date(2026, 7, 31),
        )
        parcela = services.gerar_parcelas(vinculo)[0]
        self.creditar(100)
        self.distribuir(self.A, 100)
        services.alocar_parcela(parcela)

        lista_response = self.api.post(
            reverse("despesas:listas-siafi-list"),
            {"centro": self.centro.pk, "competencia": "2026-07-01"},
            format="json",
        )
        self.assertEqual(lista_response.status_code, 201, lista_response.data)
        lista_id = lista_response.data["id_lista_siafi"]
        included = self.api.post(
            reverse("despesas:listas-siafi-incluir-parcelas", args=[lista_id]),
            {"parcelas": [parcela.pk]},
            format="json",
        )
        self.assertEqual(included.status_code, 201, included.data)
        parcela_id = included.data["parcelas"][0]["id_parcela_bolsa"]

        removed = self.api.delete(
            reverse(
                "despesas:listas-siafi-remover-parcela",
                args=[lista_id, parcela_id],
            )
        )
        self.assertEqual(removed.status_code, 204)
        parcela.refresh_from_db()
        self.assertEqual(parcela.status, ParcelaBolsa.Status.ALOCADA)
        self.assertIsNone(parcela.lista_id)

    def test_exercise_pending_close_and_reopen_endpoints(self):
        self.usuario.is_superuser = True
        self.usuario.save(update_fields=["is_superuser"])
        self.creditar(100)
        pending_url = reverse("despesas:exercicios-pendencias")
        query = {"centro": self.centro.pk, "ano_fiscal": 2026}
        response = self.api.get(pending_url, query)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(response.data["ok"])
        self.assertEqual(response.data["status"], "aberto")

        closed = self.api.post(
            reverse("despesas:exercicios-fechar"),
            {
                "centro": self.centro.pk,
                "ano_fiscal": 2026,
                "destinos": [
                    {
                        "acao": "devolver",
                        "montante": "100.00",
                        "natureza": self.custeio.pk,
                    }
                ],
            },
            format="json",
        )
        self.assertEqual(closed.status_code, 201, closed.data)
        self.assertEqual(closed.data["operacao"], Transacao.Operacao.FECHAMENTO)

        response = self.api.get(pending_url, query)
        self.assertEqual(response.data["status"], "fechado")
        self.assertTrue(response.data["ok"])

        reopened = self.api.post(
            reverse("despesas:exercicios-reabrir"),
            {
                "centro": self.centro.pk,
                "ano_fiscal": 2026,
                "justificativa": "Reabertura para corrigir o fechamento",
            },
            format="json",
        )
        self.assertEqual(reopened.status_code, 201, reopened.data)
        self.assertEqual(reopened.data["operacao"], Transacao.Operacao.REABERTURA)
        response = self.api.get(pending_url, query)
        self.assertEqual(response.data["status"], "aberto")

    def test_regular_user_cannot_close_or_reopen_exercise(self):
        close = self.api.post(
            reverse("despesas:exercicios-fechar"),
            {},
            format="json",
        )
        reopen = self.api.post(
            reverse("despesas:exercicios-reabrir"),
            {},
            format="json",
        )

        self.assertEqual(close.status_code, 403)
        self.assertEqual(reopen.status_code, 403)
