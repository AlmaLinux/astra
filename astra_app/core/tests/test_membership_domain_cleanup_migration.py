from typing import override

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from core.tests.utils_test_data import migrate_to_latest


class MembershipDomainCleanupMigrationTests(TransactionTestCase):
    migrate_from = [("core", "0124_organization_sponsorship_renewal_approved_email_template")]
    migrate_to = [("core", "0125_membership_domain_cleanup")]

    @override
    def setUp(self) -> None:
        super().setUp()
        self.addCleanup(migrate_to_latest)
        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_from)
        old_apps = executor.loader.project_state(self.migrate_from).apps

        organization_model = old_apps.get_model("core", "Organization")
        self.mixed_case = organization_model.objects.create(name="Mixed Case Org", representative="JDoe")
        self.lowercase = organization_model.objects.create(name="Lowercase Org", representative="alice")
        self.template = old_apps.get_model("post_office", "EmailTemplate").objects.create(
            name="token-link-test",
            subject="Your link",
            content="Valid until {{ valid_until_utc }} UTC.",
            html_content="<p>Valid until {{ valid_until_utc }} UTC.</p>",
        )

        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_to)
        self.new_apps = executor.loader.project_state(self.migrate_to).apps

    def test_representatives_are_lowercased(self) -> None:
        organization_model = self.new_apps.get_model("core", "Organization")
        self.assertEqual(organization_model.objects.get(pk=self.mixed_case.pk).representative, "jdoe")
        self.assertEqual(organization_model.objects.get(pk=self.lowercase.pk).representative, "alice")

    def test_token_expiry_is_no_longer_followed_by_a_second_utc(self) -> None:
        template = self.new_apps.get_model("post_office", "EmailTemplate").objects.get(pk=self.template.pk)
        self.assertEqual(template.content, "Valid until {{ valid_until_utc }}.")
        self.assertEqual(template.html_content, "<p>Valid until {{ valid_until_utc }}.</p>")
