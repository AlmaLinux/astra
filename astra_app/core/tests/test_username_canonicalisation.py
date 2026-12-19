import datetime
from unittest.mock import patch

from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import RequestFactory, TestCase, TransactionTestCase
from python_freeipa import exceptions

from core.freeipa.auth_backend import FreeIPAAuthBackend
from core.models import (
    AccountInvitation,
    Candidate,
    Election,
    ElectionRoll,
    FreeIPAPermissionGrant,
    Membership,
    MembershipLog,
    Organization,
    VotingCredential,
)
from core.tests.utils_test_data import (
    FAR_FUTURE,
    ensure_membership_type,
    migrate_to_latest,
    request_with_session,
)


class UsernameCanonicalisationTests(TestCase):
    """FreeIPA user names are lowercase; every write path must store them that way."""

    def setUp(self) -> None:
        super().setUp()
        self.individual = ensure_membership_type("individual")
        now = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
        self.election = Election.objects.create(
            name="E", description="", start_datetime=now, end_datetime=now + datetime.timedelta(days=7)
        )

    def test_save_stores_every_username_column_lowercase(self) -> None:
        organization = Organization.objects.create(name="Acme", representative=" Rep1 ")
        membership = Membership.objects.create(
            target_username="Alice", membership_type=self.individual, expires_at=FAR_FUTURE
        )
        log = MembershipLog.objects.create(
            actor_username="Reviewer",
            target_username="Alice",
            membership_type=self.individual,
            action=MembershipLog.Action.requested,
        )
        invitation = AccountInvitation.objects.create(email="a@example.com", invited_by_username="Reviewer")
        candidate = Candidate.objects.create(election=self.election, freeipa_username="Bob", nominated_by="Carol")
        credential = VotingCredential.objects.create(
            election=self.election, public_id="p1", freeipa_username="Bob", weight=1
        )
        roll = ElectionRoll.objects.create(election=self.election, freeipa_username="Bob")
        grant = FreeIPAPermissionGrant.objects.create(
            principal_type=FreeIPAPermissionGrant.PrincipalType.user,
            principal_name="Dave",
            permission="astra.add_membership",
        )

        stored = {
            "representative": Organization.objects.get(pk=organization.pk).representative,
            "membership": Membership.objects.get(pk=membership.pk).target_username,
            "log": MembershipLog.objects.values_list("actor_username", "target_username").get(pk=log.pk),
            "invitation": AccountInvitation.objects.get(pk=invitation.pk).invited_by_username,
            "candidate": Candidate.objects.values_list("freeipa_username", "nominated_by").get(pk=candidate.pk),
            "credential": VotingCredential.objects.get(pk=credential.pk).freeipa_username,
            "roll": ElectionRoll.objects.get(pk=roll.pk).freeipa_username,
            "grant": FreeIPAPermissionGrant.objects.get(pk=grant.pk).principal_name,
        }
        self.assertEqual(
            stored,
            {
                "representative": "rep1",
                "membership": "alice",
                "log": ("reviewer", "alice"),
                "invitation": "reviewer",
                "candidate": ("bob", "carol"),
                "credential": "bob",
                "roll": "bob",
                "grant": "dave",
            },
        )

    def test_update_and_bulk_create_store_lowercase_too(self) -> None:
        Membership.objects.create(target_username="alice", membership_type=self.individual, expires_at=FAR_FUTURE)
        Membership.objects.update(target_username="Alice2")
        Membership.objects.bulk_create(
            [Membership(target_username="Bob", membership_type=self.individual, expires_at=FAR_FUTURE)]
        )

        self.assertCountEqual(Membership.objects.values_list("target_username", flat=True), ["alice2", "bob"])

    def test_lookups_find_the_user_whatever_case_the_caller_typed(self) -> None:
        Organization.objects.create(name="Acme", representative="rep1")

        self.assertTrue(Organization.objects.filter(representative="Rep1").exists())

    def test_database_rejects_mixed_case_written_around_the_orm(self) -> None:
        Organization.objects.create(name="Acme", representative="rep1")
        membership = Membership.objects.create(
            target_username="alice", membership_type=self.individual, expires_at=FAR_FUTURE
        )

        for table, column, pk in (
            ("core_organization", "representative", Organization.objects.get().pk),
            ("core_membership", "target_username", membership.pk),
        ):
            with self.subTest(column=column), self.assertRaises(IntegrityError), transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute(f"UPDATE {table} SET {column} = 'MixedCase' WHERE id = %s", [pk])

    def test_expired_password_form_is_prefilled_with_the_canonical_username(self) -> None:
        request = request_with_session(RequestFactory().post("/login/"))

        with patch("core.freeipa.auth_backend._get_freeipa_client", side_effect=exceptions.PasswordExpired):
            FreeIPAAuthBackend().authenticate(request, username="Alice", password="secret")

        self.assertEqual(request.session["_freeipa_pwexp_username"], "alice")


class UsernameCanonicalisationMigrationTests(TransactionTestCase):
    """The migration lowercases rows that predate the constraint instead of failing on them."""

    migrate_from = [("core", "0136_membershiplog_expired_action")]
    migrate_to = [("core", "0137_lowercase_stored_usernames")]

    def test_mixed_case_rows_are_lowercased(self) -> None:
        self.addCleanup(migrate_to_latest)
        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_from)
        old_apps = executor.loader.project_state(self.migrate_from).apps
        category = old_apps.get_model("core", "MembershipTypeCategory").objects.get_or_create(
            name="individual", defaults={"is_individual": True}
        )[0]
        membership_type = old_apps.get_model("core", "MembershipType").objects.update_or_create(
            code="individual", defaults={"name": "Individual", "category": category}
        )[0]
        organization = old_apps.get_model("core", "Organization").objects.create(name="Acme", representative="Rep1")
        membership = old_apps.get_model("core", "Membership").objects.create(
            target_username=" Alice", membership_type=membership_type, expires_at=FAR_FUTURE
        )

        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_to)
        new_apps = executor.loader.project_state(self.migrate_to).apps

        self.assertEqual(new_apps.get_model("core", "Organization").objects.get(pk=organization.pk).representative, "rep1")
        self.assertEqual(new_apps.get_model("core", "Membership").objects.get(pk=membership.pk).target_username, "alice")
