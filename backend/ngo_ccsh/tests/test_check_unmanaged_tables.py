from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from despesas.models import Transacao
from django.test import SimpleTestCase
from entidades.models import UnidadeSIE

from ngo_ccsh.management.commands import check_unmanaged_tables
from ngo_ccsh.management.commands.check_unmanaged_tables import (
    Command,
    expected_field_type,
    normalize_field_type,
)


class FakeCursor:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False


class FakeIntrospection:
    def __init__(self, type_overrides=None):
        self.type_overrides = type_overrides or {}
        self.columns = [
            SimpleNamespace(
                name=field.column,
                type_code=self.type_overrides.get(field.name, self.field_type(field)),
            )
            for field in Transacao._meta.concrete_fields
        ]

    @staticmethod
    def field_type(field):
        while field.is_relation:
            field = field.target_field
        return normalize_field_type(field.get_internal_type())

    def table_names(self, cursor, include_views=False):
        return [Transacao._meta.db_table]

    def get_table_description(self, cursor, table_name):
        return self.columns

    @staticmethod
    def get_field_type(type_code, description):
        return type_code


class FakeConnection:
    def __init__(self, type_overrides=None):
        self.introspection = FakeIntrospection(type_overrides)

    @staticmethod
    def cursor():
        return FakeCursor()


class CheckUnmanagedTablesTests(SimpleTestCase):
    def run_command(self, type_overrides=None):
        output = StringIO()
        command = Command()
        command.stdout = output
        connection = FakeConnection(type_overrides)
        with (
            patch.object(
                check_unmanaged_tables.apps,
                "get_models",
                return_value=[Transacao],
            ),
            patch.object(
                check_unmanaged_tables, "connections", {"default": connection}
            ),
        ):
            command.handle(database="default", all=False)
        return output.getvalue()

    def test_reports_matching_column_types(self):
        output = self.run_command()

        self.assertIn("[OK] despesas.Transacao", output)

    def test_reports_column_type_mismatch(self):
        output = self.run_command({"justificativa": "CharField"})

        self.assertIn(
            "Tipo incompatível na coluna justificativa: banco=CharField, "
            "modelo=TextField",
            output,
        )
        self.assertNotIn("[OK] despesas.Transacao", output)

    def test_normalizes_identity_and_related_field_types(self):
        centro_field = UnidadeSIE._meta.get_field("centro")

        self.assertEqual(normalize_field_type("AutoField"), "IntegerField")
        self.assertEqual(expected_field_type(centro_field), "IntegerField")
