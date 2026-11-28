from django.apps import apps
from django.core.management.base import BaseCommand
from django.db import connections


class Command(BaseCommand):
    help = "Compara modelos do Django com as tabelas do banco de dados."

    def add_arguments(self, parser):
        parser.add_argument(
            "--database",
            default="default",
            help="Nome do banco de dados a ser inspecionado (como aparece no settings.py)",
        )
        parser.add_argument(
            "--all",
            action="store_true",
            help="Inclui modelos gerenciados (padrão: apenas não gerenciados).",
        )

    def handle(self, *args, **options):
        connection = connections[options["database"]]

        with connection.cursor() as cursor:
            tables = {
                name.casefold(): name
                for name in connection.introspection.table_names(
                    cursor, include_views=True
                )
            }

            for model in apps.get_models():
                meta = model._meta

                if meta.proxy:
                    continue

                if meta.managed and not options["all"]:
                    continue

                table_name = meta.db_table
                actual_table = tables.get(table_name.casefold())

                if actual_table is None:
                    self.stdout.write(
                        f"[ERRO] {meta.label} tabela não encontrada: {str(table_name).upper()}"
                    )
                    continue

                description = connection.introspection.get_table_description(
                    cursor, actual_table
                )

                db_columns = {
                    column.name.casefold(): column.name for column in description
                }

                model_columns = {
                    field.column.casefold(): field.column
                    for field in meta.concrete_fields
                    if field.column
                }

                missing_in_db = model_columns.keys() - db_columns.keys()
                missing_in_model = db_columns.keys() - model_columns.keys()

                if not missing_in_db and not missing_in_model:
                    self.stdout.write(f"[OK] {meta.label}")
                else:
                    self.stdout.write(meta.label)

                    for column in sorted(missing_in_db):
                        self.stdout.write(
                            self.style.ERROR(
                                f"  [ERRO]  Coluna ausente no banco de dados: {model_columns[column]}"
                            )
                        )

                    for column in sorted(missing_in_model):
                        self.stdout.write(
                            self.style.WARNING(
                                f"  [ERRO] Campo ausente no modelo do Django: {db_columns[column]}"
                            )
                        )
