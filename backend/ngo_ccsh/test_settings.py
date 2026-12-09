"""
Script para testes locais com SQLite em memória, não persistente, sem alterar o banco de produção.
"""

from .settings import *  # noqa: F403
from .settings import REST_FRAMEWORK

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}

TEST_RUNNER = "ngo_ccsh.test_runner.CustomTestRunner"

REST_FRAMEWORK = {
    **REST_FRAMEWORK,
    "DEFAULT_THROTTLE_RATES": {
        "login": "1000/minute",
        "password_recovery": "1000/minute",
    },
}

# desativa configuração ativa apenas em produção
FORCE_SCRIPT_NAME = None
