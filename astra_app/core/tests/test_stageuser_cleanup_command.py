import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from python_freeipa import exceptions


def _stamp(age: datetime.timedelta) -> dict[str, str]:
    """A creation time as FreeIPA returns DateTime attributes over JSON-RPC."""
    return {"__datetime__": f"{(timezone.now() - age).astimezone(datetime.UTC):%Y%m%d%H%M%S}Z"}


class AbandonedSignupReleaseTests(TestCase):
    def test_the_hourly_run_frees_a_name_soon_after_the_activation_link_expires(self) -> None:
        client = SimpleNamespace(
            stageuser_find=Mock(
                return_value={
                    "result": [
                        {"uid": ["abandoned"], "fascreationtime": [_stamp(datetime.timedelta(hours=26))]},
                        {"uid": ["justexpired"], "fascreationtime": [_stamp(datetime.timedelta(hours=24.5))]},
                    ]
                }
            ),
            stageuser_del=Mock(),
        )

        def _only_stageuser_cleanup(command_name: str, **kwargs: object) -> None:
            if command_name == "stageuser_cleanup":
                call_command(command_name, **kwargs)

        with (
            patch("core.freeipa.stageuser.FreeIPAUser.get_client", autospec=True, return_value=client),
            patch("core.operations.call_command", side_effect=_only_stageuser_cleanup),
        ):
            call_command("operations_hourly")

        client.stageuser_del.assert_called_once_with("abandoned")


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

    def test_deletes_only_stage_users_older_than_the_max_age(self) -> None:
        client = self._run(
            [
                {"uid": ["stale"], "fascreationtime": [_stamp(datetime.timedelta(hours=49))]},
                {"uid": ["fresh"], "fascreationtime": [_stamp(datetime.timedelta(hours=47))]},
            ]
        )

        client.stageuser_del.assert_called_once_with("stale")
        client.stageuser_mod.assert_not_called()

    def test_undated_stage_users_are_stamped_not_deleted(self) -> None:
        client = self._run([{"uid": ["legacy"]}, {"uid": ["garbled"], "fascreationtime": ["last tuesday"]}])

        client.stageuser_del.assert_not_called()
        self.assertEqual([call.args[0] for call in client.stageuser_mod.call_args_list], ["legacy", "garbled"])
        for call in client.stageuser_mod.call_args_list:
            # FreeIPA's DateTime param rejects anything but its listed formats (no fractional seconds).
            stamped_at = datetime.datetime.strptime(call.kwargs["fascreationtime"], "%Y%m%d%H%M%SZ").replace(
                tzinfo=datetime.UTC
            )
            self.assertLess(abs(timezone.now() - stamped_at), datetime.timedelta(minutes=1))

    def test_a_stamped_stage_user_is_deleted_by_a_later_sweep_once_old_enough(self) -> None:
        client = self._run([{"uid": ["legacy"], "fascreationtime": [_stamp(datetime.timedelta(hours=49))]}])

        client.stageuser_del.assert_called_once_with("legacy")
        client.stageuser_mod.assert_not_called()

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
