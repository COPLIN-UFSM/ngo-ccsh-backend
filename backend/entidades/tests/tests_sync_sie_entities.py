from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from entidades.models import (
    Cargo,
    Centro,
    CentroSIE,
    Email,
    EmailSIE,
    Pessoa,
    PessoaSIE,
    Servidor,
    SituacaoUnidade,
    Telefone,
    TelefoneSIE,
    TipoUnidade,
    Unidade,
    UnidadeSIE,
)


class SyncSIEEntitiesCommandTestCase(TestCase):
    def setUp(self):
        self.centro_sie = CentroSIE.objects.create(
            id_centro_sie=7001,
            nome_centro="Centro SIE",
            sigla_centro="SIE-C",
            cod_estruturado="SIE-C",
        )
        self.tipo_unidade = TipoUnidade.objects.create(tipo_unidade="Departamento")
        self.situacao_unidade = SituacaoUnidade.objects.create(
            situacao_unidade="Formal"
        )
        self.unidade_sie = UnidadeSIE.objects.create(
            nome_unidade="Unidade SIE",
            cod_estruturado="SIE-C.01",
            centro_id=self.centro_sie.pk,
            tipo_unidade=self.tipo_unidade,
            situacao_unidade=self.situacao_unidade,
        )
        self.pessoa_sie = PessoaSIE.objects.create(
            nome_pessoa="Pessoa SIE",
            cpf="12345678901",
            rg="987654321",
        )
        EmailSIE.objects.create(
            pessoa_sie=self.pessoa_sie,
            email="pessoa@example.com",
        )
        TelefoneSIE.objects.create(
            pessoa_sie=self.pessoa_sie,
            telefone="5551999999999",
        )

    def run_command(self):
        stdout = StringIO()
        stderr = StringIO()
        call_command(
            "sincronizar_entidades_sie",
            stdout=stdout,
            stderr=stderr,
        )
        return stdout.getvalue(), stderr.getvalue()

    def test_imports_all_entity_mirrors_and_contacts_idempotently(self):
        cargo = Cargo.objects.create(cargo="Analista")
        Servidor.objects.create(
            pessoa_id=self.pessoa_sie.pk,
            matricula="200000101",
            cargo=cargo,
            ativo=True,
        )
        pessoa_sie_sem_servidor = PessoaSIE.objects.create(
            nome_pessoa="Pessoa sem servidor",
            cpf="22345678901",
            rg="887654321",
        )

        stdout, stderr = self.run_command()
        second_stdout, second_stderr = self.run_command()

        centro = Centro.objects.get(centro_sie=self.centro_sie)
        unidade = Unidade.objects.get(unidade_sie=self.unidade_sie)
        pessoa = Pessoa.objects.get(pessoa_sie=self.pessoa_sie)

        self.assertTrue(
            Pessoa.objects.filter(pessoa_sie=pessoa_sie_sem_servidor).exists()
        )
        self.assertEqual(unidade.centro_id, centro.pk)
        self.assertEqual(pessoa.email_set.count(), 1)
        self.assertEqual(pessoa.telefone_set.count(), 1)
        self.assertEqual(Email.objects.filter(email="pessoa@example.com").count(), 1)
        self.assertEqual(Telefone.objects.filter(telefone="5551999999999").count(), 1)
        self.assertIn("Centros: criados 1", stdout)
        self.assertIn("Unidades: criados 1", stdout)
        self.assertIn("Pessoas: criados 2", stdout)
        self.assertIn("emails adicionados 1", stdout)
        self.assertIn("telefones adicionados 1", stdout)
        self.assertIn(
            "Centros: criados 0; vinculados 0; atualizados 0; inalterados 1",
            second_stdout,
        )
        self.assertEqual(stderr, "")
        self.assertEqual(second_stderr, "")

    def test_reports_unresolved_unique_conflicts_and_exits_with_error(self):
        Pessoa.objects.create(
            nome_pessoa="Pessoa interna",
            cpf="11111111111",
            rg="987654321",
        )
        Pessoa.objects.create(
            nome_pessoa="Pessoa CPF",
            cpf="12345678901",
            rg="123123123",
        )

        stdout = StringIO()
        stderr = StringIO()
        with self.assertRaises(CommandError):
            call_command(
                "sincronizar_entidades_sie",
                stdout=stdout,
                stderr=stderr,
            )

        self.assertIn("conflitos 1", stdout.getvalue())
        self.assertIn("PessoaSIE record", stderr.getvalue())
        self.assertFalse(
            Pessoa._base_manager.filter(pessoa_sie=self.pessoa_sie).exists()
        )

    def test_does_not_reassign_an_email_owned_by_another_person(self):
        outra_pessoa_sie = PessoaSIE.objects.create(
            nome_pessoa="Outra pessoa",
            cpf="33345678901",
            rg="777654321",
        )
        outra_pessoa = Pessoa.objects.create(
            pessoa_sie=outra_pessoa_sie,
            nome_pessoa=outra_pessoa_sie.nome_pessoa,
            cpf=outra_pessoa_sie.cpf,
            rg=outra_pessoa_sie.rg,
        )
        Email.objects.create(pessoa=outra_pessoa, email="pessoa@example.com")

        _, stderr = self.run_command()

        pessoa = Pessoa.objects.get(pessoa_sie=self.pessoa_sie)
        self.assertEqual(pessoa.email_set.count(), 0)
        self.assertEqual(
            Email.objects.get(email="pessoa@example.com").pessoa_id,
            outra_pessoa.pk,
        )
        self.assertIn("email_conflicts=1", stderr)

    def test_skips_sie_phones_longer_than_the_internal_column(self):
        TelefoneSIE.objects.create(
            pessoa_sie=self.pessoa_sie,
            telefone="12345678901234567",
        )

        stdout, stderr = self.run_command()

        pessoa = Pessoa.objects.get(pessoa_sie=self.pessoa_sie)
        self.assertEqual(pessoa.telefone_set.count(), 1)
        self.assertEqual(
            Telefone.objects.filter(telefone="12345678901234567").count(),
            0,
        )
        self.assertIn("telefones adicionados 1", stdout)
        self.assertIn("invalid_telefones=1", stderr)

    def test_skips_records_with_values_longer_than_the_internal_column(self):
        PessoaSIE.objects.create(
            nome_pessoa="Pessoa RG longo",
            cpf="55555555555",
            rg="123456789012345",
        )

        stdout, stderr = self.run_command()

        self.assertTrue(Pessoa.objects.filter(pessoa_sie=self.pessoa_sie).exists())
        self.assertFalse(Pessoa.objects.filter(cpf="55555555555").exists())
        self.assertIn("ignorados 1", stdout)
        self.assertIn("[Pessoas]", stderr)
        self.assertIn("field 'rg' has 15 characters (maximum 11)", stderr)

    def test_ignores_inactive_units(self):
        extinta = SituacaoUnidade.objects.create(situacao_unidade="Extinta")
        UnidadeSIE.objects.create(
            nome_unidade="Unidade extinta",
            cod_estruturado="SIE-C.02",
            centro_id=self.centro_sie.pk,
            tipo_unidade=self.tipo_unidade,
            situacao_unidade=extinta,
        )

        self.run_command()

        self.assertEqual(Unidade.objects.count(), 1)
        self.assertFalse(Unidade.objects.filter(cod_estruturado="SIE-C.02").exists())

    def test_reports_active_servers_without_a_person_in_sie(self):
        cargo = Cargo.objects.create(cargo="Analista")
        Servidor.objects.create(
            pessoa_id=999999,
            matricula="200000102",
            cargo=cargo,
            ativo=True,
        )

        _, stderr = self.run_command()

        self.assertIn(
            "Servidores ativos sem pessoa correspondente em v_sie_pessoas: 1",
            stderr,
        )
