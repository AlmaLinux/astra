from typing import Any, override

from django.db import models
from django.db.models.functions import Lower

from core.freeipa.utils import normalize_freeipa_name


class FreeIPANameField(models.CharField):
    """A FreeIPA user or group name, stored in the one canonical form (trimmed, lowercase).

    FreeIPA names are case-insensitive, so any other stored form would silently miss exact
    lookups. Normalising when a value goes to the database covers save(), update(),
    bulk_create() and the values lookups compare against, so no caller has to remember it.
    Each column also carries a CHECK constraint (see ``name_is_lowercase``) for writes
    that bypass Django.
    """

    @override
    def get_prep_value(self, value: Any) -> Any:
        prepared = super().get_prep_value(value)
        # Nullable columns keep NULL: it means "no user", unlike the empty string.
        return prepared if prepared is None else normalize_freeipa_name(prepared)

    @override
    def pre_save(self, model_instance: models.Model, add: bool) -> Any:
        # The instance keeps matching what was stored, as it does for any other field.
        normalized = self.get_prep_value(super().pre_save(model_instance, add))
        setattr(model_instance, self.attname, normalized)
        return normalized


def name_is_lowercase(model: str, column: str) -> models.CheckConstraint:
    """The CHECK constraint that backs a FreeIPANameField column."""
    return models.CheckConstraint(condition=models.Q(**{column: Lower(column)}), name=f"chk_{model}_{column}_lowercase")
