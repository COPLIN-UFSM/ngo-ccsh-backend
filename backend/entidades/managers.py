import logging
from collections import Counter, defaultdict
from itertools import islice

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, models, transaction

logger = logging.getLogger(__name__)

SIE_IMPORT_BATCH_SIZE = 500

SITUACOES_UNIDADE_ATIVAS = (
    "Formal",
    "Informal",
    "Interna",
    "Nova",
    "A Desativar",
)


class SIESynchronizationConflict(Exception):
    pass


class SIEInvalidRecord(Exception):
    """Registro do SIE com dados que não cabem no modelo interno; é ignorado."""


def import_sie_contacts(pessoa, pessoa_sie, emails=None, telefones=None):
    """Add missing SIE contacts without overwriting existing contacts."""
    email_model = apps.get_model("entidades", "Email")
    telefone_model = apps.get_model("entidades", "Telefone")
    email_sie_model = apps.get_model("entidades", "EmailSIE")
    telefone_sie_model = apps.get_model("entidades", "TelefoneSIE")

    if emails is None:
        emails = email_sie_model.objects.filter(
            pessoa_sie_id=pessoa_sie.pk
        ).values_list("email", flat=True)
    if telefones is None:
        telefones = telefone_sie_model.objects.filter(
            pessoa_sie_id=pessoa_sie.pk
        ).values_list("telefone", flat=True)

    result = {
        "emails_created": 0,
        "email_conflicts": 0,
        "invalid_emails": 0,
        "telefones_created": 0,
        "invalid_telefones": 0,
    }

    email_field = email_model._meta.get_field("email")
    for raw_email in emails:
        try:
            email = email_field.clean(str(raw_email).strip(), None)
        except ValidationError:
            result["invalid_emails"] += 1
            continue

        existing = email_model._base_manager.filter(email=email).first()
        if existing is not None:
            if existing.pessoa_id != pessoa.pk:
                result["email_conflicts"] += 1
            continue

        try:
            with transaction.atomic():
                email_model._base_manager.create(pessoa=pessoa, email=email)
            result["emails_created"] += 1
        except IntegrityError:
            existing = email_model._base_manager.filter(email=email).first()
            if existing is None:
                raise
            if existing.pessoa_id != pessoa.pk:
                result["email_conflicts"] += 1

    telefone_field = telefone_model._meta.get_field("telefone")
    for raw_telefone in telefones:
        try:
            telefone = telefone_field.clean(str(raw_telefone).strip(), None)
        except ValidationError:
            result["invalid_telefones"] += 1
            continue

        if telefone_model._base_manager.filter(
            pessoa_id=pessoa.pk, telefone=telefone
        ).exists():
            continue
        telefone_model._base_manager.create(pessoa=pessoa, telefone=telefone)
        result["telefones_created"] += 1

    if result["email_conflicts"]:
        logger.warning(
            "Skipped %s SIE email contact(s) already assigned to another person "
            "for SIE person id %s.",
            result["email_conflicts"],
            pessoa_sie.pk,
        )
    if result["invalid_emails"]:
        logger.warning(
            "Skipped %s invalid SIE email contact(s) for SIE person id %s.",
            result["invalid_emails"],
            pessoa_sie.pk,
        )
    if result["invalid_telefones"]:
        logger.warning(
            "Skipped %s invalid SIE phone contact(s) for SIE person id %s.",
            result["invalid_telefones"],
            pessoa_sie.pk,
        )

    return result


def iterate_in_batches(queryset, batch_size):
    """Pagina por pk sem manter um cursor aberto (o Db2 o invalida a cada commit)."""
    last_pk = None
    while True:
        page = queryset.order_by("pk")
        if last_pk is not None:
            page = page.filter(pk__gt=last_pk)
        batch = list(page[:batch_size])
        if not batch:
            return
        yield from batch
        last_pk = batch[-1].pk


