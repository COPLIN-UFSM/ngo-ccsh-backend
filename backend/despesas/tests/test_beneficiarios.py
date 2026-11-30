import datetime as dt
from decimal import Decimal
from unittest.mock import patch

from django.urls import reverse
from rest_framework.test import APIClient

from despesas import services
from despesas.models import ListaSIAFI, ParcelaBolsa, VinculoBolsa
from despesas.tests.helpers import BaseRazao


class BeneficiarioApiTests(BaseRazao):
    def setUp(self):
        super().setUp()
        self.api = APIClient()
        self.api.force_authenticate(user=self.usuario)
        self.beneficiario = self.bolsista()
        self.empenho_2026 = self.novo_empenho("001", self.bolsa2a, ano=2026)
        self.creditar(500, ano=2026)
        services.reforcar_empenho(self.empenho_2026, 300, self.usuario)
        self.distribuir(self.A, 300, ano=2026)

        services.registrar_despesa(
            self.empenho_2026,
            self.A,
            self.passagens,
            30,
            self.usuario,
            beneficiario=self.beneficiario,
            documentos=[(self.nota_fiscal, "NF-30")],
        )

        self.vinculo = VinculoBolsa.objects.create(
            bolsista=self.beneficiario,
            unidade=self.A,
            finalidade=self.bolsa2a,
            valor_mensal=Decimal("100.00"),
            inicio=dt.date(2026, 11, 1),
            fim=dt.date(2027, 1, 1),
        )
        services.gerar_parcelas(self.vinculo)
        self.parcela_paga = self.vinculo.parcelas.get(competencia=dt.date(2026, 11, 1))
        self.parcela_prevista_futura = self.vinculo.parcelas.get(
            competencia=dt.date(2027, 1, 1)
        )

        with patch(
            "despesas.services.timezone.localdate",
            return_value=dt.date(2026, 11, 1),
        ):
            services.editar_alocacao_parcela(
                self.parcela_paga,
                empenho_previsto=self.empenho_2026,
            )
        lista = services.criar_lista(self.centro, dt.date(2026, 11, 1))
        services.incluir_parcelas(lista, [self.parcela_paga])
        services.pagar_lista(lista, self.usuario, "SIAFI-2026-11")

        self.creditar(200, ano=2027)
        self.distribuir(self.A, 100, ano=2027)
        self.empenho_2027 = self.novo_empenho("002", self.bolsa2a, ano=2027)
        services.alocar_parcela(
            self.parcela_prevista_futura, empenho_previsto=self.empenho_2027
        )

    def test_list_separates_allocated_and_paid_sources(self):
        response = self.api.get(
            reverse("despesas:beneficiarios-list"),
            {"centro": self.centro.pk, "ano_fiscal": 2026},
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["count"], 1)
        row = response.data["data"][0]
        self.assertEqual(row["id_beneficiario"], self.beneficiario.pk)
        self.assertEqual(row["ano_fiscal"], 2026)
        self.assertEqual(row["reservado"], "100.00")
        self.assertEqual(row["pago"], "130.00")
        self.assertEqual(set(row["tipos_beneficio"]), {"bolsa", "despesa"})
        self.assertEqual(
            {purpose["finalidade"] for purpose in row["finalidades"]},
            {"Bolsa 2A", "Passagens"},
        )

    def test_future_internal_reservation_is_not_empenho_or_payment(self):
        response = self.api.get(
            reverse("despesas:beneficiarios-list"),
            {"centro": self.centro.pk, "ano_fiscal": 2027},
        )

        self.assertEqual(response.status_code, 200, response.data)
        row = response.data["data"][0]
        self.assertEqual(row["reservado"], "3.23")
        self.assertEqual(row["pago"], "0.00")

        timeline = self.api.get(
            reverse(
                "despesas:beneficiarios-timeline",
                args=[self.beneficiario.pk],
            ),
            {"centro": self.centro.pk, "ano_fiscal": 2027},
        )
        self.assertEqual(timeline.status_code, 200, timeline.data)
        reservation = next(
            event
            for event in timeline.data["data"]
            if event["id_parcela_bolsa"] == self.parcela_prevista_futura.pk
        )
        self.assertEqual(reservation["status"], ParcelaBolsa.Status.ALOCADA)
        self.assertEqual(reservation["valor"], "3.23")
        self.assertEqual(reservation["id_transacao"], None)
        self.assertNotIn("empenho_previsto", reservation)

    def test_future_allocation_can_be_edited_and_is_reflected_in_timeline(self):
        url = reverse(
            "despesas:parcelas-bolsa-editar-alocacao",
            args=[self.parcela_prevista_futura.pk],
        )
        with patch(
            "despesas.services.timezone.localdate",
            return_value=dt.date(2026, 12, 1),
        ):
            insufficient = self.api.patch(
                url,
                {"valor": "120.00"},
                format="json",
            )
            self.assertEqual(insufficient.status_code, 400, insufficient.data)
            self.parcela_prevista_futura.refresh_from_db()
            self.assertEqual(self.parcela_prevista_futura.valor, Decimal("3.23"))

            updated = self.api.patch(
                url,
                {"valor": "80.00", "empenho_previsto": None},
                format="json",
            )
        self.assertEqual(updated.status_code, 200, updated.data)
        self.assertEqual(updated.data["valor"], "80.00")
        self.assertIsNone(updated.data["empenho_previsto"])

        timeline = self.api.get(
            reverse(
                "despesas:beneficiarios-timeline",
                args=[self.beneficiario.pk],
            ),
            {"centro": self.centro.pk, "ano_fiscal": 2027},
        )
        self.assertEqual(timeline.status_code, 200, timeline.data)
        reservation = next(
            event
            for event in timeline.data["data"]
            if event["id_parcela_bolsa"] == self.parcela_prevista_futura.pk
        )
        self.assertEqual(reservation["valor"], "80.00")

        summary = self.api.get(
            reverse("despesas:beneficiarios-list"),
            {"centro": self.centro.pk, "ano_fiscal": 2027},
        )
        self.assertEqual(summary.status_code, 200, summary.data)
        self.assertEqual(summary.data["data"][0]["reservado"], "80.00")

    def test_future_allocation_edit_rejects_paid_and_past_parcels(self):
        paid_url = reverse(
            "despesas:parcelas-bolsa-editar-alocacao",
            args=[self.parcela_paga.pk],
        )
        future_url = reverse(
            "despesas:parcelas-bolsa-editar-alocacao",
            args=[self.parcela_prevista_futura.pk],
        )
        with patch(
            "despesas.services.timezone.localdate",
            return_value=dt.date(2026, 12, 1),
        ):
            paid = self.api.patch(paid_url, {"valor": "80.00"}, format="json")
        self.assertEqual(paid.status_code, 400, paid.data)

        with patch(
            "despesas.services.timezone.localdate",
            return_value=dt.date(2027, 2, 1),
        ):
            past = self.api.patch(future_url, {"valor": "80.00"}, format="json")
        self.assertEqual(past.status_code, 400, past.data)

    def test_future_allocation_edit_rejects_invalid_empenho_and_siafi_draft(self):
        url = reverse(
            "despesas:parcelas-bolsa-editar-alocacao",
            args=[self.parcela_prevista_futura.pk],
        )
        with patch(
            "despesas.services.timezone.localdate",
            return_value=dt.date(2026, 12, 1),
        ):
            wrong_empenho = self.api.patch(
                url,
                {"empenho_previsto": self.empenho_2026.pk},
                format="json",
            )
        self.assertEqual(wrong_empenho.status_code, 400, wrong_empenho.data)

        lista = services.criar_lista(self.centro, dt.date(2027, 1, 1))
        services.incluir_parcelas(lista, [self.parcela_prevista_futura])
        with patch(
            "despesas.services.timezone.localdate",
            return_value=dt.date(2026, 12, 1),
        ):
            listed = self.api.patch(
                url,
                {"valor": "80.00"},
                format="json",
            )
        self.assertEqual(listed.status_code, 400, listed.data)

    def test_timeline_keeps_paid_bolsa_and_non_bolsa_expense_distinct(self):
        response = self.api.get(
            reverse(
                "despesas:beneficiarios-timeline",
                args=[self.beneficiario.pk],
            ),
            {"centro": self.centro.pk, "ano_fiscal": 2026},
        )

        self.assertEqual(response.status_code, 200, response.data)
        events = response.data["data"]
        paid_parcel = next(
            event
            for event in events
            if event["id_parcela_bolsa"] == self.parcela_paga.pk
        )
        non_bolsa = next(event for event in events if event["fonte"] == "despesa")
        self.assertEqual(paid_parcel["status"], ParcelaBolsa.Status.PAGA)
        self.assertEqual(paid_parcel["id_lista_siafi"], ListaSIAFI.objects.get().pk)
        self.assertIsNotNone(paid_parcel["id_transacao"])
        self.assertEqual(non_bolsa["valor"], "30.00")
        self.assertEqual(non_bolsa["status"], "paga")
        self.assertNotEqual(paid_parcel["id_evento"], non_bolsa["id_evento"])

    def test_list_requires_fiscal_year(self):
        response = self.api.get(reverse("despesas:beneficiarios-list"))

        self.assertEqual(response.status_code, 400)

    def test_search_ordering_and_pagination(self):
        outra_pessoa = self.bolsista(nome="Carlos", cpf="2")
        services.registrar_despesa(
            self.empenho_2026,
            self.A,
            self.passagens,
            20,
            self.usuario,
            beneficiario=outra_pessoa,
            documentos=[(self.nota_fiscal, "NF-20")],
        )

        response = self.api.get(
            reverse("despesas:beneficiarios-list"),
            {
                "centro": self.centro.pk,
                "ano_fiscal": 2026,
                "ordering": "-pago",
                "page_size": 1,
            },
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["count"], 2)
        self.assertEqual(
            response.data["data"][0]["id_beneficiario"], self.beneficiario.pk
        )
        self.assertIsNotNone(response.data["next"])

        searched = self.api.get(
            reverse("despesas:beneficiarios-list"),
            {"centro": self.centro.pk, "ano_fiscal": 2026, "search": "Bia"},
        )
        self.assertEqual(searched.status_code, 200, searched.data)
        self.assertEqual(searched.data["count"], 1)
        self.assertEqual(
            searched.data["data"][0]["id_beneficiario"], self.beneficiario.pk
        )

    def test_estimated_expense_correction_updates_one_stable_timeline_event(self):
        estimated = services.registrar_despesa(
            self.empenho_2026,
            self.A,
            self.passagens,
            20,
            self.usuario,
            beneficiario=self.beneficiario,
            estimada=True,
        )
        url = reverse(
            "despesas:beneficiarios-timeline",
            args=[self.beneficiario.pk],
        )
        params = {"centro": self.centro.pk, "ano_fiscal": 2026}
        estimated_timeline = self.api.get(url, params)
        self.assertEqual(estimated_timeline.status_code, 200, estimated_timeline.data)
        estimated_event = next(
            event
            for event in estimated_timeline.data["data"]
            if event["id_transacao_origem"] == estimated.pk
        )
        self.assertEqual(estimated_event["status"], "estimada")

        correction = services.corrigir_transacao(
            estimated,
            self.usuario,
            linhas=[
                line.com(montante=Decimal("-10.00"))
                for line in services.linhas_vigentes(estimated)
            ],
            documentos=[(self.nota_fiscal, "NF-10")],
            estimada=False,
        )
        corrected_timeline = self.api.get(url, params)
        self.assertEqual(corrected_timeline.status_code, 200, corrected_timeline.data)
        corrected_events = [
            event
            for event in corrected_timeline.data["data"]
            if event["id_transacao_origem"] == estimated.pk
        ]
        self.assertEqual(len(corrected_events), 1)
        self.assertEqual(corrected_events[0]["id_evento"], f"despesa:{estimated.pk}")
        self.assertEqual(corrected_events[0]["id_transacao"], correction.pk)
        self.assertEqual(corrected_events[0]["status"], "paga")
        self.assertEqual(corrected_events[0]["valor"], "10.00")

        summary = self.api.get(
            reverse("despesas:beneficiarios-list"),
            {"centro": self.centro.pk, "ano_fiscal": 2026},
        )
        self.assertEqual(summary.data["data"][0]["pago"], "140.00")
