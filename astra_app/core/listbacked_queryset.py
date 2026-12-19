from collections.abc import Iterable, Iterator
from typing import Any, Self

from django.contrib.admin.options import IncorrectLookupParameters


def _item_matches_all(item: Any, lookups: dict[str, Any]) -> bool:
    """Whether `item` satisfies every `field` / `field__in` equality lookup."""

    for key, expected in lookups.items():
        field, _, lookup = key.partition("__")
        # Lookup keys are field names chosen by the caller (admin sends `pk__in`).
        actual = item.pk if field in {"pk", "id"} else getattr(item, field)
        if (actual in expected) if lookup == "in" else (actual == expected):
            continue
        return False
    return True


class _ListBackedQuerySet:
    """Minimal QuerySet-like wrapper for the Django admin changelist.

    Implements only what Django's admin calls on a changelist queryset
    (ChangeList, ModelAdmin.get_object, the delete_selected action), so the
    unmanaged FreeIPA models never hit the DB.
    """

    # The backing list is an already-materialized sequence, so it is always in a
    # fixed, total order. `Paginator` warns when `ordered` is false, and the admin
    # changelist (Django >= 6.1, which replaced `_get_deterministic_ordering()`)
    # appends `-pk` when `totally_ordered` is false -- that would re-sort the
    # listing the FreeIPA backends already ordered.
    ordered = True
    totally_ordered = True

    def __init__(self, model: Any, items: Iterable[Any]) -> None:
        self.model = model
        self._items = list(items)
        # Admin inspects `qs.query.select_related` and `qs.query.order_by`.
        self.query = type("_Q", (), {"select_related": False, "order_by": []})()

    # `model_ngettext(queryset)` (delete_selected) reads these off non-QuerySet objects.
    @property
    def verbose_name(self) -> str:
        return self.model._meta.verbose_name

    @property
    def verbose_name_plural(self) -> str:
        return self.model._meta.verbose_name_plural

    def _clone(self, items: Iterable[Any] | None = None) -> Self:
        # Always return a new object: the admin changelist keeps a single
        # `root_queryset` and probes it with `order_by()` before ordering it for
        # real, so in-place state would accumulate across calls.
        clone = type(self)(self.model, self._items if items is None else items)
        clone.query.select_related = self.query.select_related
        clone.query.order_by = list(self.query.order_by)
        return clone

    def select_related(self, *fields: str) -> Self:
        clone = self._clone()
        clone.query.select_related = True
        return clone

    @staticmethod
    def _reject_q_objects(args: tuple[object, ...]) -> None:
        # Django's ChangeList turns URL lookups (`?is_active=False`) into a positional Q.
        # Ignoring it would silently show the unfiltered list; an empty Q() is a no-op.
        if any(args):
            raise IncorrectLookupParameters("List-backed querysets only support keyword equality lookups.")

    def filter(self, *args: object, **kwargs: Any) -> Self:
        self._reject_q_objects(args)
        if not kwargs:
            return self
        return self._clone(i for i in self._items if _item_matches_all(i, kwargs))

    def exclude(self, *args: object, **kwargs: Any) -> Self:
        self._reject_q_objects(args)
        # Like Django, exclude(a=1, b=2) drops only items matching all lookups.
        if not kwargs:
            return self
        return self._clone(i for i in self._items if not _item_matches_all(i, kwargs))

    def order_by(self, *fields: str) -> Self:
        items = list(self._items)
        # Stable sorts applied right to left give multi-key ordering.
        for field in reversed(fields):
            name = field.removeprefix("-")
            items.sort(key=lambda o: getattr(o, name), reverse=field.startswith("-"))
        clone = self._clone(items)
        clone.query.order_by = list(fields)
        return clone

    def distinct(self, *fields: str) -> Self:
        return self

    def count(self) -> int:
        return len(self._items)

    def get(self, **kwargs: Any) -> Any:
        matches = list(self.filter(**kwargs))
        if not matches:
            raise self.model.DoesNotExist()
        if len(matches) > 1:
            raise self.model.MultipleObjectsReturned()
        return matches[0]

    def __len__(self) -> int:
        return len(self._items)

    def __iter__(self) -> Iterator[Any]:
        return iter(self._items)

    def __getitem__(self, key: int | slice) -> Any:
        return self._items[key]
