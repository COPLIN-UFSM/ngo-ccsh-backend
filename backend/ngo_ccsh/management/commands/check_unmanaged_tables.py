from django.apps import apps
from django.core.management.base import BaseCommand
from django.db import connections

FIELD_TYPE_ALIASES = {
    "AutoField": "IntegerField",
    "BigAutoField": "BigIntegerField",
    "EmailField": "CharField",
    "PositiveBigIntegerField": "BigIntegerField",
    "PositiveIntegerField": "IntegerField",
    "PositiveSmallIntegerField": "IntegerField",
    "SlugField": "CharField",
    "SmallAutoField": "IntegerField",
    "URLField": "CharField",
}


def normalize_field_type(field_type):
    return FIELD_TYPE_ALIASES.get(field_type, field_type)


def expected_field_type(field):
    while field.is_relation:
        field = field.target_field
    return normalize_field_type(field.get_internal_type())


class Command(BaseCommand):
    help = "Compara tabelas, colunas e tipos do banco com os modelos Django."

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

                db_column_info = {
                    column.name.casefold(): column for column in description
                }
                db_columns = {
                    key: column.name for key, column in db_column_info.items()
                }

                model_fields = {
                    field.column.casefold(): field
                    for field in meta.concrete_fields
                    if field.column
                }
                model_columns = {
                    key: field.column for key, field in model_fields.items()
                }

                missing_in_db = model_columns.keys() - db_columns.keys()
                missing_in_model = db_columns.keys() - model_columns.keys()
                type_mismatches = {}
                for column in model_fields.keys() & db_column_info.keys():
                    description = db_column_info[column]
                    database_type = normalize_field_type(
                        connection.introspection.get_field_type(
                            description.type_code, description
                        )
                    )
                    model_type = expected_field_type(model_fields[column])
                    if database_type != model_type:
                        type_mismatches[column] = (database_type, model_type)

                if not missing_in_db and not missing_in_model and not type_mismatches:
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

                    for column in sorted(type_mismatches):
                        database_type, model_type = type_mismatches[column]
                        self.stdout.write(
                            self.style.ERROR(
                                f"  [ERRO] Tipo incompatível na coluna "
                                f"{model_columns[column]}: banco={database_type}, "
                                f"modelo={model_type}"
                            )
                        )