class ResolveFromSIEQuerySet(models.QuerySet):
    """
    Antes de filtrar, importa do SIE os registros que casam com o filtro e ainda não
    possuem cópia interna. ``get``, ``get_or_create``, ``first``, ``exists`` etc.
    passam por ``filter``, então são cobertos. ``exclude``, ``all`` e filtros com
    ``Q`` ou por campos que só existem no modelo interno (ex.: ``pk``) não importam.

    O pk (interno) nunca é interpretado como pk do SIE; o id do SIE só é usado via
    o campo de vínculo (ex.: ``pessoa_sie=...``).
    """

    def filter(self, *args, **kwargs):
        if kwargs:
            self.model.objects.import_matching_from_sie(**kwargs)
        return super().filter(*args, **kwargs)


class ResolveFromSIEManager(models.Manager.from_queryset(ResolveFromSIEQuerySet)):
    sie_model_name = None
    # Nome do campo (OneToOne) que aponta para o registro do SIE
    sie_link_field = None
    # Campos com o mesmo nome e significado no modelo interno e no SIE
    sie_shared_fields = ()
    # Campo único usado para associar um registro interno ainda não vinculado.
    sie_match_field = None

    @property
    def sie_model(self):
        return apps.get_model("entidades", self.sie_model_name)

    def get_sie_queryset(self):
        return self.sie_model._base_manager.all()

    def import_from_sie(self, sie_obj):
        raise NotImplementedError

    def sie_values(self, sie_obj):
        return {field: getattr(sie_obj, field) for field in self.sie_shared_fields}

    def prepare_sie_batch(self, sie_objects):
        return {}

    def after_sie_sync(self, internal_obj, sie_obj, batch_data):
        return {}

    def _translate_lookups(self, lookups):
        """Converte lookups do modelo interno para o SIE; None se não for possível."""
        translated = {}
        for key, value in lookups.items():
            base, sep, rest = key.partition("__")
            if base in (self.sie_link_field, f"{self.sie_link_field}_id"):
                if isinstance(value, models.Model):
                    value = value.pk
                translated["pk" + sep + rest] = value
            elif base in self.sie_shared_fields:
                translated[key] = value
            else:
                return None
        return translated

    def import_matching_from_sie(self, **lookups):
        sie_lookups = self._translate_lookups(lookups)
        if not sie_lookups:
            return

        self.synchronize_sie_objects(
            iterate_in_batches(
                self.get_sie_queryset().filter(**sie_lookups), SIE_IMPORT_BATCH_SIZE
            )
        )

    def _synchronization_conflict(self, sie_obj):
        return SIESynchronizationConflict(
            f"Could not synchronize {self.sie_model.__name__} record {sie_obj.pk} "
            f"with {self.model.__name__}; unique values conflict."
        )

    def _find_by_sie_id(self, sie_obj):
        return self.model._base_manager.filter(
            **{f"{self.sie_link_field}_id": sie_obj.pk}
        ).first()

    def _find_by_match_value(self, sie_obj):
        return self.model._base_manager.filter(
            **{
                self.sie_match_field: getattr(sie_obj, self.sie_match_field),
            }
        ).first()

    def _sie_values(self, sie_obj):
        values = self.sie_values(sie_obj)
        values[self.sie_link_field] = sie_obj
        return values

    def _refresh_from_sie(self, internal_obj, sie_obj):
        changed_fields = []
        for field, value in self._sie_values(sie_obj).items():
            if isinstance(value, models.Model):
                current = getattr(internal_obj, f"{field}_id")
                expected = value.pk
            else:
                current = getattr(internal_obj, field)
                expected = value

            if current != expected:
                setattr(internal_obj, field, value)
                changed_fields.append(field)

        if changed_fields:
            internal_obj.save(update_fields=changed_fields)
        return bool(changed_fields)

    def _validate_sie_values(self, sie_obj):
        """Rejeita valores maiores que o max_length da coluna interna."""
        for field_name, value in self._sie_values(sie_obj).items():
            if not isinstance(value, str):
                continue
            max_length = self.model._meta.get_field(field_name).max_length
            if max_length is not None and len(value) > max_length:
                raise SIEInvalidRecord(
                    f"{self.sie_model.__name__} record {sie_obj.pk} ignored: "
                    f"field '{field_name}' has {len(value)} characters "
                    f"(maximum {max_length})."
                )

    def synchronize_sie_object(self, sie_obj, batch_data=None):
        self._validate_sie_values(sie_obj)
        try:
            with transaction.atomic():
                internal_obj = self._find_by_sie_id(sie_obj)
                if internal_obj is not None:
                    status = (
                        "updated"
                        if self._refresh_from_sie(internal_obj, sie_obj)
                        else "unchanged"
                    )
                else:
                    internal_obj = self._find_by_match_value(sie_obj)
                    if internal_obj is not None:
                        linked_sie_id = getattr(
                            internal_obj, f"{self.sie_link_field}_id"
                        )
                        if linked_sie_id not in (None, sie_obj.pk):
                            raise self._synchronization_conflict(sie_obj)
                        self._refresh_from_sie(internal_obj, sie_obj)
                        status = "linked"
                    else:
                        try:
                            with transaction.atomic():
                                internal_obj = self.import_from_sie(sie_obj)
                        except IntegrityError as error:
                            internal_obj = self._find_by_sie_id(sie_obj)
                            if internal_obj is None:
                                internal_obj = self._find_by_match_value(sie_obj)
                            if internal_obj is None:
                                raise self._synchronization_conflict(sie_obj) from error

                            linked_sie_id = getattr(
                                internal_obj, f"{self.sie_link_field}_id"
                            )
                            if linked_sie_id not in (None, sie_obj.pk):
                                raise self._synchronization_conflict(sie_obj) from error

                            self._refresh_from_sie(internal_obj, sie_obj)
                            status = (
                                "updated" if linked_sie_id == sie_obj.pk else "linked"
                            )
                        else:
                            status = "created"

                related_counts = self.after_sie_sync(
                    internal_obj, sie_obj, batch_data or {}
                )
                return status, related_counts
        except SIESynchronizationConflict:
            raise
        except (IntegrityError, ValidationError) as error:
            raise self._synchronization_conflict(sie_obj) from error
        except DatabaseError as error:
            raise SIEInvalidRecord(
                f"{self.sie_model.__name__} record {sie_obj.pk} ignored: "
                f"database error: {error}"
            ) from error

    def synchronize_sie_objects(
        self,
        sie_objects,
        *,
        batch_size=SIE_IMPORT_BATCH_SIZE,
        continue_on_conflict=False,
    ):
        counts = Counter()
        conflict_details = []
        invalid_details = []
        sie_iterator = iter(sie_objects)

        while True:
            batch = list(islice(sie_iterator, batch_size))
            if not batch:
                break

            batch_data = self.prepare_sie_batch(batch)
            for sie_obj in batch:
                try:
                    status, related_counts = self.synchronize_sie_object(
                        sie_obj, batch_data.get(sie_obj.pk)
                    )
                except SIEInvalidRecord as error:
                    counts["invalid_records"] += 1
                    invalid_details.append(str(error))
                    logger.warning("%s", error)
                    continue
                except SIESynchronizationConflict as error:
                    counts["conflicts"] += 1
                    conflict_details.append(str(error))
                    if not continue_on_conflict:
                        raise
                    continue

                counts[status] += 1
                counts.update(related_counts)

        result = {
            key: counts[key]
            for key in (
                "created",
                "linked",
                "updated",
                "unchanged",
                "conflicts",
                "invalid_records",
                "emails_created",
                "email_conflicts",
                "invalid_emails",
                "telefones_created",
                "invalid_telefones",
            )
        }
        result["conflict_details"] = conflict_details
        result["invalid_details"] = invalid_details
        return result

    def synchronize_sie_records(
        self,
        *,
        missing_only=False,
        batch_size=SIE_IMPORT_BATCH_SIZE,
        continue_on_conflict=False,
    ):
        queryset = self.get_sie_queryset()
        if missing_only:
            linked_sie_ids = self.model._base_manager.filter(
                **{f"{self.sie_link_field}__isnull": False}
            ).values_list(f"{self.sie_link_field}_id", flat=True)
            queryset = queryset.exclude(pk__in=linked_sie_ids)

        return self.synchronize_sie_objects(
            iterate_in_batches(queryset, batch_size),
            batch_size=batch_size,
            continue_on_conflict=continue_on_conflict,
        )


