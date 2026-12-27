"""The signed-in shell: which sidebar entry each page highlights, and the page titles in its header."""

from html.parser import HTMLParser
from typing import override
from unittest.mock import patch

from django.conf import settings
from django.template.loader import render_to_string
from django.test import RequestFactory, TestCase
from django.urls import resolve, reverse

from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.models import FreeIPAPermissionGrant, MembershipRequest, Organization
from core.permissions import (
    ASTRA_ADD_MEMBERSHIP,
    ASTRA_ADD_SEND_MAIL,
    ASTRA_VIEW_MEMBERSHIP,
    ASTRA_VIEW_USER_DIRECTORY,
)
from core.tests.utils_test_data import (
    ensure_core_categories,
    ensure_membership_type,
    grant_permission,
    login_as_freeipa,
    make_freeipa_user,
    patch_freeipa_groups,
    patch_freeipa_users,
)


class _ShellParser(HTMLParser):
    """Collects the active sidebar links, the h1 texts and the page header's links."""

    def __init__(self) -> None:
        super().__init__()
        self.active_top: list[str] = []
        self.active_sub: list[str] = []
        self.headings: list[str] = []
        self.header_links: list[tuple[str, str]] = []
        self._lists: list[str] = []
        self._active: list[str] | None = None
        self._heading = False
        self._header_depth = 0
        self._href: str | None = None
        self._text = ""

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        classes = (attributes.get("class") or "").split()
        if tag == "ul" and ("sidebar-menu" in classes or self._lists):
            self._lists.append(tag)
        elif tag == "div":
            if self._header_depth or "app-content-header" in classes:
                self._header_depth += 1
        elif tag == "a" and self._lists and "active" in classes:
            self._active = self.active_top if len(self._lists) == 1 else self.active_sub
            self._text = ""
        elif tag == "a" and self._header_depth:
            self._href = attributes.get("href") or ""
            self._text = ""
        elif tag == "h1":
            self._heading = True
            self._text = ""

    @override
    def handle_data(self, data: str) -> None:
        self._text += data

    @override
    def handle_endtag(self, tag: str) -> None:
        text = " ".join(self._text.split())
        if tag == "ul" and self._lists:
            self._lists.pop()
        elif tag == "div" and self._header_depth:
            self._header_depth -= 1
        elif tag == "a" and self._active is not None:
            # Entries may end in a count badge.
            self._active.append(text.rstrip("0123456789 "))
            self._active = None
        elif tag == "a" and self._href is not None:
            self.header_links.append((text, self._href))
            self._href = None
        elif tag == "h1" and self._heading:
            self.headings.append(text)
            self._heading = False


def _parse(html: str) -> _ShellParser:
    parser = _ShellParser()
    parser.feed(html)
    return parser


