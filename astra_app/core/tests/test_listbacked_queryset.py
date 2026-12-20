from django.test import TestCase

from core.listbacked_queryset import _ListBackedQuerySet
from core.models import IPAGroup


class ListBackedQuerySetTests(TestCase):
    def test_filter_pk_in_returns_selected_items(self):
        a = IPAGroup(cn="g-a", description="", fas_url="", fas_mailing_list="", fas_discussion_url="", fas_group=False)
        b = IPAGroup(cn="g-b", description="", fas_url="", fas_mailing_list="", fas_discussion_url="", fas_group=False)
        c = IPAGroup(cn="g-c", description="", fas_url="", fas_mailing_list="", fas_discussion_url="", fas_group=False)

        qs = _ListBackedQuerySet(IPAGroup, [a, b, c])
        # Admin sends pk__in with list of pks (for our models cn acts as pk)
        filtered = list(qs.filter(pk__in=["g-a", "g-c"]))
        self.assertEqual([i.cn for i in filtered], ["g-a", "g-c"])

    def _make_groups(self):
        a = IPAGroup(cn="g-a", description="aaa", fas_url="", fas_mailing_list="", fas_discussion_url="", fas_group=False)
        b = IPAGroup(cn="g-b", description="bbb", fas_url="", fas_mailing_list="", fas_discussion_url="", fas_group=False)
        c = IPAGroup(cn="g-c", description="ccc", fas_url="", fas_mailing_list="", fas_discussion_url="", fas_group=False)
        return a, b, c

    def test_count_and_len(self):
        a, b, c = self._make_groups()
        qs = _ListBackedQuerySet(IPAGroup, [a, b, c])
        self.assertEqual(qs.count(), 3)
        self.assertEqual(len(qs), 3)

    def test_order_by_asc_and_desc(self):
        a, b, c = self._make_groups()
        qs = _ListBackedQuerySet(IPAGroup, [b, c, a])
        asc = list(qs.order_by("cn"))
        self.assertEqual([i.cn for i in asc], ["g-a", "g-b", "g-c"])

        desc = list(qs.order_by("-cn"))
        self.assertEqual([i.cn for i in desc], ["g-c", "g-b", "g-a"])

    def test_chain_filter_and_order(self):
        a, b, c = self._make_groups()
        qs = _ListBackedQuerySet(IPAGroup, [a, b, c])
        result = list(qs.filter(cn__in=["g-a", "g-c"]).order_by("-cn"))
        self.assertEqual([i.cn for i in result], ["g-c", "g-a"])

    def test_slice_and_index(self):
        a, b, c = self._make_groups()
        qs = _ListBackedQuerySet(IPAGroup, [a, b, c])
        self.assertEqual(qs[0].cn, "g-a")
        slice_list = qs[1:3]
        self.assertEqual([i.cn for i in slice_list], ["g-b", "g-c"])

    def test_get_single_and_exceptions(self):
        a, b, c = self._make_groups()
        qs = _ListBackedQuerySet(IPAGroup, [a, b, c])
        found = qs.get(cn="g-b")
        self.assertEqual(found.cn, "g-b")

        with self.assertRaises(IPAGroup.DoesNotExist):
            qs.get(cn="no-such")

        # Duplicate cn should trigger MultipleObjectsReturned
        dup = IPAGroup(cn="g-b", description="dup", fas_url="", fas_mailing_list="", fas_discussion_url="", fas_group=False)
        qs2 = _ListBackedQuerySet(IPAGroup, [a, b, dup])
        with self.assertRaises(IPAGroup.MultipleObjectsReturned):
            qs2.get(cn="g-b")

    def test_select_related_and_clone_preserve_query(self):
        a, b, c = self._make_groups()
        qs = _ListBackedQuerySet(IPAGroup, [a, b, c])
        qs2 = qs.select_related("dummy")
        self.assertTrue(qs2.query.select_related)
        clone = qs2._clone()
        self.assertTrue(clone.query.select_related)

    def test_distinct_and_filter_no_kwargs(self):
        a, b, c = self._make_groups()
        qs = _ListBackedQuerySet(IPAGroup, [a, b, c])
        self.assertIs(qs.distinct(), qs)
        # filter with no kwargs returns the same object
        self.assertIs(qs.filter(), qs)

    def test_iteration_and_list_conversion(self):
        a, b, c = self._make_groups()
        qs = _ListBackedQuerySet(IPAGroup, [a, b, c])
        self.assertEqual([i.cn for i in qs], ["g-a", "g-b", "g-c"])

