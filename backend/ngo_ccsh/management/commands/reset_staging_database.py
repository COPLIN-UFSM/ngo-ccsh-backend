from pathlib import Path

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from ngo_ccsh.management.practice_database import (
    get_staging_database_paths,
    require_staging_admin_environment,
)


class Command(BaseCommand):
    help = "Recria e popula exclusivamente o banco SQLite do ambiente de prática."

    def add_arguments(self, parser):
        parser.add_argument(
            "--confirm",
            action="store_true",
            help="Confirma a substituição dos dados do ambiente de prática.",
        )

    def handle(self, *args, **options):
        if not options["confirm"]:
            raise CommandError("Use --confirm para recriar o banco de prática.")

        database_path, marker_path = get_staging_database_paths()
        require_staging_admin_environment()
        database_path.parent.mkdir(parents=True, exist_ok=True)
        marker_path.unlink(missing_ok=True)
        connection.close()

        for suffix in ("", "-journal", "-wal", "-shm"):
            Path(f"{database_path}{suffix}").unlink(missing_ok=True)

        call_command("migrate", interactive=False, verbosity=0)
        call_command("create_dev_database", verbosity=0)
        call_command("seed_dev_database")
        call_command("createsuperuser", interactive=False, verbosity=0)

        marker_path.write_text("initialized\n", encoding="utf-8")
        self.stdout.write(self.style.SUCCESS("Banco de prática recriado e populado."))
