"""Offline regression checks: these tests never contact the production VM."""
import importlib.util
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("ci_deploy", Path(__file__).parents[1] / "ci_deploy.py")
ci = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ci)
SHA = "a" * 40


class RunnerTests(unittest.TestCase):
    def test_missing_credentials_names_only(self):
        with self.assertRaisesRegex(ValueError, "TS_OAUTH_CLIENT_ID, TS_OAUTH_SECRET"):
            ci.validate_configuration({})

    def test_oauth_credentials_are_sufficient(self):
        ci.validate_configuration(dict(TS_OAUTH_CLIENT_ID="id", TS_OAUTH_SECRET="secret"))

    @patch("sys.argv", ["ci_deploy.py"])
    @patch.dict(ci.os.environ, {"DEPLOY_SHA": SHA, "DEPLOY_OPERATION": "check"}, clear=True)
    @patch.object(ci, "reachable", return_value=True)
    @patch.object(ci.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "VAULT_RESULT=checked\n", ""))
    def test_main_checks_vm_using_tailscale_ssh(self, run, reachable):
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(ci.main(), 0)
        self.assertEqual(run.call_args.args[0], ["tailscale", "ssh", "vault@100.81.101.92",
                                              "bash", "-l", "-s", "--", "check", SHA])
        self.assertIn("checked", output.getvalue())

    def test_remote_terminal_results_can_be_reported(self):
        for state in ci.TERMINAL:
            with self.subTest(state=state), patch.object(ci.subprocess, "run", return_value=
                    subprocess.CompletedProcess([], 0, f"VAULT_RESULT={state}\n", "")), \
                    patch.dict(ci.os.environ, {}, clear=True), redirect_stdout(StringIO()) as output:
                actual = ci.remote(["tailscale", "ssh", "vault@100.81.101.92"], "status", SHA)
                ci.report(actual, SHA)
                self.assertEqual(actual, state)
                self.assertIn(state, output.getvalue())

    @patch.object(ci, "remote")
    @patch.object(ci, "reachable", return_value=False)
    def test_offline_deferred_without_deploy(self, reachable, remote):
        self.assertEqual(ci.orchestrate([], SHA, "deploy"), "deferred")
        remote.assert_not_called()

    @patch.object(ci, "reachable")
    def test_invalid_sha_rejected_before_connection(self, reachable):
        with self.assertRaises(ValueError):
            ci.orchestrate([], "main; evil", "deploy")
        reachable.assert_not_called()

    @patch.object(ci.time, "sleep")
    @patch.object(ci, "reachable", return_value=True)
    def test_deployment_polling(self, reachable, sleep):
        for terminal in ("deployed", "failed"):
            with self.subTest(terminal=terminal), patch.object(ci, "remote", side_effect=["running", terminal]) as remote:
                self.assertEqual(ci.orchestrate([], SHA, "deploy"), terminal)
                self.assertEqual([c.args[1] for c in remote.call_args_list], ["start", "status"])

    @patch.object(ci, "reachable", return_value=True)
    def test_check_does_not_start_deploy(self, reachable):
        with patch.object(ci, "remote", return_value="checked") as remote:
            self.assertEqual(ci.orchestrate([], SHA, "check"), "checked")
            remote.assert_called_once_with([], "check", SHA)

    @patch.object(ci, "reachable", return_value=True)
    def test_superseded_is_not_retried(self, reachable):
        with patch.object(ci, "remote", return_value="superseded") as remote:
            self.assertEqual(ci.orchestrate([], SHA, "deploy"), "superseded")
            self.assertEqual(remote.call_count, 1)

    @patch.object(ci.subprocess, "run", return_value=subprocess.CompletedProcess([], 255, "", "Permission denied"))
    def test_auth_failure_is_not_offline(self, run):
        with self.assertRaisesRegex(RuntimeError, "not an offline deferral"):
            ci.remote([], "start", SHA)

    @patch.object(ci.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "VAULT_RESULT=deployed\n", ""))
    def test_success_marker_does_not_hide_failed_session(self, run):
        with self.assertRaisesRegex(RuntimeError, "SSH/remote command failed \\(1\\)"):
            ci.remote([], "status", SHA)

    @patch.object(ci.time, "sleep")
    @patch.object(ci, "reachable", return_value=True)
    def test_disconnect_after_start_is_failure(self, reachable, sleep):
        with patch.object(ci, "remote", side_effect=["running", RuntimeError("SSH lost")]):
            with self.assertRaisesRegex(RuntimeError, "SSH lost"):
                ci.orchestrate([], SHA, "deploy")

    @patch.object(ci, "reachable", return_value=True)
    @patch.object(ci, "remote", return_value="running")
    def test_polling_timeout(self, remote, reachable):
        with self.assertRaisesRegex(RuntimeError, "Timed out"):
            ci.orchestrate([], SHA, "deploy", wait_seconds=-1)


if __name__ == "__main__":
    unittest.main()