class _ShellTestCase(TestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        committee = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        for permission in (
            ASTRA_ADD_MEMBERSHIP,
            ASTRA_VIEW_MEMBERSHIP,
            ASTRA_ADD_SEND_MAIL,
            ASTRA_VIEW_USER_DIRECTORY,
        ):
            grant_permission(committee, permission, principal_type=FreeIPAPermissionGrant.PrincipalType.group)
        grant_permission(
            "membership-viewers", ASTRA_VIEW_MEMBERSHIP, principal_type=FreeIPAPermissionGrant.PrincipalType.group
        )
        self.committee = make_freeipa_user("reviewer", email="reviewer@example.com", groups=[committee])
        self.viewer = make_freeipa_user("viewer", email="viewer@example.com", groups=["membership-viewers"])
        self.member = make_freeipa_user("alice", email="alice@example.com")
        users = patch_freeipa_users(self.committee, self.viewer, self.member)
        users.start()
        self.addCleanup(users.stop)

    def page(self, user: FreeIPAUser, path: str) -> _ShellParser:
        login_as_freeipa(self.client, user.username)
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        return _parse(response.content.decode())


class SidebarActiveEntryTests(_ShellTestCase):
    def _assert_entries(self, user: FreeIPAUser, expected: dict[str, tuple[str, str | None]]) -> None:
        """Render base.html as the page at each path would, without that page's own data."""
        for path, (entry, sub_entry) in expected.items():
            with self.subTest(path=path, user=user.username):
                request = RequestFactory().get(path)
                request.user = user
                request.resolver_match = resolve(path)
                page = _parse(render_to_string("core/base.html", request=request))
                self.assertEqual(page.active_top, [entry] if entry else [])
                self.assertEqual(page.active_sub, [sub_entry] if sub_entry else [])

    def test_my_profile_pages(self) -> None:
        self._assert_entries(
            self.member,
            {
                path: ("My Profile", None)
                for path in (
                    "/user/alice/",
                    "/settings/",
                    "/settings/emails/validate/",
                    "/membership/request/",
                )
            },
        )

    def test_group_pages(self) -> None:
        self._assert_entries(
            self.member,
            {path: ("Groups", None) for path in ("/groups/", "/group/infra/", "/group/infra/edit/")},
        )

    def test_organization_pages(self) -> None:
        self._assert_entries(
            self.member,
            {
                path: ("Organizations", None)
                for path in (
                    "/organizations/",
                    "/organizations/create/",
                    "/organizations/claim/token/",
                    "/organization/1/",
                    "/organization/1/edit/",
                    "/organization/1/membership/request/",
                )
            },
        )

    def test_election_pages(self) -> None:
        self._assert_entries(
            self.member,
            {
                path: ("Elections", None)
                for path in (
                    "/elections/",
                    "/elections/1/",
                    "/elections/1/vote/",
                    "/elections/0/edit/",
                    "/elections/1/edit/",
                    "/elections/1/audit/",
                    "/elections/ballot/verify/",
                    "/elections/reports/turnout/",
                    "/elections/algorithm/",
                    "/elections/algorithm/1.0/",
                )
            },
        )

    def test_committee_pages(self) -> None:
        section = "Membership Management"
        self._assert_entries(
            self.committee,
            {
                "/membership/requests/": (section, "Requests"),
                "/membership/request/1/": (section, "Requests"),
                "/membership/account-invitations/": (section, "Invitations"),
                "/membership/account-invitations/upload/": (section, "Invitations"),
                "/membership/sponsors/": (section, "Sponsors"),
                "/membership/log/": (section, "Audit Log"),
                "/membership/minutes/": (section, "Minutes Generator"),
                "/membership/stats/": (section, "Statistics"),
                "/email-tools/send-mail/": ("Mail Tools", "Send Mail"),
                "/email-tools/templates/": ("Mail Tools", "Templates"),
                "/email-tools/templates/new/": ("Mail Tools", "Templates"),
                "/email-tools/templates/1/": ("Mail Tools", "Templates"),
                "/email-tools/images/": ("Mail Tools", "Images"),
                "/users/": ("Users", None),
                "/user/reviewer/": ("My Profile", None),
            },
        )

    def test_a_request_is_the_viewers_own_business_without_the_committee_menu(self) -> None:
        self._assert_entries(self.member, {"/membership/request/1/": ("My Profile", None)})
        # A view-only reviewer has the menu but no Requests entry in it.
        self._assert_entries(self.viewer, {"/membership/request/1/": ("Membership Management", None)})

    def test_pages_outside_the_menu_highlight_nothing(self) -> None:
        self._assert_entries(
            self.member,
            {path: ("", None) for path in ("/user/reviewer/", "/privacy-policy/", "/agreements/coc/")},
        )


class PageHeaderTitleTests(_ShellTestCase):
    """Titles the server knows are in the page header, so they're there while loading and after a load error."""

    @override
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        ensure_membership_type("individual")
        ensure_membership_type("mirror")

    def test_group_detail(self) -> None:
        group = FreeIPAGroup("infra", {"cn": ["infra"], "objectclass": ["fasgroup"]})
        with patch_freeipa_groups(group):
            page = self.page(self.member, reverse("group-detail", args=["infra"]))

        self.assertEqual(page.headings, ["infra"])

    def test_membership_request_form(self) -> None:
        with (
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
            patch("core.views_membership.user.block_action_without_country_code", return_value=None),
        ):
            page = self.page(self.member, reverse("membership-request"))

        self.assertEqual(page.headings, ["Request Membership"])

    def test_membership_request_detail(self) -> None:
        own = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")
        organization = Organization.objects.create(name="Acme", representative="alice")
        for_organization = MembershipRequest.objects.create(
            requested_organization=organization, membership_type_id="mirror"
        )
        own_url = reverse("membership-request-detail", args=[own.pk])

        for user, url, title, back_link, sidebar in (
            (
                self.committee,
                own_url,
                f"Membership Request #{own.pk}",
                ("Back to requests", reverse("membership-requests")),
                "Membership Management",
            ),
            (
                self.member,
                own_url,
                f"Your Membership Request #{own.pk}",
                ("Back to profile", reverse("user-profile", args=["alice"])),
                "My Profile",
            ),
            (
                self.member,
                reverse("membership-request-detail", args=[for_organization.pk]),
                f"Your Membership Request #{for_organization.pk}",
                ("Back to organization", reverse("organization-detail", args=[organization.pk])),
                "My Profile",
            ),
        ):
            with self.subTest(title=title, user=user.username):
                page = self.page(user, url)
                self.assertEqual(page.headings, [title])
                self.assertEqual(page.header_links, [back_link])
                self.assertEqual(page.active_top, [sidebar])
