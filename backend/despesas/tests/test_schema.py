import csv
import re
from pathlib import Path

from django.apps import apps
from django.test import SimpleTestCase

DDL_DIRECTORY = Path(__file__).parents[2] / "database" / "sql" / "create"
CSV_DIRECTORY = DDL_DIRECTORY.parents[1] / "csv"
MODELS = tuple(
    model
    for app_label in ("entidades", "despesas", "usuarios")
    for model in apps.get_app_config(app_label).get_models()
)
CREATE_TABLE = re.compile(
    r"CREATE\s+TABLE\s+ORCAMENTO\.([A-Z0-9_]+)\s*\((.*?)\);",
    re.IGNORECASE | re.DOTALL,
)
CREATE_VIEW = re.compile(
    r"CREATE\s+VIEW\s+ORCAMENTO\.([A-Z0-9_]+)\s+AS\b(.*?);",
    re.IGNORECASE | re.DOTALL,
)
COLUMN = re.compile(r"^\s*([A-Z][A-Z0-9_]*)\s+", re.IGNORECASE)


def parenthesis_depth(text, end):
    depth = 0
    in_string = False
    index = 0
    while index < end:
        character = text[index]
        if character == "'":
            if in_string and index + 1 < end and text[index + 1] == "'":
                index += 2
                continue
            in_string = not in_string
        elif not in_string:
            if character == "(":
                depth += 1
            elif character == ")":
                depth -= 1
        index += 1
    return depth


def split_sql_list(text):
    expressions = []
    start = 0
    in_string = False
    depth = 0
    index = 0
    while index < len(text):
        character = text[index]
        if character == "'":
            if in_string and index + 1 < len(text) and text[index + 1] == "'":
                index += 2
                continue
            in_string = not in_string
        elif not in_string:
            if character == "(":
                depth += 1
            elif character == ")":
                depth -= 1
            elif character == "," and depth == 0:
                expressions.append(text[start:index].strip())
                start = index + 1
        index += 1
    expressions.append(text[start:].strip())
    return expressions


def view_columns(body):
    body = re.sub(r"--[^\r\n]*", "", body)
    selects = list(re.finditer(r"\bSELECT\b", body, re.IGNORECASE))
    if not selects:
        raise ValueError("View has no SELECT statement.")

    depth = min(parenthesis_depth(body, match.start()) for match in selects)
    select = next(
        match for match in selects if parenthesis_depth(body, match.start()) == depth
    )
    from_clause = next(
        (
            match
            for match in re.finditer(r"\bFROM\b", body[select.end() :], re.IGNORECASE)
            if parenthesis_depth(body, select.end() + match.start()) == depth
        ),
        None,
    )
    if from_clause is None:
        raise ValueError("View SELECT has no matching FROM clause.")

    projection = body[select.end() : select.end() + from_clause.start()]
    columns = set()
    for expression in split_sql_list(projection):
        alias = re.search(r"\bAS\s+([A-Z][A-Z0-9_]*)\s*$", expression, re.IGNORECASE)
        if alias is None:
            alias = re.search(r"([A-Z][A-Z0-9_]*)\s*$", expression, re.IGNORECASE)
        if alias is None:
            raise ValueError(f"Could not determine view column from {expression!r}.")
        columns.add(alias.group(1).casefold())
    return columns


def read_ddl_columns():
    ddl_columns = {}
    for path in DDL_DIRECTORY.glob("*.sql"):
        text = path.read_text(encoding="utf-8")
        for match in CREATE_TABLE.finditer(text):
            columns = set()
            for definition in split_sql_list(match.group(2)):
                column = COLUMN.match(definition)
                if column and column.group(1).upper() not in {
                    "CONSTRAINT",
                    "CHECK",
                    "FOREIGN",
                    "PRIMARY",
                    "UNIQUE",
                }:
                    columns.add(column.group(1).casefold())
            ddl_columns[match.group(1).casefold()] = columns
        for match in CREATE_VIEW.finditer(text):
            ddl_columns[match.group(1).casefold()] = view_columns(match.group(2))
    return ddl_columns


class Db2SchemaTests(SimpleTestCase):
    def test_manual_ddl_tables_and_columns_match_models(self):
        ddl_columns = read_ddl_columns()
        mismatches = []
        model_tables = {model._meta.db_table.casefold() for model in MODELS}
        for model in MODELS:
            table = model._meta.db_table.casefold()
            columns = ddl_columns.get(table)
            if columns is None:
                mismatches.append(f"{model.__name__}: missing table/view {table}")
                continue
            model_columns = {
                field.column.casefold() for field in model._meta.local_concrete_fields
            }
            missing = model_columns - columns
            extra = columns - model_columns
            if missing:
                mismatches.append(
                    f"{model.__name__}: missing DDL columns {sorted(missing)}"
                )
            if extra:
                mismatches.append(
                    f"{model.__name__}: extra DDL columns {sorted(extra)}"
                )

        extra_tables = set(ddl_columns) - model_tables
        if extra_tables:
            mismatches.append(
                f"DDL tables/views without models: {sorted(extra_tables)}"
            )

        self.assertEqual(mismatches, [])

    def test_csv_names_and_columns_match_models(self):
        models_by_table = {model._meta.db_table.casefold(): model for model in MODELS}
        mismatches = []
        for path in CSV_DIRECTORY.glob("*.csv"):
            table = path.stem.casefold()
            model = models_by_table.get(table)
            if model is None:
                mismatches.append(f"{path.name}: no matching model table")
                continue

            with path.open(newline="", encoding="utf-8-sig") as file:
                reader = csv.reader(file)
                header = next(reader, None)
                malformed_rows = [
                    line_number
                    for line_number, row in enumerate(reader, start=2)
                    if len(row) != len(header or ())
                ]
            if not header:
                mismatches.append(f"{path.name}: missing header")
                continue

            columns = [column.strip().casefold() for column in header]
            if any(not column for column in columns):
                mismatches.append(f"{path.name}: empty column name")
            if len(columns) != len(set(columns)):
                mismatches.append(f"{path.name}: duplicate columns")
            if malformed_rows:
                mismatches.append(
                    f"{path.name}: inconsistent row widths on lines {malformed_rows}"
                )
            model_columns = {
                field.column.casefold() for field in model._meta.local_concrete_fields
            }
            extra = set(columns) - model_columns
            if extra:
                mismatches.append(
                    f"{path.name}: columns not in {model.__name__}: {sorted(extra)}"
                )

        self.assertEqual(mismatches, [])
