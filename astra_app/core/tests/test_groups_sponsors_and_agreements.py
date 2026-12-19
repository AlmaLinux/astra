
from unittest.mock import patch

from django.contrib.sessions.middleware import SessionMiddleware
from django.test import TestCase

from core import views_users
from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser


class GroupsSponsorsAndAgreementsTests(TestCase):
    def _add_session_and_messages(self, request):
        SessionMiddleware(lambda r: None).process_request(request)
        request.session.save()
        return request

    def test_profile_groups_include_role_with_sponsor_precedence(self):
        fu = FreeIPAUser(
            "alice",
            {"uid": ["alice"], "mail": ["a@example.org"], "displayname": ["Alice User"], "memberof_group": ["g1", "g2"]},
        )

        g1 = FreeIPAGroup("g1", {"member_user": ["alice"], "objectclass": ["fasgroup"]})
        g2 = FreeIPAGroup(
            "g2", {"member_user": ["alice"], "membermanager_user": ["alice"], "objectclass": ["fasgroup"]}
        )

        with patch("core.views_users.FreeIPAGroup.all", autospec=True, return_value=[g1, g2]):
            with patch("core.views_users.has_enabled_agreements", autospec=True, return_value=False):
                ctx = views_users._profile_context_for_user(
                    fu=fu,
                    is_self=True,
                    viewer_is_membership_committee=False,
                )

        groups = ctx["groups"]
        self.assertEqual([g["cn"] for g in groups], ["g1", "g2"])
        roles = {g["cn"]: g["role"] for g in groups}
        self.assertEqual(roles["g1"], "member")
        self.assertEqual(roles["g2"], "sponsor")
