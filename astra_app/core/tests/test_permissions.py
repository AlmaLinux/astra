from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.permissions import (
    ASTRA_ADD_MEMBERSHIP,
    ASTRA_CHANGE_MEMBERSHIP,
    ASTRA_DELETE_MEMBERSHIP,
    _has_permission,
    membership_review_permissions,
)
from core.tests.utils_test_data import grant_permission, login_as_freeipa, make_freeipa_user, patch_freeipa_users


class _RaisesRuntimeErrorUser:
    def has_perm(self, permission: str) -> bool:
        raise RuntimeError("boom")


class _NoHasPermUser:
    pass


class _GrantedPermissionUser:
    def __init__(self, granted_permissions: set[str]) -> None:
        self.granted_permissions = granted_permissions

    def has_perm(self, permission: str) -> bool:
        return permission in self.granted_permissions


class PermissionHelpersTests(SimpleTestCase):
    def test_has_permission_logs_unexpected_exception_and_returns_false(self) -> None:
        user = _RaisesRuntimeErrorUser()

        with self.assertLogs("core.permissions", level="ERROR") as log_capture:
            allowed = _has_permission(user=user, permission="astra.view_membership")

        self.assertEqual(allowed, False)
        self.assertTrue(any("Unexpected error in _has_permission" in line for line in log_capture.output))

    def test_has_permission_handles_user_like_stub_without_logging(self) -> None:
        user = _NoHasPermUser()

        with self.assertNoLogs("core.permissions", level="ERROR"):
            allowed = _has_permission(user=user, permission="astra.view_membership")

        self.assertEqual(allowed, False)

    def test_membership_review_permissions_manage_permission_implies_membership_can_view(self) -> None:
        for permission in (ASTRA_ADD_MEMBERSHIP, ASTRA_CHANGE_MEMBERSHIP, ASTRA_DELETE_MEMBERSHIP):
            permissions = membership_review_permissions(user=_GrantedPermissionUser({permission}))

            self.assertTrue(permissions["membership_can_view"], msg=permission)


class FreeIPAUserPermissionQueryTests(TestCase):
    @staticmethod
    def _grant_queries(queries: CaptureQueriesContext) -> list[str]:
        return [q["sql"] for q in queries if "core_freeipapermissiongrant" in q["sql"]]

    def test_repeated_has_perm_queries_the_grants_once(self) -> None:
        # One query for the user's grants and one for their groups' grants.
        grant_permission("alice", ASTRA_ADD_MEMBERSHIP)
        user = make_freeipa_user("alice", groups=["reviewers"])

        with CaptureQueriesContext(connection) as queries:
            results = [user.has_perm(ASTRA_ADD_MEMBERSHIP) for _ in range(5)]
            results.append(user.has_perm(ASTRA_DELETE_MEMBERSHIP))

        self.assertEqual(results, [True] * 5 + [False])
        self.assertEqual(len(self._grant_queries(queries)), 2)

    def test_rendering_a_page_shell_queries_the_grants_once(self) -> None:
        user = make_freeipa_user("alice", groups=["reviewers"])
        login_as_freeipa(self.client, "alice")

        with patch_freeipa_users(user), CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse("privacy-policy"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self._grant_queries(queries)), 2, self._grant_queries(queries))