class PessoaManager(ResolveFromSIEManager):
    sie_model_name = "PessoaSIE"
    sie_link_field = "pessoa_sie"
    sie_shared_fields = ("nome_pessoa", "cpf", "rg")
    sie_match_field = "cpf"

    def prepare_sie_batch(self, pessoas_sie):
        pessoa_sie_ids = [pessoa_sie.pk for pessoa_sie in pessoas_sie]
        emails = defaultdict(list)
        for pessoa_sie_id, email in (
            apps.get_model("entidades", "EmailSIE")
            ._base_manager.filter(pessoa_sie_id__in=pessoa_sie_ids)
            .values_list("pessoa_sie_id", "email")
        ):
            emails[pessoa_sie_id].append(email)

        telefones = defaultdict(list)
        for pessoa_sie_id, telefone in (
            apps.get_model("entidades", "TelefoneSIE")
            ._base_manager.filter(pessoa_sie_id__in=pessoa_sie_ids)
            .values_list("pessoa_sie_id", "telefone")
        ):
            telefones[pessoa_sie_id].append(telefone)

        return {
            pessoa_sie_id: {
                "emails": emails[pessoa_sie_id],
                "telefones": telefones[pessoa_sie_id],
            }
            for pessoa_sie_id in pessoa_sie_ids
        }

    def after_sie_sync(self, internal_obj, sie_obj, batch_data):
        return import_sie_contacts(
            internal_obj,
            sie_obj,
            emails=batch_data.get("emails", []),
            telefones=batch_data.get("telefones", []),
        )

    def import_from_sie(self, pessoa):
        return self.create(
            pessoa_sie=pessoa,
            nome_pessoa=pessoa.nome_pessoa,
            cpf=pessoa.cpf,
            rg=pessoa.rg,
        )


