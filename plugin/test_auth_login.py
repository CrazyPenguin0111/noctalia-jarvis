import contextlib
import io
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

import auth_login


class AuthLoginTests(unittest.TestCase):
    def test_invalid_provider_never_launches_a_command(self):
        with mock.patch("auth_login.sys.argv", ["auth_login.py", "other"]), mock.patch("auth_login.subprocess.run") as run:
            with self.assertRaises(SystemExit):
                auth_login.main()
            run.assert_not_called()

    def run_login(self, provider, result=None, error=None):
        output = io.StringIO()
        environment = {"PATH": "/official/client"}
        with contextlib.redirect_stdout(output), \
                mock.patch("auth_login.sys.argv", ["auth_login.py", provider]), \
                mock.patch("auth_login.providers.login_argv", return_value=["official-client", "login"]) as argv, \
                mock.patch("auth_login.providers.login_environment", return_value=environment) as login_environment, \
                mock.patch("auth_login.subprocess.run", return_value=result, side_effect=error) as run, \
                mock.patch("backend.client", return_value={}) as refresh, \
                mock.patch("builtins.input", return_value=""):
            returncode = auth_login.main()
        argv.assert_called_once_with(provider)
        login_environment.assert_called_once_with(provider)
        refresh.assert_called_once_with("accounts")
        self.assertEqual(run.call_args.args, (["official-client", "login"],))
        self.assertEqual(run.call_args.kwargs["env"], environment)
        self.assertFalse(Path(run.call_args.kwargs["cwd"]).exists())
        return returncode, output.getvalue()

    def test_success_uses_official_command_and_refreshes_accounts(self):
        returncode, output = self.run_login("openai", result=SimpleNamespace(returncode=0))
        self.assertEqual(returncode, 0)
        self.assertIn("credentials stay with", output)

    def test_google_explains_account_selection_and_exit(self):
        returncode, output = self.run_login("google", result=SimpleNamespace(returncode=0))
        self.assertEqual(returncode, 0)
        self.assertIn("/auth", output)
        self.assertIn("/quit", output)

    def test_failed_login_preserves_error_exit_status(self):
        returncode, output = self.run_login("claude", result=SimpleNamespace(returncode=1))
        self.assertEqual(returncode, 1)

    def test_cancelled_login_refreshes_accounts_and_exits(self):
        returncode, output = self.run_login("openai", error=KeyboardInterrupt())
        self.assertEqual(returncode, 130)
        self.assertIn("cancelled", output)


if __name__ == "__main__":
    unittest.main()
