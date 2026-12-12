import os
from pathlib import Path

from django.conf import settings
from django.core.management.base import CommandError
from django.db import connection


def get_staging_database_paths():
    if settings.SETTINGS_MODULE != "ngo_ccsh.staging_settings":
        raise CommandError(
            "Este comando só pode ser executado com ngo_ccsh.staging_settings."
        )

    if connection.vendor != "sqlite":
        raise CommandError("O banco de prática deve ser SQLite.")

    database_path = Path(connection.settings_dict["NAME"])
    expected_path = Path("/data/staging.sqlite3")
    if database_path.resolve() != expected_path.resolve():
        raise CommandError("O comando só pode alterar /data/staging.sqlite3.")

    return expected_path, Path("/data/.staging-initialized")


def require_staging_admin_environment():
    required = (
        "DJANGO_SUPERUSER_CPF",
        "DJANGO_SUPERUSER_EMAIL",
        "DJANGO_SUPERUSER_PASSWORD",
    )
    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        raise CommandError(
            "Defina os segredos do administrador de prática: " + ", ".join(missing)
        )