class QuerySetExcludeTests(TestCase):
    """`exclude()` is used by admin list filters (e.g. EmptyFieldListFilter)."""

    def setUp(self):
        a = IPAGroup(cn="g-a", description="aaa", fas_url="", fas_mailing_list="", fas_discussion_url="", fas_group=False)
        b = IPAGroup(cn="g-b", description="bbb", fas_url="", fas_mailing_list="", fas_discussion_url="", fas_group=False)
        c = IPAGroup(cn="g-c", description="ccc", fas_url="", fas_mailing_list="", fas_discussion_url="", fas_group=False)
        self.items = [a, b, c]

    def test_exclude_simple_and_in(self):
        a, b, c = self._make_groups()
        qs = _ListBackedQuerySet(IPAGroup, [a, b, c])
        out = list(qs.exclude(cn="g-b"))
        self.assertEqual([i.cn for i in out], ["g-a", "g-c"])
        out2 = list(qs.exclude(cn__in=["g-a", "g-c"]))
        self.assertEqual([i.cn for i in out2], ["g-b"])

    def test_exclude_with_several_kwargs_drops_only_items_matching_all(self):
        # Django's exclude(a=1, b=2) is NOT (a=1 AND b=2), not NOT a=1 OR NOT b=2.
        a, b, c = self._make_groups()
        qs = _ListBackedQuerySet(IPAGroup, [a, b, c])
        out = list(qs.exclude(cn="g-a", description="bbb"))
        self.assertEqual([i.cn for i in out], ["g-a", "g-b", "g-c"])
        out2 = list(qs.exclude(cn__in=["g-a", "g-b"], description="bbb"))
        self.assertEqual([i.cn for i in out2], ["g-a", "g-c"])

    def _make_groups(self):
        return tuple(self.items)

class ChangeListOrderingContractTests(TestCase):
    """The admin changelist's ordering contract with `_ListBackedQuerySet`.

    Django >= 6.1 replaced `ChangeList._get_deterministic_ordering()` (which only
    inspected model meta) with a `queryset.order_by(*ordering).totally_ordered`
    probe, so the changelist now reads ordering state off the queryset itself.
    A list-backed queryset is an already-materialized sequence, so it is always
    ordered and totally ordered; claiming otherwise makes the admin append
    `-pk` and re-sort the FreeIPA listing we deliberately ordered.
    """

    def _qs(self) -> _ListBackedQuerySet:
        return _ListBackedQuerySet(
            IPAGroup,
            [
                IPAGroup(cn="g-a"),
                IPAGroup(cn="g-b"),
                IPAGroup(cn="g-c"),
            ],
        )

    def test_queryset_reports_itself_as_totally_ordered(self):
        qs = self._qs()
        self.assertTrue(qs.ordered)
        self.assertTrue(qs.totally_ordered)
        self.assertTrue(qs.order_by("cn").totally_ordered)

    def test_order_by_does_not_mutate_the_source_queryset(self):
        # `ChangeList.get_ordering()` reads `queryset.query.order_by` and then
        # probes with `queryset.order_by(...)`; a mutating `order_by()` would
        # make the ordering accumulate across calls.
        qs = self._qs()
        ordered = qs.order_by("-cn")
        self.assertEqual(qs.query.order_by, [])
        self.assertEqual(ordered.query.order_by, ["-cn"])

    def test_select_related_does_not_mutate_the_source_queryset(self):
        qs = self._qs()
        related = qs.select_related("whatever")
        self.assertTrue(related.query.select_related)
        self.assertFalse(qs.query.select_related)
