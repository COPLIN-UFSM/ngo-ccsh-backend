from django.test import TestCase

from entidades.managers import SIESynchronizationConflict
from entidades.models import (
    Centro,
    CentroSIE,
    Email,
    EmailSIE,
    Pessoa,
    PessoaSIE,
    SituacaoUnidade,
    Telefone,
    TelefoneSIE,
    TipoUnidade,
    Unidade,
    UnidadeSIE,
)


class ResolveFromSIETestCase(TestCase):
    def setUp(self):
        self.centro_sie = CentroSIE.objects.create(
            nome_centro="Centro X", sigla_centro="CX", cod_estruturado="CX01"
        )

    def test_get_importa_do_sie(self):
        centro = Centro.objects.get(sigla_centro="CX")
        self.assertEqual(centro.centro_sie, self.centro_sie)

    def test_filter_importa_do_sie(self):
        self.assertTrue(Centro.objects.filter(cod_estruturado="CX01").exists())
        self.assertEqual(Centro.objects.count(), 1)

    def test_lookup_com_sufixo(self):
        self.assertEqual(
            Centro.objects.filter(nome_centro__icontains="entro").count(), 1
        )

    def test_get_or_create_nao_duplica(self):
        centro, created = Centro.objects.get_or_create(
            sigla_centro="CX",
            defaults={"nome_centro": "x", "cod_estruturado": "outro"},
        )
        self.assertFalse(created)
        self.assertEqual(centro.centro_sie, self.centro_sie)

    def test_filtro_por_vinculo_sie(self):
        self.assertTrue(Centro.objects.filter(centro_sie=self.centro_sie).exists())

    def test_nao_duplica_quando_ja_existe(self):
        Centro.objects.get(sigla_centro="CX")
        Centro.objects.filter(sigla_centro="CX").first()
        self.assertEqual(Centro.objects.count(), 1)

    def test_synchronize_links_internal_center_and_refreshes_sie_fields(self):
        centro = Centro.objects.create(
            nome_centro="Nome antigo",
            sigla_centro="CX-ANTIGO",
            cod_estruturado="CX01",
        )
        centro_id = centro.pk

        counts = Centro.objects.synchronize_sie_records()
        centro.refresh_from_db()

        self.assertEqual(counts["linked"], 1)
        self.assertEqual(centro.pk, centro_id)
        self.assertEqual(centro.centro_sie_id, self.centro_sie.pk)
        self.assertEqual(centro.nome_centro, self.centro_sie.nome_centro)
        self.assertEqual(centro.sigla_centro, self.centro_sie.sigla_centro)

    def test_synchronize_records_is_idempotent(self):
        first = Centro.objects.synchronize_sie_records()
        second = Centro.objects.synchronize_sie_records()

        self.assertEqual(first["created"], 1)
        self.assertEqual(second["unchanged"], 1)
        self.assertEqual(Centro.objects.count(), 1)

    def test_synchronize_links_person_by_cpf_and_refreshes_sie_fields(self):
        pessoa_sie = PessoaSIE.objects.create(
            nome_pessoa="Nome SIE",
            cpf="1234",
            rg="4567",
        )
        pessoa = Pessoa.objects.create(
            nome_pessoa="Nome interno",
            cpf="1234",
            rg="8910",
        )
        pessoa_id = pessoa.pk

        counts = Pessoa.objects.synchronize_sie_records()
        pessoa.refresh_from_db()

        self.assertEqual(counts["linked"], 1)
        self.assertEqual(pessoa.pk, pessoa_id)
        self.assertEqual(pessoa.pessoa_sie_id, pessoa_sie.pk)
        self.assertEqual(pessoa.nome_pessoa, pessoa_sie.nome_pessoa)
        self.assertEqual(pessoa.rg, pessoa_sie.rg)

    def test_unresolved_person_unique_value_conflict_is_reported(self):
        pessoa_sie = PessoaSIE.objects.create(
            nome_pessoa="Ana",
            cpf="1234",
            rg="4567",
        )
        Pessoa.objects.create(nome_pessoa="Pessoa interna", cpf="1234", rg="8910")
        Pessoa.objects.create(nome_pessoa="Outra pessoa", cpf="9999", rg="4567")

        with self.assertRaises(SIESynchronizationConflict):
            Pessoa.objects.synchronize_sie_records()

        self.assertFalse(Pessoa._base_manager.filter(pessoa_sie=pessoa_sie).exists())

    def test_unidade_sie_center_reference_uses_sie_identity(self):
        centro_sie = CentroSIE.objects.create(
            id_centro_sie=7001,
            nome_centro="Centro SIE",
            sigla_centro="SIE-C",
            cod_estruturado="SIE-C",
        )
        centro = Centro.objects.create(
            id_centro_interno=8001,
            centro_sie=centro_sie,
            nome_centro="Centro SIE",
            sigla_centro="SIE-C",
            cod_estruturado="SIE-C",
        )
        tipo_unidade = TipoUnidade.objects.create(tipo_unidade="Departamento")
        situacao_unidade = SituacaoUnidade.objects.create(situacao_unidade="Formal")
        unidade_sie = UnidadeSIE.objects.create(
            nome_unidade="Unidade SIE",
            cod_estruturado="SIE-C.01",
            centro_id=centro_sie.pk,
            tipo_unidade=tipo_unidade,
            situacao_unidade=situacao_unidade,
        )

        self.assertEqual(unidade_sie.centro.pk, centro.pk)

        counts = Unidade.objects.synchronize_sie_records()
        unidade = Unidade.objects.get(unidade_sie=unidade_sie)

        self.assertEqual(counts["created"], 1)
        self.assertEqual(unidade.centro_id, centro.pk)

    def test_inexistente_continua_inexistente(self):
        with self.assertRaises(Centro.DoesNotExist):
            Centro.objects.get(sigla_centro="NADA")
        self.assertFalse(Centro.objects.filter(sigla_centro="NADA").exists())

    def test_pessoa_filter_por_cpf(self):
        PessoaSIE.objects.create(nome_pessoa="Ana", cpf="123", rg="456")
        self.assertEqual(Pessoa.objects.filter(cpf="123").count(), 1)

    def test_importa_contatos_ao_importar_pessoa(self):
        pessoa_sie = PessoaSIE.objects.create(nome_pessoa="Ana", cpf="1234", rg="4567")
        EmailSIE.objects.create(
            pessoa_sie=pessoa_sie,
            email="ana@example.com",
        )
        TelefoneSIE.objects.create(
            pessoa_sie=pessoa_sie,
            telefone="5551999999999",
        )

        pessoa = Pessoa.objects.get(cpf="1234")

        self.assertEqual(
            list(pessoa.email_set.values_list("email", flat=True)),
            ["ana@example.com"],
        )
        self.assertEqual(
            list(pessoa.telefone_set.values_list("telefone", flat=True)),
            ["5551999999999"],
        )

    def test_nao_duplica_contatos_ao_repetir_importacao(self):
        pessoa_sie = PessoaSIE.objects.create(nome_pessoa="Ana", cpf="1234", rg="4567")
        EmailSIE.objects.create(
            pessoa_sie=pessoa_sie,
            email="ana@example.com",
        )
        TelefoneSIE.objects.create(
            pessoa_sie=pessoa_sie,
            telefone="5551999999999",
        )

        Pessoa.objects.get(cpf="1234")
        Pessoa.objects.get(cpf="1234")

        self.assertEqual(Email.objects.filter(email="ana@example.com").count(), 1)
        self.assertEqual(Telefone.objects.filter(telefone="5551999999999").count(), 1)

    def test_nao_reatribui_email_existente_a_outra_pessoa(self):
        outra_pessoa = Pessoa.objects.create(nome_pessoa="Bruna", cpf="7654", rg="3210")
        Email.objects.create(pessoa=outra_pessoa, email="shared@example.com")
        pessoa_sie = PessoaSIE.objects.create(nome_pessoa="Ana", cpf="1234", rg="4567")
        EmailSIE.objects.create(
            pessoa_sie=pessoa_sie,
            email="shared@example.com",
        )

        with self.assertLogs("entidades.managers", level="WARNING"):
            imported_person = Pessoa.objects.get(cpf="1234")

        self.assertFalse(imported_person.email_set.exists())
        self.assertEqual(
            Email.objects.get(email="shared@example.com").pessoa_id,
            outra_pessoa.pk,
        )
