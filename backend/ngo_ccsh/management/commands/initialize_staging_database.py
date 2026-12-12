from django.core.management import call_command
from django.core.management.base import BaseCommand

from ngo_ccsh.management.practice_database import get_staging_database_paths


class Command(BaseCommand):
    help = "Inicializa o banco SQLite de prática apenas quando ainda não foi criado."

    def handle(self, *args, **options):
        database_path, marker_path = get_staging_database_paths()
        if database_path.is_file() and marker_path.is_file():
            call_command("migrate", interactive=False, verbosity=0)
            call_command("create_dev_database", verbosity=0)
            self.stdout.write("Banco de prática já inicializado; dados preservados.")
            return

        call_command("reset_staging_database", confirm=True)
