
import json
from types import SimpleNamespace
from typing import override
from unittest.mock import patch
from urllib.parse import quote

from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django.test import RequestFactory, TestCase
from django.urls import reverse

from core import views_users, views_utils
from core.agreements import AgreementForUser
from core.freeipa.agreement import FreeIPAFASAgreement
from core.freeipa.exceptions import FreeIPAOperationFailed
from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.tests.utils_test_data import make_freeipa_user, patch_freeipa_users, request_with_session
from core.views_settings.agreements import settings_agreement_sign_api
from core.views_settings.shell import settings_detail_api


class AgreementsSelfServiceTests(TestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        # The settings payload asks FreeIPA for the OTP tokens and the password policy; neither is under test here.
        self.enterContext(patch("core.freeipa.user.FreeIPAUser.otp_tokens", autospec=True, return_value=[]))
        self.enterContext(patch("core.forms_security.password_min_length", autospec=True, return_value=None))

    def _packagers_is_a_fas_group(self) -> None:
        packagers = FreeIPAGroup("packagers", {"cn": ["packagers"], "objectclass": ["fasgroup"]})
        self.enterContext(patch("core.freeipa.group.FreeIPAGroup.all", autospec=True, return_value=[packagers]))

    def _auth_user(self, username: str = "alice"):
        return SimpleNamespace(is_authenticated=True, get_username=lambda: username)

    def _settings_detail_request(self, query: str) -> HttpRequest:
        request = request_with_session(RequestFactory().get(f"{reverse('api-settings-detail')}{query}"))
        request.user = self._auth_user("alice")
        return request

    def _settings_payload(self, response: HttpResponse) -> dict[str, object]:
        self.assertEqual(response.status_code, 200)
        return json.loads(response.content)

    def test_user_profile_detail_includes_signed_agreements(self):
        factory = RequestFactory()
        request = factory.get(reverse("api-user-profile-detail", args=["alice"]))
        request.user = self._auth_user("alice")

        fu = FreeIPAUser(
            "alice",
            {"uid": ["alice"], "mail": ["a@example.org"], "givenname": ["Alice"], "sn": ["User"]},
        )

        agreements = [
            FreeIPAFASAgreement(
                "cla",
                {
                    "cn": ["cla"],
                    "ipaenabledflag": ["TRUE"],
                    "memberuser_user": ["alice"],
                    "description": ["CLA text"],
                },
            )
        ]
        agreement_detail = FreeIPAFASAgreement(
            "cla",
            {
                "cn": ["cla"],
                "ipaenabledflag": ["TRUE"],
                "memberuser_user": ["alice"],
                "description": ["CLA text"],
            },
        )

        with (
            patch_freeipa_users(fu),
            patch("core.views_users.FreeIPAGroup.all", autospec=True, return_value=[]),
            patch("core.freeipa.agreement.FreeIPAFASAgreement.all", autospec=True, return_value=agreements),
            patch("core.freeipa.agreement.FreeIPAFASAgreement.get", autospec=True, return_value=agreement_detail),
            patch(
                "core.views_users.membership_review_permissions",
                autospec=True,
                return_value={
                    "membership_can_view": False,
                    "membership_can_add": False,
                    "membership_can_change": False,
                    "membership_can_delete": False,
                },
            ),
        ):
            resp = views_users.user_profile_detail_api(request, "alice")

        self.assertEqual(resp.status_code, 200)
        payload = json.loads(resp.content)
        self.assertEqual(payload["groups"]["agreements"], ["cla"])

    def test_user_profile_detail_shows_missing_required_agreements_for_member_group(self):
        factory = RequestFactory()
        request = factory.get(reverse("api-user-profile-detail", args=["alice"]))
        request.user = self._auth_user("alice")

        fu = FreeIPAUser(
            "alice",
            {"uid": ["alice"], "givenname": ["Alice"], "sn": ["User"], "memberof_group": ["packagers"]},
        )

        # This agreement gates the 'packagers' group and the user has not signed it.
        agreement_data = {
            "cn": ["cla"],
            "ipaenabledflag": ["TRUE"],
            "member_group": ["packagers"],
            "description": ["CLA text"],
        }
        agreement_summary = FreeIPAFASAgreement("cla", agreement_data)
        agreement_full = FreeIPAFASAgreement("cla", agreement_data)

        fas_group = FreeIPAGroup("packagers", {"objectclass": ["fasgroup"]})

        with (
            patch_freeipa_users(fu),
            patch("core.views_users.FreeIPAGroup.all", autospec=True, return_value=[fas_group]),
            patch("core.agreements.FreeIPAFASAgreement.all", autospec=True, return_value=[agreement_summary]),
            patch("core.agreements.FreeIPAFASAgreement.get", autospec=True, return_value=agreement_full),
            patch(
                "core.views_users.membership_review_permissions",
                autospec=True,
                return_value={
                    "membership_can_view": False,
                    "membership_can_add": False,
                    "membership_can_change": False,
                    "membership_can_delete": False,
                },
            ),
        ):
            resp = views_users.user_profile_detail_api(request, "alice")

        self.assertEqual(resp.status_code, 200)
        payload = json.loads(resp.content)
        missing = payload["groups"]["missing_agreements"]
        self.assertEqual(len(missing), 1)
        self.assertEqual(missing[0], {"cn": "cla", "required_by": ["packagers"]})

    def _missing_agreements_seen_by(self, viewer: str, *, sponsor_of: list[str] = (), reviewer: bool = False):
        """What `viewer` is told alice has not signed (alice is in "packagers", which gates "cla")."""
        request = RequestFactory().get(reverse("api-user-profile-detail", args=["alice"]))
        request.user = FreeIPAUser(viewer, {"uid": [viewer], "memberof_group": []})
        alice = FreeIPAUser("alice", {"uid": ["alice"], "givenname": ["Alice"], "memberof_group": ["packagers"]})
        viewer_user = FreeIPAUser(viewer, {"uid": [viewer], "memberof_group": []})
        agreement = FreeIPAFASAgreement(
            "cla", {"cn": ["cla"], "ipaenabledflag": ["TRUE"], "member_group": ["packagers"], "description": ["CLA"]}
        )
        packagers = FreeIPAGroup(
            "packagers",
            {"objectclass": ["fasgroup"], "membermanager_user": [viewer] if "packagers" in sponsor_of else []},
        )
        with (
            patch_freeipa_users(alice, viewer_user),
            patch("core.views_users.FreeIPAGroup.all", autospec=True, return_value=[packagers]),
            patch("core.views_groups.FreeIPAGroup.get", autospec=True, return_value=packagers),
            patch("core.agreements.FreeIPAFASAgreement.all", autospec=True, return_value=[agreement]),
            patch("core.permissions.has_permission", autospec=True, return_value=reviewer),
            patch("core.views_users.membership_review_permissions", autospec=True, return_value={
                "membership_can_view": reviewer, "membership_can_add": False,
                "membership_can_change": False, "membership_can_delete": False,
            }),
        ):
            response = views_users.user_profile_detail_api(request, "alice")
        self.assertEqual(response.status_code, 200)
        return json.loads(response.content)["groups"]["missing_agreements"]

    def test_a_plain_viewer_is_not_told_which_agreements_another_user_has_not_signed(self):
        self.assertEqual(self._missing_agreements_seen_by("bob"), [])

    def test_a_membership_reviewer_sees_the_agreements_another_user_has_not_signed(self):
        self.assertEqual(
            self._missing_agreements_seen_by("reviewer", reviewer=True), [{"cn": "cla", "required_by": ["packagers"]}]
        )

    def test_a_sponsor_of_the_requiring_group_sees_the_agreements_another_user_has_not_signed(self):
        self.assertEqual(
            self._missing_agreements_seen_by("lead", sponsor_of=["packagers"]),
            [{"cn": "cla", "required_by": ["packagers"]}],
        )

    def test_user_profile_detail_reads_the_agreement_list_once_however_many_groups_the_user_is_in(self):
        def agreement_list_reads(group_count: int) -> int:
            group_cns = [f"group{i}" for i in range(group_count)]
            request = RequestFactory().get(reverse("api-user-profile-detail", args=["alice"]))
            request.user = self._auth_user("alice")
            fu = FreeIPAUser("alice", {"uid": ["alice"], "givenname": ["Alice"], "memberof_group": group_cns})
            agreement = FreeIPAFASAgreement(
                "cla",
                {"cn": ["cla"], "ipaenabledflag": ["TRUE"], "member_group": group_cns, "description": ["CLA text"]},
            )
            fas_groups = [FreeIPAGroup(cn, {"objectclass": ["fasgroup"]}) for cn in group_cns]

            with (
                patch_freeipa_users(fu),
                patch("core.views_users.FreeIPAGroup.all", autospec=True, return_value=fas_groups),
                patch(
                    "core.freeipa.agreement.FreeIPAFASAgreement.all", autospec=True, return_value=[agreement]
                ) as agreements_all,
                patch(
                    "core.views_users.membership_review_permissions",
                    autospec=True,
                    return_value={
                        "membership_can_view": False,
                        "membership_can_add": False,
                        "membership_can_change": False,
                        "membership_can_delete": False,
                    },
                ),
            ):
                response = views_users.user_profile_detail_api(request, "alice")

            self.assertEqual(
                json.loads(response.content)["groups"]["missing_agreements"],
                [{"cn": "cla", "required_by": sorted(group_cns)}],
            )
            return agreements_all.call_count

        self.assertEqual(agreement_list_reads(10), agreement_list_reads(1))

    def test_settings_agreements_lists_enabled_agreements(self):
        self._packagers_is_a_fas_group()
        request = self._settings_detail_request("?tab=agreements")

        fu = SimpleNamespace(
            username="alice",
            is_authenticated=True,
            get_username=lambda: "alice",
            groups_list=[],
            full_name="alice",
            _user_data={"uid": ["alice"]},
        )

        agreements = [
            FreeIPAFASAgreement(
                "cla",
                {
                    "cn": ["cla"],
                    "ipaenabledflag": ["TRUE"],
                    "member_group": ["packagers"],
                    "memberuser_user": [],
                    "description": ["CLA text"],
                },
            )
        ]
        agreement_detail = FreeIPAFASAgreement(
            "cla",
            {
                "cn": ["cla"],
                "ipaenabledflag": ["TRUE"],
                # The user isn't in this group yet, but they still must be able to
                # sign agreements ahead of joining.
                "member_group": ["packagers"],
                "memberuser_user": [],
                "description": ["CLA text"],
            },
        )

        with patch_freeipa_users(fu):
            with patch("core.freeipa.agreement.FreeIPAFASAgreement.all", autospec=True, return_value=agreements):
                with patch(
                    "core.freeipa.agreement.FreeIPAFASAgreement.get",
                    autospec=True,
                    return_value=agreement_detail,
                ):
                    resp = settings_detail_api(request)

        payload = self._settings_payload(resp)
        self.assertEqual([agreement["cn"] for agreement in payload["agreements"]["agreements"]], ["cla"])

    def _settings_agreements_of_a_user_without_groups(
        self, *agreements: tuple[str, dict[str, list[str]]], open_cn: str = ""
    ) -> dict[str, object]:
        self._packagers_is_a_fas_group()
        query = f"?tab=agreements&agreement={quote(open_cn)}" if open_cn else "?tab=agreements"
        listed = [
            FreeIPAFASAgreement(cn, {"cn": [cn], "ipaenabledflag": ["TRUE"], **attributes})
            for cn, attributes in agreements
        ]
        with (
            patch_freeipa_users(make_freeipa_user("alice")),
            patch("core.freeipa.agreement.FreeIPAFASAgreement.all", autospec=True, return_value=listed),
        ):
            response = settings_detail_api(self._settings_detail_request(query))
        return self._settings_payload(response)["agreements"]

    def test_settings_requires_an_unsigned_code_of_conduct_whatever_the_groups(self):
        coc = settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN

        payload = self._settings_agreements_of_a_user_without_groups(
            (coc, {}),
            ("packager-terms", {"member_group": ["packagers"]}),
            ("open-terms", {}),
            open_cn=coc,
        )

        self.assertEqual(
            {item["cn"]: item["required"] for item in payload["agreements"]},
            {coc: True, "packager-terms": False, "open-terms": False},
        )
        self.assertTrue(payload["agreement"]["required"])

    def test_settings_does_not_require_a_signed_code_of_conduct(self):
        coc = settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN

        payload = self._settings_agreements_of_a_user_without_groups(
            (coc, {"memberuser_user": ["alice"]}), open_cn=coc
        )

        for item in (payload["agreement"], *payload["agreements"]):
            self.assertEqual((item["signed"], item["required"]), (True, False))

    def test_settings_does_not_list_a_disabled_code_of_conduct(self):
        payload = self._settings_agreements_of_a_user_without_groups(
            (settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN, {"ipaenabledflag": ["FALSE"]}),
            ("open-terms", {}),
        )

        self.assertEqual([(item["cn"], item["required"]) for item in payload["agreements"]], [("open-terms", False)])

    def test_user_profile_lists_an_unsigned_code_of_conduct_only_as_a_required_action(self):
        coc = settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN
        agreement = FreeIPAFASAgreement(coc, {"cn": [coc], "ipaenabledflag": ["TRUE"]})
        request = request_with_session(RequestFactory().get(reverse("api-user-profile-detail", args=["alice"])))
        request.user = self._auth_user("alice")

        with (
            patch_freeipa_users(make_freeipa_user("alice")),
            patch("core.views_users.FreeIPAGroup.all", autospec=True, return_value=[]),
            patch("core.freeipa.agreement.FreeIPAFASAgreement.all", autospec=True, return_value=[agreement]),
            patch(
                "core.views_users.membership_review_permissions",
                autospec=True,
                return_value={
                    "membership_can_view": False,
                    "membership_can_add": False,
                    "membership_can_change": False,
                    "membership_can_delete": False,
                },
            ),
        ):
            response = views_users.user_profile_detail_api(request, "alice")

        payload = json.loads(response.content)
        self.assertEqual(payload["groups"]["missing_agreements"], [])
        self.assertEqual(
            [action.get("agreement_cn") for action in payload["account_setup"]["required_actions"]].count(coc), 1
        )

    def test_settings_agreements_renders_required_for_group_and_danger_not_signed_badge(self):
        self._packagers_is_a_fas_group()
        request = self._settings_detail_request("?tab=agreements")

        fu = SimpleNamespace(
            username="alice",
            is_authenticated=True,
            get_username=lambda: "alice",
            groups_list=[],
            full_name="alice",
            _user_data={"uid": ["alice"]},
        )

        agreements = [
            FreeIPAFASAgreement(
                "cla",
                {
                    "cn": ["cla"],
                    "ipaenabledflag": ["TRUE"],
                    "member_group": ["packagers"],
                    "memberuser_user": [],
                    "description": ["CLA text"],
                },
            )
        ]
        agreement_detail = FreeIPAFASAgreement(
            "cla",
            {
                "cn": ["cla"],
                "ipaenabledflag": ["TRUE"],
                "member_group": ["packagers"],
                "memberuser_user": [],
                "description": ["CLA text"],
            },
        )

        with patch_freeipa_users(fu):
            with patch("core.views_settings.shell.has_enabled_agreements", autospec=True, return_value=True):
                with patch("core.freeipa.agreement.FreeIPAFASAgreement.all", autospec=True, return_value=agreements):
                    with patch(
                        "core.freeipa.agreement.FreeIPAFASAgreement.get",
                        autospec=True,
                        return_value=agreement_detail,
                    ):
                        resp = settings_detail_api(request)

        payload = self._settings_payload(resp)
        self.assertEqual(payload["active_tab"], "agreements")
        self.assertEqual(
            payload["agreements"],
            {
                "agreement": None,
                "agreements": [
                    {
                        "cn": "cla",
                        "groups": ["packagers"],
                        "fas_groups": ["packagers"],
                        "signed": False,
                        "required": False,
                    }
                ],
            },
        )

    def test_settings_agreement_detail_renders_required_for_group_and_danger_not_signed_badge(self):
        self._packagers_is_a_fas_group()
        request = self._settings_detail_request("?tab=agreements&agreement=cla")

        fu = SimpleNamespace(
            username="alice",
            is_authenticated=True,
            get_username=lambda: "alice",
            groups_list=[],
            full_name="alice",
            _user_data={"uid": ["alice"], "fasstatusnote": ["US"]},
        )

        agreement_detail = AgreementForUser(
            cn="cla",
            description="## CLA\n\n<script>alert(1)</script>",
            signed=False,
            applicable=True,
            enabled=True,
            groups=("packagers",),
        )

        with patch_freeipa_users(fu):
            with patch("core.views_settings.shell.has_enabled_agreements", autospec=True, return_value=True):
                with patch(
                    "core.views_settings.shell.list_agreements_for_user",
                    autospec=True,
                    return_value=[agreement_detail],
                ):
                    resp = settings_detail_api(request)

        payload = self._settings_payload(resp)
        self.assertEqual(payload["active_tab"], "agreements")
        self.assertEqual(
            payload["agreements"],
            {
                "agreement": {
                    "cn": "cla",
                    "description_html": "<h2>CLA</h2>\n<p>&lt;script&gt;alert(1)&lt;/script&gt;</p>",
                    "groups": ["packagers"],
                    "fas_groups": ["packagers"],
                    "signed": False,
                    "required": False,
                },
                "agreements": [
                    {
                        "cn": "cla",
                        "groups": ["packagers"],
                        "fas_groups": ["packagers"],
                        "signed": False,
                        "required": False,
                    }
                ],
            },
        )

    def test_settings_agreement_detail_and_sign_post_use_shared_signed_state(self):
        self._packagers_is_a_fas_group()
        factory = RequestFactory()
        detail_request = request_with_session(factory.get("/api/v1/settings/detail?tab=agreements&agreement=cla"))
        detail_request.user = self._auth_user("alice")

        post_request = factory.post(reverse("api-settings-agreement-sign"), data={"cn": "cla"})
        post_request.user = self._auth_user("alice")

        fu = SimpleNamespace(
            username="alice",
            is_authenticated=True,
            get_username=lambda: "alice",
            groups_list=[],
            full_name="alice",
            _user_data={"uid": ["alice"], "fasstatusnote": ["US"]},
        )

        listed_agreement = FreeIPAFASAgreement(
            "cla",
            {
                "cn": ["cla"],
                "ipaenabledflag": ["TRUE"],
                "member_group": ["packagers"],
                "memberuser_user": ["alice"],
                "description": ["CLA text"],
            },
        )
        stale_agreement = FreeIPAFASAgreement(
            "cla",
            {
                "cn": ["cla"],
                "ipaenabledflag": ["TRUE"],
                "member_group": ["packagers"],
                "memberuser_user": [],
                "description": ["CLA text"],
            },
        )

        with (
            patch_freeipa_users(fu),
            patch("core.views_settings.shell.has_enabled_agreements", autospec=True, return_value=True),
            patch("core.views_settings.agreements.has_enabled_agreements", autospec=True, return_value=True),
            patch("core.agreements.FreeIPAFASAgreement.all", autospec=True, return_value=[listed_agreement]),
            patch("core.freeipa.agreement.FreeIPAFASAgreement.get", autospec=True, return_value=stale_agreement),
        ):
            detail_resp = settings_detail_api(detail_request)

            with patch.object(stale_agreement, "add_user", autospec=True) as mocked_add:
                post_resp = settings_agreement_sign_api(post_request)

        self.assertEqual(detail_resp.status_code, 200)
        detail_payload = json.loads(detail_resp.content)
        self.assertTrue(detail_payload["agreements"]["agreement"]["signed"])

        self.assertEqual(post_resp.status_code, 200)
        self.assertEqual(json.loads(post_resp.content), {"ok": True, "already_signed": True})
        mocked_add.assert_not_called()

    def test_settings_agreement_sign_api_signs_agreement(self):
        factory = RequestFactory()
        request = factory.post(reverse("api-settings-agreement-sign"), data={"cn": "cla"})
        request.user = self._auth_user("alice")

        fu = SimpleNamespace(
            username="alice",
            is_authenticated=True,
            get_username=lambda: "alice",
            groups_list=[],
            full_name="alice",
            _user_data={"uid": ["alice"]},
        )

        agreement = FreeIPAFASAgreement(
            "cla",
            {
                "cn": ["cla"],
                "ipaenabledflag": ["TRUE"],
                "member_group": ["packagers"],
                "memberuser_user": [],
                "description": ["CLA text"],
            },
        )

        with patch_freeipa_users(fu):
            with patch("core.views_settings.agreements.has_enabled_agreements", autospec=True, return_value=True):
                with patch("core.freeipa.agreement.FreeIPAFASAgreement.all", autospec=True, return_value=[agreement]):
                    with patch("core.freeipa.agreement.FreeIPAFASAgreement.get", autospec=True, return_value=agreement):
                        with patch.object(agreement, "add_user", autospec=True) as mocked_add:
                            resp = settings_agreement_sign_api(request)

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(json.loads(resp.content), {"ok": True, "already_signed": False})
        mocked_add.assert_called_once_with("alice")

    def test_settings_agreement_sign_api_reports_unexpected_failure(self):
        factory = RequestFactory()
        request = factory.post(reverse("api-settings-agreement-sign"), data={"cn": "cla"})
        request.user = self._auth_user("alice")

        fu = SimpleNamespace(
            username="alice",
            is_authenticated=True,
            get_username=lambda: "alice",
            groups_list=[],
            full_name="alice",
            _user_data={"uid": ["alice"]},
        )
        agreement = FreeIPAFASAgreement(
            "cla",
            {"cn": ["cla"], "ipaenabledflag": ["TRUE"], "memberuser_user": [], "description": ["CLA text"]},
        )

        with (
            patch_freeipa_users(fu),
            patch("core.views_settings.agreements.has_enabled_agreements", autospec=True, return_value=True),
            patch("core.freeipa.agreement.FreeIPAFASAgreement.all", autospec=True, return_value=[agreement]),
            patch("core.freeipa.agreement.FreeIPAFASAgreement.get", autospec=True, return_value=agreement),
            patch.object(agreement, "add_user", autospec=True, side_effect=RuntimeError("boom")),
        ):
            resp = settings_agreement_sign_api(request)

        self.assertEqual(resp.status_code, 500)
        self.assertEqual(
            json.loads(resp.content),
            {"ok": False, "error": "Failed to sign agreement due to an internal error."},
        )

    def test_settings_agreement_sign_api_rejects_unknown_or_disabled_agreements(self):
        factory = RequestFactory()
        fu = SimpleNamespace(
            username="alice",
            is_authenticated=True,
            get_username=lambda: "alice",
            groups_list=[],
            full_name="alice",
            _user_data={"uid": ["alice"]},
        )
        disabled = FreeIPAFASAgreement(
            "cla",
            {"cn": ["cla"], "ipaenabledflag": ["FALSE"], "memberuser_user": [], "description": ["CLA text"]},
        )
        cases = [
            ("agreements disabled", False, None),
            ("unknown agreement", True, None),
            ("disabled agreement", True, disabled),
        ]
        for label, agreements_enabled, fetched in cases:
            with self.subTest(label):
                request = factory.post(reverse("api-settings-agreement-sign"), data={"cn": "cla"})
                request.user = self._auth_user("alice")
                with (
                    patch_freeipa_users(fu),
                    patch("core.views_settings.agreements.has_enabled_agreements", autospec=True, return_value=agreements_enabled),
                    patch("core.views_settings.agreements.get_agreement_for_user", autospec=True, return_value=None),
                    patch("core.freeipa.agreement.FreeIPAFASAgreement.get", autospec=True, return_value=fetched),
                ):
                    resp = settings_agreement_sign_api(request)

                self.assertEqual(resp.status_code, 404)
                self.assertEqual(json.loads(resp.content), {"ok": False, "error": "Agreement not found."})

    def test_settings_agreement_sign_api_asks_freeipa_only_about_listed_agreements(self):
        # Misses are cached per name, so looking up whatever is posted would cost a FreeIPA call per new name.
        fu = make_freeipa_user("alice")
        listed = FreeIPAFASAgreement("cla", {"cn": ["cla"], "ipaenabledflag": ["TRUE"]})

        for posted, expected_status, expected_lookups in (("made-up", 404, []), ("CLA", 200, ["cla"])):
            with self.subTest(posted=posted):
                request = RequestFactory().post(reverse("api-settings-agreement-sign"), data={"cn": posted})
                request.user = self._auth_user("alice")
                with (
                    patch_freeipa_users(fu),
                    patch("core.freeipa.agreement.FreeIPAFASAgreement.all", autospec=True, return_value=[listed]),
                    patch("core.freeipa.agreement.FreeIPAFASAgreement.get", autospec=True, return_value=listed) as get,
                    patch.object(listed, "add_user", autospec=True),
                ):
                    response = settings_agreement_sign_api(request)

                self.assertEqual(response.status_code, expected_status)
                # One spelling, so that casing variants share one cached entry.
                self.assertEqual([call.args[0] for call in get.call_args_list], expected_lookups)

    def test_settings_agreement_sign_api_rejects_non_post(self):
        request = RequestFactory().get(reverse("api-settings-agreement-sign"))
        request.user = self._auth_user("alice")

        resp = settings_agreement_sign_api(request)

        self.assertEqual(resp.status_code, 405)
        self.assertEqual(json.loads(resp.content), {"ok": False, "error": "Method not allowed."})

    def test_settings_agreements_post_duplicate_add_rechecks_signed_state(self):
        factory = RequestFactory()
        request = factory.post(reverse("api-settings-agreement-sign"), data={"cn": "cla"})
        request.user = self._auth_user("alice")

        fu = SimpleNamespace(
            username="alice",
            is_authenticated=True,
            get_username=lambda: "alice",
            groups_list=[],
            full_name="alice",
            _user_data={"uid": ["alice"]},
        )

        shared_unsigned = AgreementForUser(
            cn="cla",
            description="CLA text",
            signed=False,
            applicable=True,
            enabled=True,
            groups=("packagers",),
        )
        stale_agreement = FreeIPAFASAgreement(
            "cla",
            {
                "cn": ["cla"],
                "ipaenabledflag": ["TRUE"],
                "member_group": ["packagers"],
                "memberuser_user": [],
                "description": ["CLA text"],
            },
        )
        signed_agreement = FreeIPAFASAgreement(
            "cla",
            {
                "cn": ["cla"],
                "ipaenabledflag": ["TRUE"],
                "member_group": ["packagers"],
                "memberuser_user": ["alice"],
                "description": ["CLA text"],
            },
        )

        with (
            patch_freeipa_users(fu),
            patch("core.views_settings.agreements.has_enabled_agreements", autospec=True, return_value=True),
            patch("core.views_settings.agreements.get_agreement_for_user", autospec=True, return_value=shared_unsigned),
            patch(
                "core.freeipa.agreement.FreeIPAFASAgreement.get",
                autospec=True,
                side_effect=[stale_agreement, signed_agreement],
            ) as mocked_get,
            patch.object(
                stale_agreement,
                "add_user",
                autospec=True,
                side_effect=FreeIPAOperationFailed(
                    "FreeIPA fasagreement_add_user did not persist (agreement=cla user=alice)"
                ),
            ) as mocked_add,
        ):
            resp = settings_agreement_sign_api(request)

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(json.loads(resp.content), {"ok": True, "already_signed": True})
        self.assertEqual(mocked_get.call_count, 2)
        mocked_add.assert_called_once_with("alice")

    def test_mixed_case_session_username_uses_signed_coc_state_across_settings_post_and_gate(self):
        factory = RequestFactory()

        detail_request = factory.get("/api/v1/settings/detail?tab=agreements&agreement=cla")
        request_with_session(detail_request)
        detail_request.session["_freeipa_username"] = "Linuxmonger"
        detail_request.user = self._auth_user("linuxmonger")

        post_request = factory.post(reverse("api-settings-agreement-sign"), data={"cn": "cla"})
        request_with_session(post_request)
        post_request.session["_freeipa_username"] = "Linuxmonger"
        post_request.user = self._auth_user("linuxmonger")

        gate_request = factory.get("/membership/request/")
        request_with_session(gate_request)
        gate_request.session["_freeipa_username"] = "Linuxmonger"
        gate_request.user = self._auth_user("linuxmonger")

        fu = SimpleNamespace(
            username="linuxmonger",
            is_authenticated=True,
            get_username=lambda: "linuxmonger",
            groups_list=[],
            full_name="linuxmonger",
            _user_data={"uid": ["linuxmonger"], "fasstatusnote": ["US"]},
        )

        agreement = FreeIPAFASAgreement(
            "cla",
            {
                "cn": ["cla"],
                "ipaenabledflag": ["TRUE"],
                "memberuser_user": ["linuxmonger"],
                "description": ["CLA text"],
            },
        )

        with (
            patch_freeipa_users(fu),
            patch("core.views_settings.shell.has_enabled_agreements", autospec=True, return_value=True),
            patch("core.views_settings.agreements.has_enabled_agreements", autospec=True, return_value=True),
            patch("core.views_utils.settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN", "cla"),
            patch("core.agreements.FreeIPAFASAgreement.all", autospec=True, return_value=[agreement]),
            patch("core.freeipa.agreement.FreeIPAFASAgreement.get", autospec=True, return_value=agreement),
            patch.object(
                agreement,
                "add_user",
                autospec=True,
                side_effect=FreeIPAOperationFailed(
                    "FreeIPA fasagreement_add_user did not persist (agreement=cla user=Linuxmonger)"
                ),
            ) as mocked_add,
        ):
            detail_resp = settings_detail_api(detail_request)
            post_resp = settings_agreement_sign_api(post_request)
            gate_resp = views_utils.block_action_without_coc(
                gate_request,
                username=views_utils.get_username(gate_request),
                action_label="request or renew memberships",
            )

        self.assertEqual(detail_resp.status_code, 200)
        detail_payload = json.loads(detail_resp.content)
        self.assertTrue(detail_payload["agreements"]["agreement"]["signed"])

        self.assertEqual(post_resp.status_code, 200)
        self.assertEqual(json.loads(post_resp.content), {"ok": True, "already_signed": True})
        mocked_add.assert_not_called()

        self.assertIsNone(gate_resp)

    def test_settings_agreements_post_duplicate_add_treats_mixed_case_detail_membership_as_already_signed(self):
        factory = RequestFactory()
        request = factory.post(reverse("api-settings-agreement-sign"), data={"cn": "cla"})
        request_with_session(request)
        request.session["_freeipa_username"] = "Linuxmonger"
        request.user = self._auth_user("linuxmonger")

        fu = SimpleNamespace(
            username="linuxmonger",
            is_authenticated=True,
            get_username=lambda: "linuxmonger",
            groups_list=[],
            _user_data={"uid": ["linuxmonger"]},
        )

        shared_unsigned = AgreementForUser(
            cn="cla",
            description="CLA text",
            signed=False,
            applicable=True,
            enabled=True,
            groups=("packagers",),
        )
        stale_agreement = FreeIPAFASAgreement(
            "cla",
            {
                "cn": ["cla"],
                "ipaenabledflag": ["TRUE"],
                "member_group": ["packagers"],
                "memberuser_user": [],
                "description": ["CLA text"],
            },
        )
        refreshed_mixed_case_agreement = FreeIPAFASAgreement(
            "cla",
            {
                "cn": ["cla"],
                "ipaenabledflag": ["TRUE"],
                "member_group": ["packagers"],
                "memberuser_user": ["Linuxmonger"],
                "description": ["CLA text"],
            },
        )

        with (
            patch_freeipa_users(fu),
            patch("core.views_settings.agreements.has_enabled_agreements", autospec=True, return_value=True),
            patch("core.views_settings.agreements.get_agreement_for_user", autospec=True, return_value=shared_unsigned),
            patch(
                "core.freeipa.agreement.FreeIPAFASAgreement.get",
                autospec=True,
                side_effect=[stale_agreement, refreshed_mixed_case_agreement],
            ) as mocked_get,
            patch.object(
                stale_agreement,
                "add_user",
                autospec=True,
                side_effect=FreeIPAOperationFailed(
                    "FreeIPA fasagreement_add_user did not persist (agreement=cla user=Linuxmonger)"
                ),
            ) as mocked_add,
        ):
            response = settings_agreement_sign_api(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content), {"ok": True, "already_signed": True})
        self.assertEqual(mocked_get.call_count, 2)
        mocked_add.assert_called_once_with("linuxmonger")

    def test_settings_marks_an_agreement_required_only_when_unsigned_and_a_joined_group_needs_it(self):
        def agreement(cn: str, *, groups: list[str], signed: bool = False) -> FreeIPAFASAgreement:
            return FreeIPAFASAgreement(
                cn,
                {
                    "cn": [cn],
                    "ipaenabledflag": ["TRUE"],
                    "member_group": groups,
                    "memberuser_user": ["alice"] if signed else [],
                    "description": [f"{cn} text"],
                },
            )

        agreements = [
            agreement("needed", groups=["Packagers", "infra"]),
            agreement("signed", groups=["packagers"], signed=True),
            agreement("other-group", groups=["infra"]),
            agreement("everyone", groups=[]),
            # The profile only counts FAS groups, so this page must too.
            agreement("plain-group", groups=["ipausers"]),
        ]
        fas_groups = [
            FreeIPAGroup("packagers", {"cn": ["packagers"], "objectclass": ["fasgroup"]}),
            FreeIPAGroup("infra", {"cn": ["infra"], "objectclass": ["fasgroup"]}),
            FreeIPAGroup("ipausers", {"cn": ["ipausers"]}),
        ]
        fu = make_freeipa_user("alice", groups=["packagers", "ipausers"])

        with (
            patch_freeipa_users(fu),
            patch("core.freeipa.agreement.FreeIPAFASAgreement.all", autospec=True, return_value=agreements),
            patch("core.freeipa.group.FreeIPAGroup.all", autospec=True, return_value=fas_groups),
        ):
            payload = self._settings_payload(
                settings_detail_api(self._settings_detail_request("?tab=agreements&agreement=needed"))
            )["agreements"]

        self.assertEqual(
            {item["cn"]: item["required"] for item in payload["agreements"]},
            {"everyone": False, "needed": True, "other-group": False, "plain-group": False, "signed": False},
        )
        self.assertIs(payload["agreement"]["required"], True)

    def test_settings_says_which_of_an_agreements_groups_are_fas_groups(self):
        # Only FAS groups have a group page, so the others must not become links.
        agreements = [
            FreeIPAFASAgreement(
                "cla",
                {
                    "cn": ["cla"],
                    "ipaenabledflag": ["TRUE"],
                    "member_group": ["Packagers", "ipausers", "gone"],
                    "description": ["CLA text"],
                },
            )
        ]
        groups = [
            FreeIPAGroup("packagers", {"cn": ["packagers"], "objectclass": ["fasgroup"]}),
            FreeIPAGroup("ipausers", {"cn": ["ipausers"]}),
        ]

        with (
            patch_freeipa_users(make_freeipa_user("alice")),
            patch("core.freeipa.agreement.FreeIPAFASAgreement.all", autospec=True, return_value=agreements),
            patch("core.freeipa.group.FreeIPAGroup.all", autospec=True, return_value=groups),
        ):
            payload = self._settings_payload(
                settings_detail_api(self._settings_detail_request("?tab=agreements&agreement=cla"))
            )["agreements"]

        self.assertEqual(payload["agreements"][0]["fas_groups"], ["Packagers"])
        self.assertEqual(payload["agreement"]["fas_groups"], ["Packagers"])

    def test_settings_agreements_falls_back_to_profile_when_no_enabled_agreements(self):
        fu = SimpleNamespace(
            username="alice",
            is_authenticated=True,
            get_username=lambda: "alice",
            groups_list=[],
            full_name="alice",
            _user_data={"uid": ["alice"]},
        )

        for query in ("?tab=agreements", "?tab=agreements&agreement=cla"):
            with self.subTest(query=query):
                with patch_freeipa_users(fu):
                    with patch("core.freeipa.agreement.FreeIPAFASAgreement.all", autospec=True, return_value=[]):
                        resp = settings_detail_api(self._settings_detail_request(query))

                payload = self._settings_payload(resp)
                self.assertEqual(payload["active_tab"], "profile")
                self.assertNotIn("agreements", payload["tabs"])
                self.assertNotIn("agreements", payload)
