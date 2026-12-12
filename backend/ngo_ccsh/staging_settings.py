"""
Script para homologação no servidor de produção com SQLite persistente em disco, sem alterar o banco de produção.
"""

from pathlib import Path

from .settings import *  # noqa: F403

STAGING_DATABASE_PATH = Path("/data/staging.sqlite3")

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": STAGING_DATABASE_PATH,
    }
}

DEBUG = False
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
