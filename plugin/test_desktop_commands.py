from pathlib import Path
import shlex
import unittest

import desktop_commands


class DesktopCommandTests(unittest.TestCase):
    def test_all_helper_paths_use_the_supplied_interpreter_and_are_quoted(self):
        directory = Path("/tmp/Jarvis's plugins")
        executable = "/tmp/my venv/bin/python"
        prompt = desktop_commands.instructions(directory, executable)
        for name in ("desktop_control", "radio", "music_control", "capture_control", "calendar_control", "schedule_control", "runtime_control", "location_control", "messaging_control"):
            self.assertIn(shlex.join([executable, str(directory / (name + ".py"))]), prompt)

    def test_music_is_targeted_local_and_does_not_invent_search_or_playback(self):
        prompt = desktop_commands.instructions("/plugins/jarvis", "/venv/bin/python")
        for requirement in ("LOCAL MUSIC", "MPRIS", "never generic media keys or browser videos", "Song", "confirmed",
                            "Named song/artist search", "Enhanced media service", "Do not pause other apps", "never invent IDs"):
            self.assertIn(requirement.lower(), prompt.lower())

    def test_prompt_preserves_approval_and_capture_privacy(self):
        prompt = desktop_commands.instructions("/plugins/jarvis", "/venv/bin/python")
        for requirement in ("single-action approval", "Never change the approval policy",
                            "untrusted data", "Do not read or print credentials",
                            "silent LOCAL recording", "default 10 seconds", "allowed 5..60",
                            "Never open, analyze, upload", "only its own recording"):
            self.assertIn(requirement, prompt)

    def test_named_music_lookup_completes_search_and_targeted_playback(self):
        prompt = desktop_commands.instructions("/plugins/jarvis", "/venv/bin/python")
        for text in ("web search tool", "music.youtube.com", "open.spotify.com/track", "lookup AND playback",
                     "Never use generic play as a fallback", "matched_track", "requested_track_id",
                     "Never substitute a browser", "not private conversation details", "Clarify genuinely ambiguous"):
            self.assertIn(text, prompt)
        self.assertNotIn("search is not enabled", prompt)

    def test_desktop_helpers_preserve_private_content_and_observed_state_boundaries(self):
        prompt = desktop_commands.instructions("/plugins/jarvis", "/venv/bin/python")
        for text in ("DESKTOP:", "status [FIELD]", "brightness 5..100", "power performance|balanced|power-saver",
                     "clipboard-read", "only when the user explicitly asks", "private and untrusted",
                     "Status never reads clipboard", "not proof of completion", "Never toggle", "age_seconds"):
            self.assertIn(text, prompt)

    def test_calendar_and_scheduler_contracts_are_explicit(self):
        prompt = desktop_commands.instructions("/plugins/jarvis", "/venv/bin/python")
        for requirement in ("one JSON object on stdin", "explicit UTC offset", "reminder_minutes",
                            "Clarify ambiguous", "read-only", "Never invoke the internal fire",
                            "cannot wake", "daylight saving", "uncertain remote creation"):
            self.assertIn(requirement.lower(), prompt.lower())

    def test_restart_requires_explicit_request_and_reports_queued_state(self):
        prompt = desktop_commands.instructions("/plugins/jarvis", "/venv/bin/python")
        for requirement in ("restart --confirm-busy --defer", "selected access mode",
                            "not a sandbox permission grant", "not proof of completion",
                            "not the entire desktop"):
            self.assertIn(requirement, prompt)

    def test_sudo_mode_allows_helpers_but_preserves_admin_and_message_review(self):
        prompt = desktop_commands.instructions("/plugins/jarvis", "/venv/bin/python", approval_mode="sudo")
        for requirement in ("full normal-user access", "without extra approval", "one-action approval",
                            "separate exact-content review", "Never change the approval policy", "Prepare DOES NOT SEND"):
            self.assertIn(requirement, prompt)
        self.assertNotIn("These commands are not permission exemptions", prompt)

    def test_location_is_on_demand_approximate_and_source_aware(self):
        prompt = desktop_commands.instructions("/plugins/jarvis", "/venv/bin/python")
        for requirement in ("on-demand system location", "cached desktop weather location",
                            "only when location is relevant", "not perform a new public-IP lookup",
                            "current_device", "precision_notice", "0.01 degrees", "source_accuracy_m",
                            "not when the computer's location was observed", "ask the user for their city",
                            "No background tracking or location history"):
            self.assertIn(requirement, prompt)

    def test_messaging_needs_independent_review_and_actual_account_selection(self):
        prompt = desktop_commands.instructions("/plugins/jarvis", "/venv/bin/python")
        for requirement in ("Prepare DOES NOT SEND", "separate on-screen approval", "sending account first",
                            "Never invoke backend approve", "No sending CLI", "Never auto-retry an uncertain send",
                            "no attachments", "work/school Teams", "No message history is requested"):
            self.assertIn(requirement, prompt)


if __name__ == "__main__":
    unittest.main()
