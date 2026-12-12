from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db import connection


class Command(BaseCommand):
    help = "Cria tabelas com managed=False (banco de desenvolvimento apenas)."

    def handle(self, *args, **options):
        if connection.vendor != "sqlite":
            raise CommandError(
                "Este comando só pode criar tabelas no banco SQLite de desenvolvimento."
            )

        self.stdout.write(
            self.style.WARNING("[INFO] Criando tabelas do banco de dados")
        )

        existing_tables = set(connection.introspection.table_names())
        for model in apps.get_models():
            if model._meta.managed:
                continue

            if model._meta.db_table in existing_tables:
                continue

            original = model._meta.managed
            model._meta.managed = True

            try:
                with connection.schema_editor() as schema_editor:
                    schema_editor.create_model(model)

                existing_tables.add(model._meta.db_table)
                self.stdout.write(self.style.SUCCESS(f"  [OK] {model._meta.db_table}"))
            except AttributeError as e:
                self.stdout.write(
                    self.style.ERROR(f"[ERRO] {model._meta.db_table}: {e}")
                )
            finally:
                model._meta.managed = original
