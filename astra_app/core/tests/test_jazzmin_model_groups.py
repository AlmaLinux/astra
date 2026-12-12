import re
from unittest.mock import patch

from django.contrib import admin
from django.test import TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser


class AdminSideMenuGroupTests(TestCase):
    """The admin sidebar regroups models by task instead of by Django app."""

    def setUp(self) -> None:
        super().setUp()
        session = self.client.session
        session["_freeipa_username"] = "alice"
        session.save()
        patcher = patch(
            "core.freeipa.user.FreeIPAUser.get",
            return_value=FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]}),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _sidebar_sections(self) -> list[tuple[str, list[str]]]:
        html = self.client.get(reverse("admin:index")).content.decode()
        sidebar = html[html.index('id="jazzy-sidebar"') :]
        sidebar = sidebar[: sidebar.index("</aside>")]
        sections: list[tuple[str, list[str]]] = []
        for match in re.finditer(r'<li class="nav-header">([^<]*)</li>|<a href="(/admin/[^"]+)"', sidebar):
            header, href = match.groups()
            if header is not None:
                sections.append((header.replace("&amp;", "&"), []))
            elif sections:
                sections[-1][1].append(href)
        return sections

    def test_grouped_sections_come_first_and_every_model_is_listed_once(self) -> None:
        sections = self._sidebar_sections()

        def changelist(label: str) -> str:
            return reverse(f"admin:{label.replace('.', '_')}_changelist")

        self.assertEqual(
            [name for name, _ in sections[:5]],
            ["Users & Groups", "Elections", "Importers", "Membership Config", "Settings"],
        )
        self.assertEqual(
            sections[0][1],
            [
                changelist(label)
                for label in (
                    "auth.ipauser",
                    "auth.ipagroup",
                    "core.organization",
                    "core.accountdeletionrequest",
                    "core.membershipterminationfeedback",
                )
            ],
        )
        self.assertIn(changelist("core.membership"), dict(sections)["Membership Config"])

        # Models outside the configured groups keep their app's section, and nothing is listed twice.
        listed = [href for _, hrefs in sections for href in hrefs]
        self.assertEqual(len(listed), len(set(listed)))
        registered = {
            changelist(f"{model._meta.app_label}.{model._meta.model_name}") for model in admin.site._registry
        }
        self.assertEqual(set(listed), registered)
