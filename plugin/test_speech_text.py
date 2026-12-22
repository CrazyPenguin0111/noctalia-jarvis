import unittest

from speech_text import normalize_for_speech


class SpeechTextTests(unittest.TestCase):
    def test_weather_units_and_markup_are_spoken_naturally(self):
        self.assertEqual(normalize_for_speech("**Tonight:** 32°F, with wind at **12 mph**."),
                         "Tonight: 32 degrees Fahrenheit, with wind at 12 miles per hour.")

    def test_temperatures_preserve_signs_decimals_and_ranges(self):
        cases = {
            "-4.5°F": "minus 4.5 degrees Fahrenheit",
            "−4.5 °C": "minus 4.5 degrees Celsius",
            "+1 F": "plus 1 degree Fahrenheit",
            "1.0 degrees C": "1.0 degree Celsius",
            "32℉ and 0℃": "32 degrees Fahrenheit and 0 degrees Celsius",
            "50–60°F": "50 to 60 degrees Fahrenheit",
            "-5--2°C": "minus 5 to minus 2 degrees Celsius",
            "10 to 20 mph": "10 to 20 miles per hour",
            "45°": "45 degrees",
            "Measured in °F or mph.": "Measured in degrees Fahrenheit or miles per hour.",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(normalize_for_speech(source), expected)

    def test_common_measurements_preserve_unit_meaning(self):
        cases = {
            "1 mph": "1 mile per hour", "12MPH": "12 miles per hour",
            "30 km/h": "30 kilometres per hour", "5.5 m/s": "5.5 metres per second",
            "1 ft": "1 foot", "6ft": "6 feet", "1,200 km": "1200 kilometres",
            "50%": "50 percent", "3.5 GHz": "3.5 gigahertz", "16 GB": "16 gigabytes",
            "1 MB/s": "1 megabyte per second", "5 Mbps": "5 megabits per second",
            "1 GiB": "1 gibibyte", "12 ms": "12 milliseconds",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(normalize_for_speech(source), expected)

    def test_letters_names_paths_dates_and_ambiguous_units_are_not_expanded(self):
        for source in ("Ctrl+F", "F-35", "C++", "grade F", "Drive C:", "Dr. Smith", "GPT-5.4",
                       "2026-12-20", "/tmp/32F/file", "32Fahrenheit", "3 in the queue", "5 m", "can't", "3.14",
                       "32F.txt", "C:\\32F\\weather.txt", "a*b.txt", "/tmp/a*b"):
            with self.subTest(source=source):
                self.assertEqual(normalize_for_speech(source), source)

    def test_markdown_headings_lists_and_links_keep_the_meaning(self):
        source = "## Weather\n- **Clear** skies\n- Wind: _10 mph_\n[Forecast](https://example.com/weather)."
        self.assertEqual(normalize_for_speech(source),
                         "Weather. Clear skies. Wind: 10 miles per hour. Forecast.")
        self.assertEqual(normalize_for_speech("1. First item\n2. Second item"), "First item. Second item")
        self.assertEqual(normalize_for_speech("~~Old~~ and `new`"), "Old and new")

    def test_code_blocks_are_left_on_screen_including_truncated_blocks(self):
        for source in ("```sh\necho '*?.,'\n```", "```python\nprint('unfinished')", "~~~sh\necho hello\n~~~"):
            with self.subTest(source=source):
                self.assertEqual(normalize_for_speech(source), "Code is shown on screen.")

    def test_raw_links_and_phoneme_delimiters_are_not_spoken_as_syntax(self):
        self.assertEqual(normalize_for_speech("See https://example.com/file?q=1."), "See link shown on screen.")
        self.assertEqual(normalize_for_speech("[[hello]] & goodbye"), "hello and goodbye")

    def test_sentence_punctuation_and_numeric_operations_keep_prosody_and_meaning(self):
        self.assertEqual(normalize_for_speech("Yes, sir. Ready? Absolutely!"), "Yes, sir. Ready? Absolutely!")
        self.assertEqual(normalize_for_speech("3 * 4 = 12"), "3 times 4 = 12")
        self.assertEqual(normalize_for_speech("2**3 = 8"), "2 to the power of 3 = 8")
        self.assertEqual(normalize_for_speech("x*y"), "x times y")
        self.assertEqual(normalize_for_speech("`32F.txt`"), "32F.txt")
        self.assertEqual(normalize_for_speech("Wait 5–10 minutes."), "Wait 5 to 10 minutes.")

    def test_interrupt_phrase_is_described_not_synthesized_verbatim(self):
        for source in ("Jarvis stop", "JARVIS, STOP", "Hey Jarvis—stop", "**Jarvis**, **stop**", "Jarvis. Stop",
                       "<b>Jarvis</b> <em>stop</em>", "Jarvis&#44; stop"):
            with self.subTest(source=source):
                self.assertEqual(normalize_for_speech(source), "Jarvis, followed by the word stop")
        self.assertEqual(normalize_for_speech("Jarvis stopped talking"), "Jarvis stopped talking")

    def test_empty_or_formatting_only_input_has_nothing_to_speak(self):
        for source in ("", "   ", "***", "### ", "---", "...?!"):
            with self.subTest(source=source):
                self.assertEqual(normalize_for_speech(source), "")


if __name__ == "__main__":
    unittest.main()