class CentroManager(ResolveFromSIEManager):
    sie_model_name = "CentroSIE"
    sie_link_field = "centro_sie"
    sie_shared_fields = ("nome_centro", "sigla_centro", "cod_estruturado")
    sie_match_field = "cod_estruturado"

    def import_from_sie(self, centro):
        return self.create(
            centro_sie=centro,
            nome_centro=centro.nome_centro,
            sigla_centro=centro.sigla_centro,
            cod_estruturado=centro.cod_estruturado,
        )


class UnidadeManager(ResolveFromSIEManager):
    sie_model_name = "UnidadeSIE"
    sie_link_field = "unidade_sie"
    sie_shared_fields = ("nome_unidade", "cod_estruturado")
    sie_match_field = "cod_estruturado"

    def get_sie_queryset(self):
        return (
            super()
            .get_sie_queryset()
            .filter(situacao_unidade__situacao_unidade__in=SITUACOES_UNIDADE_ATIVAS)
            .select_related("centro", "tipo_unidade", "situacao_unidade")
        )

    def import_matching_from_sie(self, **lookups):
        if self._translate_lookups(lookups):
            from entidades.models import Centro

            Centro.objects.synchronize_sie_records(missing_only=True)
        return super().import_matching_from_sie(**lookups)

    def synchronize_sie_records(
        self,
        *,
        missing_only=False,
        batch_size=SIE_IMPORT_BATCH_SIZE,
        continue_on_conflict=False,
        sync_centers=True,
    ):
        if sync_centers:
            from entidades.models import Centro

            Centro.objects.synchronize_sie_records(missing_only=True)

        return super().synchronize_sie_records(
            missing_only=missing_only,
            batch_size=batch_size,
            continue_on_conflict=continue_on_conflict,
        )

    def sie_values(self, sie_obj):
        return {
            **super().sie_values(sie_obj),
            "centro": sie_obj.centro,
            "tipo_unidade": sie_obj.tipo_unidade,
            "situacao_unidade": sie_obj.situacao_unidade,
        }

    def import_from_sie(self, unidade):
        return self.create(
            unidade_sie=unidade,
            nome_unidade=unidade.nome_unidade,
            cod_estruturado=unidade.cod_estruturado,
            centro=unidade.centro,
            tipo_unidade=unidade.tipo_unidade,
            situacao_unidade=unidade.situacao_unidade,
        )
