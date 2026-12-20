
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from core.freeipa.group import FreeIPAGroup
from core.tests.utils_test_data import login_as_freeipa, make_freeipa_user, patch_freeipa_users


class GroupDetailRendersChatChannelsTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.enterContext(patch_freeipa_users(make_freeipa_user("admin")))
        login_as_freeipa(self.client, "admin")

    def test_group_detail_renders_chat_channels_links(self) -> None:
        group = FreeIPAGroup(
            "fas1",
            {
                "cn": ["fas1"],
                "description": ["FAS Group 1"],
                "member_user": [],
                "member_group": [],
                "membermanager_user": [],
                "membermanager_group": [],
                "fasircchannel": [
                    "irc://#dev",
                    "matrix://matrix.org/#almalinux",
                    "mattermost://chat.almalinux.org/almalinux/channels/general",
                    "mattermost://channels/atomicsig",
                ],
                "objectclass": ["fasgroup"],
            },
        )

        with (
            patch("core.freeipa.group.FreeIPAGroup.get", return_value=group),
            patch("core.freeipa.agreement.FreeIPAFASAgreement.all", return_value=[]),
        ):
            resp = self.client.get("/group/fas1/")
            info_resp = self.client.get(reverse("api-group-detail-info", args=["fas1"]))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "data-group-detail-root")
        self.assertContains(resp, reverse("api-group-detail-info", args=["fas1"]))
        self.assertContains(resp, 'data-group-detail-chat-irc-default-server="irc.libera.chat"')
        self.assertContains(resp, 'data-group-detail-chat-matrix-default-server="matrix.org"')
        self.assertContains(resp, 'data-group-detail-chat-mattermost-default-server="chat.almalinux.org"')
        self.assertContains(resp, 'data-group-detail-chat-mattermost-default-team="almalinux"')
        self.assertContains(resp, 'data-group-detail-chat-matrix-to-args="web-instance[element.io]=app.element.io"')
        self.assertEqual(info_resp.status_code, 200)
        self.assertEqual(
            info_resp.json()["group"]["fas_irc_channels"],
            [
                "irc://#dev",
                "matrix://matrix.org/#almalinux",
                "mattermost://chat.almalinux.org/almalinux/channels/general",
                "mattermost://channels/atomicsig",
            ],
        )
