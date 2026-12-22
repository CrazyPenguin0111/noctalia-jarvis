import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import actions


class ValidationTests(unittest.TestCase):
    def validate(self, kind, value):
        return actions.validate_actions([{"kind": kind, "value": value}])[0]

    def test_bounded_percentages(self):
        for kind, value, expected in [("volume", "000", "0"), ("volume", "100", "100"), ("brightness", "5", "5")]:
            with self.subTest(kind=kind, value=value):
                self.assertEqual(self.validate(kind, value)["value"], expected)
        for kind, value in [("volume", "101"), ("volume", "-1"), ("brightness", "0"), ("brightness", "4"), ("volume", "NaN"), ("volume", "1.5"), ("volume", "١")]:
            with self.subTest(kind=kind, value=value), self.assertRaises(ValueError):
                self.validate(kind, value)

    def test_message_drafts_are_bounded_and_cannot_mix_with_actions(self):
        value = json.dumps({"account_id": "saved-account", "recipient": "person@example.com", "subject": "Update", "text": "Hello"})
        action = self.validate("message", value)
        self.assertEqual(action, {"kind": "message", "value": value})
        for invalid in ("[]", "not JSON", "{}", json.dumps({"account_id": "saved", "text": "Hello", "bcc": "other@example.com"})):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.validate("message", invalid)
        with self.assertRaises(ValueError):
            actions.validate_actions([action, {"kind": "mute", "value": "toggle"}])

    def test_shape_count_and_types(self):
        invalid = [None, {}, "[]", [None], [{}], [{"kind": "mute", "value": "toggle", "shell": True}], [{"kind": "volume", "value": 50}], [{"kind": True, "value": "on"}], [{"kind": "mute", "value": "toggle"}] * 7]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):
                actions.validate_actions(value)
        self.assertEqual(actions.validate_actions([]), [])

    def test_unknown_actions_and_injection_rejected(self):
        for kind, value in [("shell", "touch /tmp/example"), ("shutdown", "now"), ("volume", "50;echo hi"), ("media", "play\nstop"), ("theme", "dark && echo hi"), ("open_folder", "../../tmp"), ("dnd", "on\x00"), ("mute", "off")]:
            with self.subTest(kind=kind, value=value), self.assertRaises(ValueError):
                self.validate(kind, value)

    def test_enum_normalization(self):
        self.assertEqual(self.validate(" THEME ", " Light "), {"kind": "theme", "value": "light"})

    def test_urls(self):
        for value in ["https://example.com/path?q=hello%20world#part", "http://localhost:8080/", "https://[::1]/", "https://例え.jp/"]:
            with self.subTest(value=value):
                self.assertEqual(self.validate("website", value)["value"], value)
        invalid = ["file:///etc/passwd", "javascript:alert(1)", "https:///path", "https://user:password@example.com", "https://user@example.com", "https://example.com\n", "https://example.com/%0ahello", "https://example.com/%00", "https://example.com\\@bad.test", "https://exa mple.com", "https://example.com:99999", "https://example.com:0", "https://-bad.test", "https://bad..test", "https://example.com/\u202ehello", "https://example.com/" + "a" * 2048]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.validate("website", value)

    def test_launch_is_allowlisted_and_takes_no_arguments(self):
        with patch.object(actions, "_app_catalog", return_value={"firefox": Path("/apps/firefox.desktop")}):
            self.assertEqual(self.validate("launch", "FIREFOX")["value"], "firefox")
            for value in ["sh", "firefox --private", "firefox; echo hi", "/apps/firefox.desktop"]:
                with self.subTest(value=value), self.assertRaises(ValueError):
                    self.validate("launch", value)

    def test_text_bounds_and_literal_clipboard(self):
        text = " hello\n$(example)\tworld "
        self.assertEqual(self.validate("clipboard", text)["value"], text)
        for kind, value in [("search", ""), ("search", "x" * 501), ("clipboard", " " * 5), ("clipboard", "x" * 4001), ("clipboard", "\x1b[2J"), ("search", "hello\nworld")]:
            with self.subTest(kind=kind, value=value), self.assertRaises(ValueError):
                self.validate(kind, value)

    def test_confirmation_and_prompt_guidance(self):
        self.assertEqual(actions.CONFIRM_ACTIONS, {"website", "search", "launch", "clipboard", "music"})
        with patch.object(actions, "_app_catalog", return_value={"firefox": Path("/apps/firefox.desktop")}):
            guidance = actions.available_actions()
        for expected in ["firefox", "confirmation", "Do not claim an action succeeded", "0..100", "5..100"]:
            self.assertIn(expected, guidance)

    def test_targeted_music_actions_accept_only_fixed_clients_and_controls(self):
        for client in ("spotify", "youtube-music", "auto"):
            for command in ("play", "pause", "toggle", "next", "previous", "stop"):
                value = client + ":" + command
                self.assertEqual(self.validate("music", value)["value"], value)
        for value in ("all:stop", "spotify:delete", "spotify:play;id", "youtube-music:play:extra", "spotify:play\n"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.validate("music", value)


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        self.run_patch = patch.object(actions.subprocess, "run")
        self.run = self.run_patch.start()
        self.addCleanup(self.run_patch.stop)
        self.run.return_value = subprocess.CompletedProcess([], 0, "ok\n", "")
        self.which_patch = patch.object(actions.shutil, "which", side_effect=lambda name: f"/usr/bin/{name}")
        self.which_patch.start()
        self.addCleanup(self.which_patch.stop)

    def execute(self, kind, value):
        return actions.execute_action({"kind": kind, "value": value})

    def test_native_commands_and_percent_unambiguity(self):
        examples = [
            ("volume", "1", ["volume-set", "1%"]),
            ("brightness", "55", ["brightness-set", "55%"]),
            ("media", "pause", ["media", "pause"]),
            ("mute", "toggle", ["volume-mute"]),
            ("dnd", "on", ["notification-dnd-set", "on"]),
            ("dnd", "toggle", ["notification-dnd-toggle"]),
            ("nightlight", "off", ["nightlight-disable"]),
            ("theme", "dark", ["theme-mode-set", "dark"]),
        ]
        for kind, value, expected in examples:
            with self.subTest(kind=kind, value=value):
                self.assertIn("Completed:", self.execute(kind, value))
                self.assertEqual(self.run.call_args.args[0], ["/usr/bin/noctalia", "msg", *expected])
                self.assertIs(self.run.call_args.kwargs["shell"], False)
                self.assertEqual(self.run.call_args.kwargs["timeout"], 15)

    def test_executor_revalidates_before_running(self):
        with self.assertRaises(ValueError):
            self.execute("media", "play; example")
        self.run.assert_not_called()

    def test_music_preserves_target_and_actual_result_instead_of_global_media(self):
        with patch("music_control.MusicControl.control", return_value={"message": "Playback not yet verified."}) as control:
            self.assertEqual(self.execute("music", "youtube-music:play"), "Playback not yet verified.")
        control.assert_called_once_with("play", "youtube-music")
        self.run.assert_not_called()

    def test_clipboard_passes_literal_as_single_argument(self):
        text = "$(example); `example`\nhello"
        self.assertIn("Copied", self.execute("clipboard", text))
        self.assertEqual(self.run.call_args.args[0], ["/usr/bin/noctalia", "msg", "clipboard-copy", text])

    def test_search_encodes_query(self):
        self.execute("search", "cats & dogs; example")
        self.assertEqual(self.run.call_args.args[0], ["/usr/bin/xdg-open", "https://www.google.com/search?q=cats+%26+dogs%3B+example"])

    def test_website_passes_single_url(self):
        self.execute("website", "https://example.com/?name=hello&second=world")
        self.assertEqual(len(self.run.call_args.args[0]), 2)

    def test_launch_uses_fixed_desktop_entry(self):
        with patch.object(actions, "_app_catalog", return_value={"firefox": Path("/apps/firefox.desktop")}):
            self.execute("launch", "firefox")
        self.assertEqual(self.run.call_args.args[0], ["/usr/bin/gio", "launch", "/apps/firefox.desktop"])

    def test_open_folder_checks_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            self.run.return_value = subprocess.CompletedProcess([], 0, folder + "\n", "")
            self.execute("open_folder", "downloads")
            self.assertEqual(self.run.call_args_list[0].args[0], ["/usr/bin/xdg-user-dir", "DOWNLOAD"])
            self.assertEqual(self.run.call_args_list[1].args[0], ["/usr/bin/xdg-open", folder])
        self.run.reset_mock()
        self.run.return_value = subprocess.CompletedProcess([], 0, "/nonexistent/jarvis-test-path\n", "")
        with self.assertRaises(RuntimeError):
            self.execute("open_folder", "documents")
        self.assertEqual(self.run.call_count, 1)

    def test_errors_and_timeouts_are_not_reported_as_success(self):
        for response in [subprocess.CompletedProcess([], 1, "", "unavailable"), subprocess.CompletedProcess([], 0, "error: no player\n", "")]:
            with self.subTest(response=response):
                self.run.return_value = response
                with self.assertRaises(RuntimeError):
                    self.execute("media", "play")
        self.run.side_effect = subprocess.TimeoutExpired(["noctalia"], 15)
        with self.assertRaisesRegex(RuntimeError, "outcome is unknown"):
            self.execute("media", "play")

    def test_missing_tool(self):
        with patch.object(actions.shutil, "which", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "not installed"):
                self.execute("volume", "10")
        self.run.assert_not_called()


class CatalogTests(unittest.TestCase):
    def test_catalog_uses_known_apps_and_ignores_hidden_entries(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            (folder / "firefox.desktop").write_text("[Desktop Entry]\nType=Application\nExec=firefox %u\n", encoding="utf-8")
            (folder / "kitty.desktop").write_text("[Desktop Entry]\nType=Application\nExec=kitty\nHidden=true\n", encoding="utf-8")
            (folder / "untrusted.desktop").write_text("[Desktop Entry]\nType=Application\nExec=example\n", encoding="utf-8")
            with patch.object(actions, "_desktop_dirs", return_value=[folder]), patch.object(actions.shutil, "which", return_value="/usr/bin/gio"):
                catalog = actions._app_catalog()
            self.assertEqual(set(catalog), {"firefox", "browser"})
            self.assertEqual(catalog["browser"], folder / "firefox.desktop")


if __name__ == "__main__":
    unittest.main()
