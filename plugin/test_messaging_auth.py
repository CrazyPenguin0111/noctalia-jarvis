import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

import messaging_auth as auth


CLIENT_ID = "11111111-2222-3333-4444-555555555555"
ACCOUNT_ID = "a" * 24
SECRET = "fixture-secret-not-for-output"


class MessagingAuthTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.directory = self.root / "messaging"
        self.patch = patch.object(auth, "STATE_DIR", self.directory)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.network = patch.object(auth, "_profile")
        self.profile = self.network.start()
        self.addCleanup(self.network.stop)
        self.tty = patch.object(auth.sys.stdin, "isatty", return_value=True)
        self.tty.start()
        self.addCleanup(self.tty.stop)

    def save(self, provider="beeper", private=None, **fields):
        record = auth._record(provider, "fixture@example.test", "Fixture", private or {"token": SECRET, "beeper_account_id": "remote-id"}, **fields)
        record["id"] = ACCOUNT_ID
        with auth._locked() as directory:
            auth._write(directory, ACCOUNT_ID + ".json", record)
        return record

    def google_file(self, **overrides):
        installed = {"client_id": "fixture.apps.googleusercontent.com", "client_secret": SECRET, "auth_uri": auth.GOOGLE_AUTH, "token_uri": auth.GOOGLE_TOKEN}
        installed.update(overrides)
        filename = self.root / "google.json"
        filename.write_text(json.dumps({"installed": installed}))
        filename.chmod(0o600)
        return filename

    def microsoft(self, provider="outlook", consumer=False):
        auth.configure_microsoft(CLIENT_ID)
        cache = Mock()
        cache.serialize.return_value = "fixture-cache"
        app = Mock()
        app.acquire_token_interactive.return_value = {"access_token": SECRET, "scope": " ".join(auth.SCOPES[provider]), "id_token_claims": {"tid": "9188040d-6c67-4c5b-b112-36a304b66dad" if consumer else CLIENT_ID}}
        app.get_accounts.return_value = [{"home_account_id": "home-id"}]
        self.profile.return_value = {"id": "object-id", "mail": "fixture@example.test", "displayName": "Fixture"}
        return app, cache

    def test_empty_status_is_local_and_public(self):
        with patch.object(auth, "_dependency") as dependency:
            self.assertEqual(auth.list_accounts(), [])
        dependency.assert_not_called()
        self.profile.assert_not_called()
        self.assertEqual(self.directory.stat().st_mode & 0o777, 0o700)

    def test_public_metadata_never_contains_tokens_or_cache(self):
        self.save()
        public = auth.list_accounts()
        self.assertEqual(set(public[0]), set(auth.PUBLIC_FIELDS))
        self.assertNotIn(SECRET, json.dumps(public))
        self.assertEqual(public[0]["capabilities"], ["chat"])
        self.assertEqual(auth.access_token(ACCOUNT_ID), SECRET)
        self.assertEqual((self.directory / (ACCOUNT_ID + ".json")).stat().st_mode & 0o777, 0o600)

    def test_private_loader_exposes_routing_to_adapter_only(self):
        self.save(beeper_account_id="remote-id", network="Signal")
        record = auth.load_account(ACCOUNT_ID)
        self.assertEqual(record["beeper_account_id"], "remote-id")
        self.assertEqual(record["auth"]["token"], SECRET)

    def test_invalid_ids_never_access_paths(self):
        for value in ("../config", "a" * 23, "A" * 24, "/tmp/secret", None, 4):
            with self.subTest(value=value), self.assertRaises(auth.AuthError):
                auth.load_account(value)

    def test_symlink_account_is_rejected(self):
        self.save()
        filename = self.directory / (ACCOUNT_ID + ".json")
        target = self.root / "target"
        filename.rename(target)
        filename.symlink_to(target)
        with self.assertRaises(OSError):
            auth.load_account(ACCOUNT_ID)
        with self.assertRaises(OSError):
            auth.remove_account(ACCOUNT_ID)
        self.assertTrue(target.exists())

    def test_symlink_parent_is_rejected(self):
        target = self.root / "real"
        target.mkdir(mode=0o700)
        self.directory.symlink_to(target, target_is_directory=True)
        with self.assertRaises(OSError):
            auth.list_accounts()

    def test_world_readable_store_rejected(self):
        self.directory.mkdir(mode=0o755)
        with self.assertRaises(auth.AuthError):
            auth.list_accounts()

    def test_insecure_files_and_hardlinks_rejected(self):
        self.save()
        filename = self.directory / (ACCOUNT_ID + ".json")
        filename.chmod(0o644)
        with self.assertRaises(auth.AuthError):
            auth.load_account(ACCOUNT_ID)
        filename.chmod(0o600)
        os.link(filename, self.root / "hardlink")
        with self.assertRaises(auth.AuthError):
            auth.load_account(ACCOUNT_ID)

    def test_malformed_and_oversized_files_rejected(self):
        self.save()
        filename = self.directory / (ACCOUNT_ID + ".json")
        for payload in ("[]", "not json", "x" * (auth.LIMIT + 1)):
            filename.write_text(payload)
            with self.assertRaises(auth.AuthError):
                auth.load_account(ACCOUNT_ID)

    def test_remove_only_named_account_not_config(self):
        self.save()
        auth.configure_microsoft(CLIENT_ID)
        auth.remove_account(ACCOUNT_ID)
        self.assertEqual(auth.list_accounts(), [])
        self.assertTrue((self.directory / "config.json").exists())
        self.profile.assert_not_called()

    def test_google_config_accepts_desktop_and_rejects_foreign_endpoints(self):
        auth.configure_google(self.google_file())
        self.assertEqual(auth.list_accounts(), [])
        for field in ("auth_uri", "token_uri"):
            with self.subTest(field=field), self.assertRaises(auth.AuthError):
                auth.configure_google(self.google_file(**{field: "https://example.test/steal"}))

    def test_google_config_rejects_world_readable_import(self):
        filename = self.google_file()
        filename.chmod(0o644)
        with self.assertRaises(auth.AuthError):
            auth.configure_google(filename)

    def test_microsoft_client_uuid_validation(self):
        for value in ("common", "http://evil.test", "client --flag", "", None):
            with self.assertRaises(auth.AuthError):
                auth.configure_microsoft(value)
        auth.configure_microsoft(CLIENT_ID)

    def test_minimal_scopes_exclude_mail_and_message_history(self):
        self.assertEqual(auth.SCOPES["outlook"], ["User.Read", "Mail.Send"])
        self.assertEqual(auth.SCOPES["teams"], ["User.Read", "Chat.ReadBasic", "ChatMessage.Send"])
        self.assertIn("https://www.googleapis.com/auth/gmail.send", auth.SCOPES["gmail"])
        self.assertFalse(any("readonly" in scope or "modify" in scope for scope in auth.SCOPES["gmail"]))

    def test_missing_dependency_is_actionable_not_fake_connection(self):
        auth.configure_google(self.google_file())
        with patch.object(auth.importlib, "import_module", side_effect=ImportError(SECRET)), self.assertRaisesRegex(auth.AuthError, "install google-auth-oauthlib"):
            auth.connect("gmail")
        self.assertEqual(auth.list_accounts(), [])

    def test_connect_requires_terminal_and_valid_provider(self):
        with self.assertRaises(auth.AuthError):
            auth.connect("unknown")
        with patch.object(auth.sys.stdin, "isatty", return_value=False), self.assertRaisesRegex(auth.AuthError, "interactive terminal"):
            auth.connect("beeper")

    def test_beeper_connect_only_connected_accounts_and_private_token(self):
        self.profile.return_value = [{"accountID": "signal-id", "network": "Signal", "status": "connected", "user": {"phoneNumber": "+15550000000"}}, {"status": "disconnected"}]
        with patch.object(auth.getpass, "getpass", return_value=SECRET):
            result = auth.connect("beeper")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["label"], "Signal · +15550000000 · signal-id")
        self.profile.assert_called_once_with(auth.BEEPER_ACCOUNTS, SECRET)
        self.assertNotIn(SECRET, json.dumps(result))
        self.assertEqual(auth.load_account(result[0]["id"])["beeper_account_id"], "signal-id")

    def test_beeper_empty_failure_and_control_tokens_save_nothing(self):
        self.profile.return_value = []
        with patch.object(auth.getpass, "getpass", return_value=SECRET), self.assertRaises(auth.AuthError):
            auth.connect("beeper")
        for value in ("bad\r\nHeader: value", "token value", "", "é"):
            with patch.object(auth.getpass, "getpass", return_value=value), self.assertRaises(auth.AuthError):
                auth.connect("beeper")
        self.assertEqual(auth.list_accounts(), [])

    def test_beeper_optional_network_and_reconnect_preserve_id(self):
        self.profile.return_value = [{"accountID": "signal-id", "status": "connected", "bridge": {"type": "signal"}, "user": {"phoneNumber": "+15550000000"}}]
        with patch.object(auth.getpass, "getpass", return_value=SECRET):
            initial = auth.connect("beeper")
            repeated = auth.connect("beeper")
        self.assertEqual(initial[0]["id"], repeated[0]["id"])
        self.assertEqual(len(auth.list_accounts()), 1)
        self.assertIn("signal-id", initial[0]["label"])
        self.profile.return_value[0].pop("bridge")
        with patch.object(auth.getpass, "getpass", return_value=SECRET):
            fallback = auth.connect("beeper")
        self.assertTrue(fallback[0]["label"].startswith("Beeper"))

    def test_verified_identity_upsert_is_provider_isolated(self):
        first = auth._record("gmail", "first@example.test", "First", {"subject": "same-subject", "credentials": {"token": SECRET}})
        auth._save_records([first])
        second = auth._record("gmail", "renamed@example.test", "Renamed", {"subject": "same-subject", "credentials": {"token": "new-token"}})
        unrelated = auth._record("outlook", "first@example.test", "Outlook", {"subject": "same-subject", "cache": "cache"})
        auth._save_records([second, unrelated])
        self.assertEqual(first["id"], second["id"])
        self.assertNotEqual(first["id"], unrelated["id"])
        self.assertEqual(len(auth.list_accounts()), 2)
        self.assertEqual(auth.load_account(first["id"])["address"], "renamed@example.test")

    def test_duplicate_incoming_identity_is_not_partially_saved(self):
        records = [auth._record("gmail", "fixture@example.test", "Fixture", {"subject": "same"}) for count in range(2)]
        with self.assertRaises(auth.AuthError):
            auth._save_records(records)
        self.assertEqual(auth.list_accounts(), [])

    def test_microsoft_connect_verifies_profile_and_persists_isolated_cache(self):
        app, cache = self.microsoft()
        with patch.object(auth, "_microsoft", return_value=(app, cache)):
            result = auth.connect("outlook")
        app.acquire_token_interactive.assert_called_once_with(scopes=auth.SCOPES["outlook"], prompt="select_account", timeout=180)
        self.profile.assert_called_once_with(auth.MICROSOFT_PROFILE, SECRET)
        self.assertEqual(result[0]["capabilities"], ["email"])
        self.assertEqual(auth.load_account(result[0]["id"])["auth"]["home_account_id"], "home-id")

    def test_teams_rejects_personal_account(self):
        app, cache = self.microsoft("teams", consumer=True)
        with patch.object(auth, "_microsoft", return_value=(app, cache)), self.assertRaisesRegex(auth.AuthError, "work or school"):
            auth.connect("teams")
        self.profile.assert_not_called()
        self.assertEqual(auth.list_accounts(), [])

    def test_teams_uses_organizations_and_outlook_common(self):
        module = Mock()
        with patch.object(auth, "_dependency", return_value=module), patch.object(auth, "_session"):
            for provider, tenant in (("teams", "organizations"), ("outlook", "common")):
                auth._microsoft(provider, CLIENT_ID)
                self.assertEqual(module.PublicClientApplication.call_args.kwargs["authority"], "https://login.microsoftonline.com/" + tenant)

    def test_missing_client_configuration_prompts(self):
        app, cache = self.microsoft()
        (self.directory / "config.json").unlink()
        with patch("builtins.input", return_value=CLIENT_ID) as prompt, patch.object(auth, "_microsoft", return_value=(app, cache)):
            auth.connect("outlook")
        prompt.assert_called_once()

    def test_refresh_targets_exact_saved_account_and_never_interactive(self):
        self.save("outlook", {"client_id": CLIENT_ID, "cache": "old", "home_account_id": "wanted"})
        app, cache = Mock(), Mock()
        app.get_accounts.return_value = [{"home_account_id": "other"}, {"home_account_id": "wanted"}]
        app.acquire_token_silent.return_value = {"access_token": SECRET, "scope": "User.Read Mail.Send"}
        cache.serialize.return_value = "new"
        with patch.object(auth, "_microsoft", return_value=(app, cache)):
            self.assertEqual(auth.access_token(ACCOUNT_ID), SECRET)
        app.acquire_token_silent.assert_called_once_with(auth.SCOPES["outlook"], account={"home_account_id": "wanted"})
        app.acquire_token_interactive.assert_not_called()
        self.assertEqual(auth.load_account(ACCOUNT_ID)["auth"]["cache"], "new")

    def test_refresh_missing_identity_cannot_fall_back_to_another_account(self):
        self.save("teams", {"client_id": CLIENT_ID, "cache": "old", "home_account_id": "wanted"})
        app, cache = Mock(), Mock()
        app.get_accounts.return_value = [{"home_account_id": "other"}]
        with patch.object(auth, "_microsoft", return_value=(app, cache)), self.assertRaises(auth.AuthError):
            auth.access_token(ACCOUNT_ID)
        app.acquire_token_silent.assert_not_called()

    def test_msal_cached_success_can_omit_scope_after_library_scope_match(self):
        self.save("outlook", {"client_id": CLIENT_ID, "cache": "old", "home_account_id": "wanted"})
        app, cache = Mock(), Mock()
        app.get_accounts.return_value = [{"home_account_id": "wanted"}]
        app.acquire_token_silent.return_value = {"access_token": SECRET, "token_type": "Bearer", "expires_in": 300}
        cache.serialize.return_value = "cache"
        with patch.object(auth, "_microsoft", return_value=(app, cache)):
            self.assertEqual(auth.access_token(ACCOUNT_ID), SECRET)
        self.assertEqual(app.acquire_token_silent.call_args.args[0], auth.SCOPES["outlook"])

    def test_oauth_failure_never_echoes_raw_provider_error(self):
        app, cache = self.microsoft()
        app.acquire_token_interactive.side_effect = RuntimeError(SECRET)
        with patch.object(auth, "_microsoft", return_value=(app, cache)), self.assertRaises(auth.AuthError) as raised:
            auth.connect("outlook")
        self.assertNotIn(SECRET, str(raised.exception))
        self.assertIn("completing Microsoft sign-in", str(raised.exception))
        self.assertEqual(auth.list_accounts(), [])

    def test_google_flow_and_profile_validation(self):
        auth.configure_google(self.google_file())
        credentials = Mock(token=SECRET, refresh_token="fixture-refresh", granted_scopes=auth.SCOPES["gmail"])
        credentials.has_scopes.return_value = True
        credentials.to_json.return_value = json.dumps({"token": SECRET})
        flow = Mock()
        flow.run_local_server.return_value = credentials
        module = Mock()
        module.InstalledAppFlow.from_client_config.return_value = flow
        self.profile.return_value = {"sub": "subject", "email": "fixture@example.test", "email_verified": True}
        with patch.object(auth, "_dependency", return_value=module):
            result = auth.connect("gmail")
        self.assertEqual(result[0]["provider"], "gmail")
        self.assertTrue(module.InstalledAppFlow.from_client_config.call_args.kwargs["autogenerate_code_verifier"])
        self.assertEqual(flow.run_local_server.call_args.kwargs["host"], "127.0.0.1")
        self.assertEqual(flow.run_local_server.call_args.kwargs["timeout_seconds"], 180)
        self.assertIn("confirm whether the account was saved", flow.run_local_server.call_args.kwargs["success_message"])
        self.assertNotIn("Account authorized", flow.run_local_server.call_args.kwargs["success_message"])
        flow.oauth2session.close.assert_called_once()
        self.assertNotIn(SECRET, json.dumps(result))
        self.profile.return_value["email_verified"] = False
        with patch.object(auth, "_dependency", return_value=module), self.assertRaises(auth.AuthError):
            auth.connect("gmail")

    def test_google_token_errors_report_stage_without_provider_details(self):
        auth.configure_google(self.google_file())
        scope_error = Warning(SECRET)
        scope_error.old_scope = [SECRET]
        scope_error.new_scope = [SECRET, "another-scope"]
        for error, message in ((RuntimeError(SECRET), "completing Google sign-in"),
                               (scope_error, "changed permission list")):
            with self.subTest(message=message):
                flow = Mock()
                flow.run_local_server.side_effect = error
                module = Mock()
                module.InstalledAppFlow.from_client_config.return_value = flow
                with patch.object(auth, "_dependency", return_value=module), self.assertRaises(auth.AuthError) as raised:
                    auth.connect("gmail")
                self.assertIn(message, str(raised.exception))
                self.assertNotIn(SECRET, str(raised.exception))
                flow.oauth2session.close.assert_called_once()
                self.assertEqual(auth.list_accounts(), [])
                self.profile.assert_not_called()

    def test_local_save_error_does_not_report_a_connected_account(self):
        app, cache = self.microsoft()
        with patch.object(auth, "_microsoft", return_value=(app, cache)), \
                patch.object(auth, "_save_records", side_effect=OSError(SECRET)), \
                self.assertRaises(auth.AuthError) as raised:
            auth.connect("outlook")
        self.assertIn("saving the account locally", str(raised.exception))
        self.assertNotIn(SECRET, str(raised.exception))
        self.assertEqual(auth.list_accounts(), [])

    def test_google_refresh_forces_official_endpoint_and_persists_privately(self):
        self.save("gmail", {"credentials": {"token_uri": "https://example.test/ignored", "refresh_token": "fixture-refresh"}, "subject": "subject"})
        credentials = Mock(valid=False, token=SECRET, granted_scopes=auth.SCOPES["gmail"])
        credentials.to_json.return_value = json.dumps({"token": SECRET, "refresh_token": "fixture-refresh"})
        credentials_module, request_module = Mock(), Mock()
        credentials_module.Credentials.from_authorized_user_info.return_value = credentials

        def dependency(name, package):
            return credentials_module if name == "google.oauth2.credentials" else request_module

        with patch.object(auth, "_dependency", side_effect=dependency), patch.object(auth, "_session") as session:
            session.return_value.__enter__ = Mock(return_value=Mock())
            session.return_value.__exit__ = Mock(return_value=False)
            self.assertEqual(auth.access_token(ACCOUNT_ID), SECRET)
        self.assertEqual(credentials_module.Credentials.from_authorized_user_info.call_args.args[0]["token_uri"], auth.GOOGLE_TOKEN)
        credentials.refresh.assert_called_once()
        self.assertNotIn(SECRET, json.dumps(auth.list_accounts()))

    def test_profile_transport_fixed_endpoint_no_proxy_no_redirect(self):
        self.network.stop()
        response = Mock(status_code=200)
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.iter_content.return_value = [b'{"id":"fixture"}']
        session = Mock()
        session.__enter__ = Mock(return_value=session)
        session.__exit__ = Mock(return_value=False)
        session.get.return_value = response
        with patch.object(auth, "_session", return_value=session):
            self.assertEqual(auth._profile(auth.MICROSOFT_PROFILE, SECRET), {"id": "fixture"})
            self.assertFalse(session.get.call_args.kwargs["allow_redirects"])
            self.assertEqual(session.get.call_args.kwargs["timeout"], (3, 10))
            with self.assertRaises(auth.AuthError):
                auth._profile("https://example.test", SECRET)
        self.network.start()

    def test_bounded_sessions_disable_proxy_and_cap_library_timeouts(self):
        session = Mock()
        original = session.request
        auth._bounded_session(session)
        session.request("GET", auth.GOOGLE_PROFILE, timeout=600)
        self.assertFalse(session.trust_env)
        self.assertEqual(original.call_args.kwargs["timeout"], (3, 15))

    def test_invalid_stored_google_endpoint_is_rechecked_before_oauth(self):
        auth.configure_google(self.google_file())
        with auth._locked() as directory:
            config = auth._config(directory)
            config["google"]["installed"]["token_uri"] = "https://example.test/steal"
            auth._write(directory, "config.json", config)
        module = Mock()
        with patch.object(auth, "_dependency", return_value=module), self.assertRaises(auth.AuthError):
            auth.connect("gmail")
        module.InstalledAppFlow.from_client_config.assert_not_called()

    def test_malformed_desktop_config_is_safe_error(self):
        for value in (None, [], {"installed": None}, {"installed": {"client_id": None}}):
            with self.assertRaises(auth.AuthError):
                auth._google_config(value)

    def test_missing_send_permission_is_not_connected(self):
        app, cache = self.microsoft()
        app.acquire_token_interactive.return_value["scope"] = "User.Read"
        with patch.object(auth, "_microsoft", return_value=(app, cache)), self.assertRaisesRegex(auth.AuthError, "permissions"):
            auth.connect("outlook")
        self.profile.assert_not_called()
        self.assertEqual(auth.list_accounts(), [])
        with self.assertRaises(auth.AuthError):
            auth._check_scopes("gmail", ["openid", "email"])
        auth._check_scopes("gmail", ["openid", "email", "https://www.googleapis.com/auth/gmail.send"])
        auth._check_scopes("teams", "https://graph.microsoft.com/User.Read Chat.ReadBasic ChatMessage.Send")

    def test_status_cli_never_outputs_credentials(self):
        self.save()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(auth.main(["status"]), 0)
        self.assertTrue(json.loads(output.getvalue())["ok"])
        self.assertNotIn(SECRET, output.getvalue())


if __name__ == "__main__":
    unittest.main()
