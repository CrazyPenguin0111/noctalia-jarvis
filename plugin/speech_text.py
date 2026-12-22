"""Prepare a speech-only copy of replies without changing displayed content."""

import html
import re


NUMBER = r"[+-]?(?:\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)"
UNITS = {
    "mph": ("mile per hour", "miles per hour"),
    "MPH": ("mile per hour", "miles per hour"),
    "km/h": ("kilometre per hour", "kilometres per hour"),
    "kph": ("kilometre per hour", "kilometres per hour"),
    "m/s": ("metre per second", "metres per second"),
    "km": ("kilometre", "kilometres"),
    "cm": ("centimetre", "centimetres"),
    "mm": ("millimetre", "millimetres"),
    "mi": ("mile", "miles"),
    "ft": ("foot", "feet"),
    "kg": ("kilogram", "kilograms"),
    "ms": ("millisecond", "milliseconds"),
    "%": ("percent", "percent"),
    "Hz": ("hertz", "hertz"),
    "kHz": ("kilohertz", "kilohertz"),
    "MHz": ("megahertz", "megahertz"),
    "GHz": ("gigahertz", "gigahertz"),
    "KB": ("kilobyte", "kilobytes"),
    "MB": ("megabyte", "megabytes"),
    "GB": ("gigabyte", "gigabytes"),
    "TB": ("terabyte", "terabytes"),
    "KiB": ("kibibyte", "kibibytes"),
    "MiB": ("mebibyte", "mebibytes"),
    "GiB": ("gibibyte", "gibibytes"),
    "TiB": ("tebibyte", "tebibytes"),
    "Mbps": ("megabit per second", "megabits per second"),
    "Gbps": ("gigabit per second", "gigabits per second"),
}
for unit in ("KB", "MB", "GB", "KiB", "MiB", "GiB"):
    UNITS[unit + "/s"] = tuple(name + " per second" for name in UNITS[unit])

UNIT_PATTERN = "|".join(re.escape(unit) for unit in sorted(UNITS, key=len, reverse=True))
MEASUREMENT = re.compile(
    rf"(?<![\w./\\])(?P<first>{NUMBER})(?:\s*(?:-|–|—|to)\s*(?P<last>{NUMBER}))?\s*"
    rf"(?P<unit>°\s*[FCfc]|degrees?\s+[FC]|[FC]|{UNIT_PATTERN}|°)(?![\w/\\]|\.[A-Za-z])"
)


def _spoken_number(value):
    value = value.replace(",", "")
    if value.startswith("-"):
        return "minus " + value[1:]
    if value.startswith("+"):
        return "plus " + value[1:]
    return value


def _measurement(match):
    first, last, unit = match.group("first", "last", "unit")
    singular = last is None and abs(float(first.replace(",", ""))) == 1
    temperature = re.fullmatch(r"(?:°\s*|degrees?\s+)?([FCfc])", unit)
    if temperature:
        name = "degree" if singular else "degrees"
        name += " Fahrenheit" if temperature[1].upper() == "F" else " Celsius"
    elif unit == "°":
        name = "degree" if singular else "degrees"
    else:
        name = UNITS[unit][0 if singular else 1]
    value = _spoken_number(first)
    if last is not None:
        value += " to " + _spoken_number(last)
    return value + " " + name


def normalize_for_speech(text):
    """Remove presentation syntax and expand unambiguous numeric units.

    Sentence punctuation stays as silent prosody cues. Literal stop commands
    are described instead of voiced verbatim to reduce playback self-triggering.
    """
    text = html.unescape(text).replace("℉", "°F").replace("℃", "°C").replace("−", "-")
    text = re.sub(r"(?ms)^\s{0,3}(?:```|~~~)[^\n]*\n.*?(?:^\s{0,3}(?:```|~~~)[ \t]*(?:\n|$)|\Z)",
                  "Code is shown on screen.\n", text)
    text = re.sub(r"</?(?:strong|em|b|i|u|p|div|span|br|h[1-6])\b[^>]*>", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"!?\[([^\]\n]+)\]\([^\s)]+(?:\s+\"[^\"]*\")?\)", r"\1", text)
    text = re.sub(r"https?://[^\s<>()]+", lambda match: "link shown on screen" +
                  match[0][len(match[0].rstrip(".,!?;:")):], text)
    text = text.replace("[[", "").replace("]]", "")
    text = re.sub(r"(?m)^[ \t]{0,3}#{1,6}[ \t]+", "", text)
    text = re.sub(r"(?m)^[ \t]*>[ \t]?", "", text)
    text = re.sub(r"(?m)^[ \t]*(?:[-*+]|\d+[.)])[ \t]+", "", text)
    text = re.sub(r"(?m)^[ \t]*(?:-{3,}|\*{3,}|_{3,})[ \t]*$", "", text)
    text = re.sub(r"(?<!\w)(\*{1,3})(?=\S)(.+?)(?<=\S)\1(?!\w)", r"\2", text)
    text = re.sub(rf"(?<![\w./\\])([A-Za-z]|{NUMBER})\s*(\*\*|\*)\s*([A-Za-z]|{NUMBER})(?![\w./\\])",
                  lambda match: match[1] + (" to the power of " if match[2] == "**" else " times ") + match[3], text)
    text = re.sub(r"(?<![\w*])\*+(?![\w*])|`+|~~", "", text)
    text = re.sub(r"(?<!\w)_{1,2}(.+?)_{1,2}(?!\w)", r"\1", text)
    text = MEASUREMENT.sub(_measurement, text)
    text = re.sub(r"(?<!\w)(mph|MPH)(?!\w)", "miles per hour", text)
    text = re.sub(r"°\s*([FCfc])\b", lambda match: "degrees " +
                  ("Fahrenheit" if match[1].upper() == "F" else "Celsius"), text)
    text = re.sub(r"\s*&\s*", " and ", text)
    text = re.sub(rf"(?<![\w.])({NUMBER})\s*[—–]\s*({NUMBER})(?![\w.])",
                  lambda match: _spoken_number(match[1]) + " to " + _spoken_number(match[2]), text)
    text = re.sub(r"[—–]", ", ", text)
    text = re.sub(r"(?<=[\w)])\s*\n+\s*", ". ", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    text = re.sub(r"\b(?:hey[\W_]+)?jarvis[\W_]+stop\b", "Jarvis, followed by the word stop", text,
                  flags=re.IGNORECASE)
    return text if any(character.isalnum() for character in text) else ""
