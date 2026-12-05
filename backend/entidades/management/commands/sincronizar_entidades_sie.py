from itertools import islice

from django.core.management.base import BaseCommand, CommandError

from entidades.managers import SIE_IMPORT_BATCH_SIZE
from entidades.models import Centro, Pessoa, PessoaSIE, Servidor, Unidade


class Command(BaseCommand):
    help = "Sincroniza as cópias internas de centros, unidades e pessoas do SIE."

    def _count_active_servers_without_sie_person(self):
        active_person_ids = (
            Servidor._base_manager.filter(ativo=True)
            .order_by()
            .values_list("pessoa_id", flat=True)
            .distinct()
            .iterator(chunk_size=SIE_IMPORT_BATCH_SIZE)
        )
        missing_count = 0

        while True:
            batch = list(islice(active_person_ids, SIE_IMPORT_BATCH_SIZE))
            if not batch:
                break

            found_ids = set(
                PessoaSIE._base_manager.filter(pk__in=batch).values_list(
                    "pk", flat=True
                )
            )
            missing_count += len(set(batch) - found_ids)

        return missing_count

    def handle(self, *args, **options):
        sincronizacoes = (
            ("Centros", Centro.objects, {}),
            ("Unidades", Unidade.objects, {"sync_centers": False}),
            ("Pessoas", Pessoa.objects, {}),
        )
        total_conflitos = 0

        for nome, manager, manager_kwargs in sincronizacoes:
            counts = manager.synchronize_sie_records(
                missing_only=False, continue_on_conflict=True, **manager_kwargs
            )
            total_conflitos += counts["conflicts"]
            resumo = (
                f"{nome}: criados {counts['created']}; "
                f"vinculados {counts['linked']}; "
                f"atualizados {counts['updated']}; "
                f"inalterados {counts['unchanged']}; "
                f"conflitos {counts['conflicts']}; "
                f"ignorados {counts['invalid_records']}"
            )
            if nome == "Pessoas":
                resumo += (
                    f"; emails adicionados {counts['emails_created']}; "
                    f"telefones adicionados {counts['telefones_created']}"
                )
            self.stdout.write(self.style.SUCCESS(f"{resumo}."))

            for detail in counts["conflict_details"]:
                self.stderr.write(self.style.ERROR(f"[{nome}] {detail}"))

            if counts["invalid_records"]:
                self.stderr.write(
                    self.style.WARNING(
                        f"[{nome}] {counts['invalid_records']} registro(s) do SIE "
                        "ignorado(s) por dados inválidos:"
                    )
                )
                for detail in counts["invalid_details"]:
                    self.stderr.write(self.style.WARNING(f"[{nome}] {detail}"))

            contact_warnings = {
                key: counts[key]
                for key in (
                    "email_conflicts",
                    "invalid_emails",
                    "invalid_telefones",
                )
                if counts[key]
            }
            if contact_warnings:
                details = "; ".join(
                    f"{key}={value}" for key, value in contact_warnings.items()
                )
                self.stderr.write(
                    self.style.WARNING(
                        f"Contatos ignorados ou conflitantes: {details}."
                    )
                )

        active_server_orphans = self._count_active_servers_without_sie_person()
        if active_server_orphans:
            self.stderr.write(
                self.style.WARNING(
                    "Servidores ativos sem pessoa correspondente em "
                    f"v_sie_pessoas: {active_server_orphans}."
                )
            )

        if total_conflitos:
            raise CommandError(
                "Sincronização incompleta: resolva os conflitos informados e execute "
                "o comando novamente."
            )
