from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import call, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase


class StagingDatabaseCommandSafetyTests(SimpleTestCase):
    def test_reset_requires_explicit_confirmation(self):
        with self.assertRaisesMessage(CommandError, "Use --confirm"):
            call_command("reset_staging_database")

    def test_reset_refuses_non_staging_settings(self):
        with self.assertRaisesMessage(
            CommandError,
            "ngo_ccsh.staging_settings",
        ):
            call_command("reset_staging_database", confirm=True)

    def test_initializer_refuses_non_staging_settings(self):
        with self.assertRaisesMessage(
            CommandError,
            "ngo_ccsh.staging_settings",
        ):
            call_command("initialize_staging_database")


class StagingDatabaseResetExecutionTests(SimpleTestCase):
    def test_reset_replaces_database_files_and_marks_success(self):
        with TemporaryDirectory() as directory:
            database_path = Path(directory) / "staging.sqlite3"
            marker_path = Path(directory) / ".staging-initialized"
            database_path.write_text("old database", encoding="utf-8")
            Path(f"{database_path}-wal").write_text("old journal", encoding="utf-8")
            marker_path.write_text("initialized\n", encoding="utf-8")

            with (
                patch(
                    "ngo_ccsh.management.commands.reset_staging_database.get_staging_database_paths",
                    return_value=(database_path, marker_path),
                ),
                patch(
                    "ngo_ccsh.management.commands.reset_staging_database.require_staging_admin_environment"
                ),
                patch(
                    "ngo_ccsh.management.commands.reset_staging_database.connection.close"
                ),
                patch(
                    "ngo_ccsh.management.commands.reset_staging_database.call_command"
                ) as run_command,
            ):
                call_command("reset_staging_database", confirm=True)

            self.assertFalse(database_path.exists())
            self.assertFalse(Path(f"{database_path}-wal").exists())
            self.assertEqual(marker_path.read_text(encoding="utf-8"), "initialized\n")
            self.assertEqual(
                run_command.call_args_list,
                [
                    call("migrate", interactive=False, verbosity=0),
                    call("create_dev_database", verbosity=0),
                    call("seed_dev_database"),
                    call("createsuperuser", interactive=False, verbosity=0),
                ],
            )


class DevelopmentDatabaseCommandTests(TestCase):
    def test_create_dev_database_skips_existing_tables(self):
        output = StringIO()

        call_command("create_dev_database", stdout=output)

        self.assertNotIn("[OK]", output.getvalue())
