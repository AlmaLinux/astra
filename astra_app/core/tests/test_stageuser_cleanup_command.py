import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from python_freeipa import exceptions


def _stamp(age: datetime.timedelta) -> str:
    return f"{(timezone.now() - age).replace(tzinfo=None).isoformat()}Z"


@override_settings(REGISTRATION_STAGE_USER_MAX_AGE_SECONDS=48 * 3600)
class StageUserCleanupCommandTests(TestCase):
    def _run(self, stage_users: list[dict[str, object]], **options: object) -> SimpleNamespace:
        client = SimpleNamespace(
            stageuser_find=Mock(return_value={"count": len(stage_users), "result": stage_users}),
            stageuser_del=Mock(),
            stageuser_mod=Mock(),
        )
        with patch("core.freeipa.stageuser.FreeIPAUser.get_client", autospec=True, return_value=client):
            call_command("stageuser_cleanup", **options)
        return client

    def test_deletes_only_stage_users_older_than_token_ttl_plus_a_day(self) -> None:
        client = self._run(
            [
                {"uid": ["stale"], "fascreationtime": [_stamp(datetime.timedelta(hours=49))]},
                {"uid": ["fresh"], "fascreationtime": [_stamp(datetime.timedelta(hours=47))]},
            ]
        )

        client.stageuser_del.assert_called_once_with("stale")
        client.stageuser_mod.assert_not_called()

    def test_undated_stage_users_are_stamped_and_kept(self) -> None:
        client = self._run([{"uid": ["legacy"]}, {"uid": ["garbled"], "fascreationtime": ["last tuesday"]}])

        client.stageuser_del.assert_not_called()
        self.assertEqual([c.args[0] for c in client.stageuser_mod.call_args_list], ["legacy", "garbled"])
        self.assertRegex(client.stageuser_mod.call_args.kwargs["fascreationtime"], r"^\d{4}-\d\d-\d\dT[\d:.]+Z$")

    def test_dry_run_changes_nothing(self) -> None:
        client = self._run(
            [
                {"uid": ["stale"], "fascreationtime": [_stamp(datetime.timedelta(days=9))]},
                {"uid": ["legacy"]},
            ],
            dry_run=True,
        )

        client.stageuser_del.assert_not_called()
        client.stageuser_mod.assert_not_called()

    def test_a_stage_user_activated_meanwhile_does_not_stop_the_sweep(self) -> None:
        stale = {"fascreationtime": [_stamp(datetime.timedelta(days=9))]}
        client = SimpleNamespace(
            stageuser_find=Mock(return_value={"result": [{"uid": ["gone"], **stale}, {"uid": ["stale"], **stale}]}),
            stageuser_del=Mock(side_effect=[exceptions.NotFound(), None]),
        )
        with patch("core.freeipa.stageuser.FreeIPAUser.get_client", autospec=True, return_value=client):
            call_command("stageuser_cleanup")

        self.assertEqual(client.stageuser_del.call_count, 2)
