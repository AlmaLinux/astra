import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path


class AuthProfileE2EScriptTests(unittest.TestCase):
    maxDiff = None

    @staticmethod
    def _repo_root() -> Path:
        return Path(__file__).resolve().parents[3]

    @classmethod
    def _script_path(cls) -> Path:
        return cls._repo_root() / "scripts" / "auth-profile-e2e.sh"

    @classmethod
    def _organizations_reset_state_dir(cls) -> Path:
        return cls._repo_root() / ".e2e-reset-state"

    @classmethod
    def _elections_reset_state_dir(cls) -> Path:
        return cls._repo_root() / ".e2e-reset-state"

    @classmethod
    def _self_service_reset_state_dir(cls) -> Path:
        return cls._repo_root() / ".e2e-reset-state"

    def _write_fake_command(self, directory: Path, name: str, content: str) -> None:
        path = directory / name
        path.write_text(content, encoding="utf-8")
        path.chmod(0o755)

    def _make_fake_environment(self, *, ps_output: str) -> tuple[dict[str, str], Path]:
        temp_dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(temp_dir)], check=False))

        bin_dir = temp_dir / "bin"
        bin_dir.mkdir()
        frontend_dir = temp_dir / "frontend"
        node_modules_bin_dir = frontend_dir / "node_modules" / ".bin"
        node_modules_bin_dir.mkdir(parents=True)
        browser_cache_dir = temp_dir / "ms-playwright"
        browser_cache_dir.mkdir()
        log_path = temp_dir / "commands.log"
        log_path.write_text("", encoding="utf-8")

        playwright_bin_path = node_modules_bin_dir / "playwright"
        playwright_bin_path.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
        playwright_bin_path.chmod(0o755)

        self._write_fake_command(
            bin_dir,
            "podman",
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            "printf 'podman\\t%s\\n' \"$*\" >> \"$ASTRA_E2E_TEST_LOG\"\n"
            "printf '%s' \"${ASTRA_E2E_TEST_PS_OUTPUT:-}\"\n",
        )
        self._write_fake_command(
            bin_dir,
            "podman-compose",
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            "printf 'podman-compose\\t%s\\n' \"$*\" >> \"$ASTRA_E2E_TEST_LOG\"\n"
            "case \"$*\" in\n"
            "  *\" exec -T web python manage.py elections_reset\"*)\n"
            "    printf '{\\\"scenario\\\": \\\"elections\\\", \\\"routes\\\": {\\\"ballot_verify\\\": \\\"/elections/ballot/verify/\\\"}}\\n'\n"
            "    ;;\n"
            "esac\n",
        )
        self._write_fake_command(
            bin_dir,
            "curl",
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            "printf 'curl\\t%s\\n' \"$*\" >> \"$ASTRA_E2E_TEST_LOG\"\n"
            "printf '{\"status\":\"ready\",\"database\":\"ok\"}\\n'\n",
        )
        self._write_fake_command(
            bin_dir,
            "npm",
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            "printf 'npm\\t%s\\n' \"$*\" >> \"$ASTRA_E2E_TEST_LOG\"\n"
            "if [[ -n \"${ASTRA_E2E_TEST_NPM_FAIL_MATCH:-}\" && \"$*\" == *\"$ASTRA_E2E_TEST_NPM_FAIL_MATCH\"* && \"${ASTRA_E2E_TEST_NPM_EXIT_CODE:-0}\" != \"0\" ]]; then\n"
            "  exit \"$ASTRA_E2E_TEST_NPM_EXIT_CODE\"\n"
            "fi\n",
        )

        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{bin_dir}:{env['PATH']}",
                "ASTRA_E2E_TEST_LOG": str(log_path),
                "ASTRA_E2E_TEST_PS_OUTPUT": ps_output,
                "ASTRA_E2E_FRONTEND_DIR": str(frontend_dir),
                "ASTRA_E2E_BROWSER_CACHE_DIR": str(browser_cache_dir),
            }
        )
        return env, log_path

    def _run_script(self, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(self._script_path()), *args],
            cwd=self._repo_root(),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def _default_run_playwright_command(self) -> str:
        return (
            "npm\trun e2e:raw -- --project=chromium "
            "e2e/auth "
            "e2e/membership/committee-queue.spec.ts "
            "e2e/membership/account-invitations.spec.ts "
            "e2e/organizations/list-detail.spec.ts "
            "e2e/organizations/claim.spec.ts "
            "e2e/groups/list-detail.spec.ts "
            "e2e/groups/management.spec.ts "
            "e2e/elections/list-detail.spec.ts "
            "e2e/elections/routes-shell.spec.ts "
            "e2e/elections/ballot-verify.spec.ts "
            "e2e/elections/lifecycle.spec.ts "
            "e2e/membership/settings-membership.spec.ts "
            "e2e/mail-tools.spec.ts "
            "e2e/shell-routes.spec.ts "
            "e2e/reports-admin.spec.ts "
            "e2e/membership/self-service-entry.spec.ts "
            "e2e/membership/self-service-detail.spec.ts "
            "e2e/membership/minutes-generator.spec.ts "
            "e2e/theme/colour-mode.spec.ts"
        )

    def test_run_builds_the_served_frontend_bundle_before_playwright(self) -> None:
        # The E2E web container bind-mounts the repo over the image's own build, so it
        # serves frontend/dist from the host: a stale bundle would test old UI code.
        env, log_path = self._make_fake_environment(ps_output="astra-e2e_web_1\n")

        result = self._run_script(env, "run", "--theme", "mail-tools", "--no-rebuild")

        self.assertEqual(
            result.returncode,
            0,
            msg=f"script failed:\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}",
        )
        log_lines = log_path.read_text(encoding="utf-8").splitlines()
        self.assertLess(log_lines.index("npm\trun build"), log_lines.index("npm\trun e2e:mail-tools"))

    def test_default_run_reuses_running_stack_and_recreates_web_service(self) -> None:
        env, log_path = self._make_fake_environment(ps_output="astra-e2e_web_1\n")

        result = self._run_script(env)

        self.assertEqual(
            result.returncode,
            0,
            msg=f"script failed:\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}",
        )

        log_lines = log_path.read_text(encoding="utf-8").splitlines()
        self.assertIn(
            "podman-compose\t-p astra-e2e --env-file .env.e2e -f docker-compose.yml -f docker-compose.e2e.yml up -d --build --force-recreate --no-deps web",
            log_lines,
        )
        self.assertFalse(any(" up -d db minio minio_init web" in line for line in log_lines), log_lines)
        # A reused stack may lack the mail sink, without which every send waits on a failing lookup.
        self.assertIn(
            "podman-compose\t-p astra-e2e --env-file .env.e2e -f docker-compose.yml -f docker-compose.e2e.yml up -d --no-deps mailpit",
            log_lines,
        )
        self.assertEqual(sum("auth_profile_reset" in line for line in log_lines), 1, log_lines)
        self.assertEqual(sum("membership_committee_reset" in line for line in log_lines), 1, log_lines)
        self.assertEqual(sum("account_invitations_reset" in line for line in log_lines), 1, log_lines)
        self.assertEqual(sum("organizations_reset" in line for line in log_lines), 1, log_lines)
        self.assertEqual(sum("groups_reset" in line for line in log_lines), 1, log_lines)
        self.assertEqual(sum("elections_reset" in line for line in log_lines), 1, log_lines)
        self.assertEqual(sum("membership_selfservice_reset" in line for line in log_lines), 1, log_lines)
        self.assertIn(self._default_run_playwright_command(), log_lines)

    def test_run_theme_membership_self_service_cleans_up_generated_reset_state_file_after_playwright_failure(self) -> None:
        env, log_path = self._make_fake_environment(ps_output="astra-e2e_web_1\n")
        env["ASTRA_E2E_TEST_NPM_FAIL_MATCH"] = "run e2e:membership-self-service"
        env["ASTRA_E2E_TEST_NPM_EXIT_CODE"] = "11"
        before_paths = set(self._self_service_reset_state_dir().glob("membership-selfservice-reset-state.*.json"))

        result = self._run_script(env, "run", "--theme", "membership-self-service")

        self.assertEqual(result.returncode, 11)

        after_paths = set(self._self_service_reset_state_dir().glob("membership-selfservice-reset-state.*.json"))
        self.assertEqual(after_paths - before_paths, set(), log_path.read_text(encoding="utf-8"))

    def test_run_theme_organizations_cleans_up_generated_reset_state_file_after_playwright_failure(self) -> None:
        env, log_path = self._make_fake_environment(ps_output="astra-e2e_web_1\n")
        env["ASTRA_E2E_TEST_NPM_FAIL_MATCH"] = "run e2e:organizations"
        env["ASTRA_E2E_TEST_NPM_EXIT_CODE"] = "7"
        before_paths = set(self._organizations_reset_state_dir().glob("organizations-reset-state.*.json"))

        result = self._run_script(env, "run", "--theme", "organizations")

        self.assertEqual(result.returncode, 7)

        after_paths = set(self._organizations_reset_state_dir().glob("organizations-reset-state.*.json"))
        self.assertEqual(after_paths - before_paths, set(), log_path.read_text(encoding="utf-8"))

    def test_run_theme_elections_cleans_up_generated_reset_state_file_after_playwright_failure(self) -> None:
        env, log_path = self._make_fake_environment(ps_output="astra-e2e_web_1\n")
        env["ASTRA_E2E_TEST_NPM_FAIL_MATCH"] = "run e2e:elections"
        env["ASTRA_E2E_TEST_NPM_EXIT_CODE"] = "9"
        before_paths = set(self._elections_reset_state_dir().glob("elections-reset-state.*.json"))

        result = self._run_script(env, "run", "--theme", "elections")

        self.assertEqual(result.returncode, 9)

        after_paths = set(self._elections_reset_state_dir().glob("elections-reset-state.*.json"))
        self.assertEqual(after_paths - before_paths, set(), log_path.read_text(encoding="utf-8"))

    def test_run_theme_elections_honors_caller_supplied_reset_state_path_without_cleanup(self) -> None:
        env, _ = self._make_fake_environment(ps_output="astra-e2e_web_1\n")
        temp_dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(temp_dir)], check=False))
        caller_owned_path = temp_dir / "caller-owned-elections-reset.json"
        env["ASTRA_E2E_ELECTIONS_RESET_STATE_PATH"] = str(caller_owned_path)

        result = self._run_script(env, "run", "--theme", "elections")

        self.assertEqual(
            result.returncode,
            0,
            msg=f"script failed:\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}",
        )
        self.assertTrue(caller_owned_path.exists())
        payload = json.loads(caller_owned_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["scenario"], "elections")
        self.assertEqual(payload["routes"]["ballot_verify"], "/elections/ballot/verify/")

    def test_run_three_themes_deduplicates_resets_and_runs_union_command(self) -> None:
        env, log_path = self._make_fake_environment(ps_output="astra-e2e_web_1\n")

        result = self._run_script(
            env,
            "run",
            "--theme",
            "auth",
            "--theme",
            "membership-committee",
            "--theme",
            "membership-invitations",
        )

        self.assertEqual(
            result.returncode,
            0,
            msg=f"script failed:\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}",
        )

        log_lines = log_path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(sum("auth_profile_reset" in line for line in log_lines), 1, log_lines)
        self.assertEqual(sum("membership_committee_reset" in line for line in log_lines), 1, log_lines)
        self.assertEqual(sum("account_invitations_reset" in line for line in log_lines), 1, log_lines)
        self.assertFalse(any("membership_selfservice_reset" in line for line in log_lines), log_lines)
        self.assertIn(
            "npm\trun e2e:raw -- --project=chromium e2e/auth e2e/membership/committee-queue.spec.ts e2e/membership/account-invitations.spec.ts",
            log_lines,
        )

    def test_run_rejects_membership_settings_mixed_with_other_theme(self) -> None:
        env, log_path = self._make_fake_environment(ps_output="astra-e2e_web_1\n")

        result = self._run_script(
            env,
            "run",
            "--theme",
            "membership-settings",
            "--theme",
            "membership-committee",
        )

        self.assertEqual(
            result.returncode,
            1,
            msg=f"script unexpectedly succeeded:\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}",
        )
        self.assertIn("membership-settings cannot be combined with other themes", result.stderr)
        self.assertEqual(log_path.read_text(encoding="utf-8"), "")

    def test_run_rejects_unapproved_raw_organization_spec_path(self) -> None:
        env, log_path = self._make_fake_environment(ps_output="astra-e2e_web_1\n")

        result = self._run_script(env, "run", "frontend/e2e/organizations/form.spec.ts")

        self.assertEqual(result.returncode, 1)
        self.assertIn("Unsupported raw spec path: frontend/e2e/organizations/form.spec.ts", result.stderr)
        self.assertEqual(log_path.read_text(encoding="utf-8"), "")

    def test_run_no_reset_rejects_organizations_theme(self) -> None:
        env, log_path = self._make_fake_environment(ps_output="astra-e2e_web_1\n")

        result = self._run_script(env, "run", "--theme", "organizations", "--no-reset")

        self.assertEqual(result.returncode, 1)
        self.assertIn("--no-reset is only supported for auth-only runs", result.stderr)
        self.assertEqual(log_path.read_text(encoding="utf-8"), "")

    def test_non_run_commands_reject_playwright_flags_without_side_effects(self) -> None:
        for args in (("up", "--headed"), ("reset", "--ui"), ("install", "--headed"), ("down", "--ui")):
            with self.subTest(args=args):
                env, log_path = self._make_fake_environment(ps_output="astra-e2e_web_1\n")

                result = self._run_script(env, *args)

                self.assertEqual(
                    result.returncode,
                    1,
                    msg=f"script unexpectedly succeeded for {args}:\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}",
                )
                self.assertIn(
                    "Playwright flags are only supported for the default run command",
                    result.stderr,
                )
                self.assertIn("Usage:", result.stderr)
                self.assertEqual(log_path.read_text(encoding="utf-8"), "")

    def test_cleanup_stale_stops_only_non_default_e2e_projects(self) -> None:
        env, log_path = self._make_fake_environment(
            ps_output=(
                "astra-dev_db_1\n"
                "astra-e2e_web_1\n"
                "astra-e2e-qafinal352_db_1\n"
                "astra-e2e-qafinal353_minio_1\n"
                "astra-e2e-qafinal353_web_1\n"
                "astra-e2e-qarecheck350_web_1\n"
            )
        )

        result = self._run_script(env, "cleanup-stale")

        self.assertEqual(
            result.returncode,
            0,
            msg=f"script failed:\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}",
        )

        log_lines = log_path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(
            log_lines,
            [
                "podman\tps --all --format {{.Names}}",
                "podman-compose\t-p astra-e2e-qafinal352 --env-file .env.e2e -f docker-compose.yml -f docker-compose.e2e.yml down",
                "podman-compose\t-p astra-e2e-qafinal353 --env-file .env.e2e -f docker-compose.yml -f docker-compose.e2e.yml down",
                "podman-compose\t-p astra-e2e-qarecheck350 --env-file .env.e2e -f docker-compose.yml -f docker-compose.e2e.yml down",
            ],
        )
        self.assertEqual(
            result.stdout.splitlines(),
            [
                "Removing stale E2E project: astra-e2e-qafinal352",
                "Removing stale E2E project: astra-e2e-qafinal353",
                "Removing stale E2E project: astra-e2e-qarecheck350",
            ],
        )
