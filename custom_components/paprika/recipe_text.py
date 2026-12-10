"""Turn Paprika recipe text into plain, structured data for the recipe library services.

Recipe text is untrusted input. Everything here returns plain text: any HTML in the
source is reduced to its text, and callers that display it must escape it.
"""

from __future__ import annotations

from html.parser import HTMLParser
import re
from typing import TypedDict

from .recipe_format import _header_text, _lines

_FRACTIONS = {"½": 1 / 2, "¼": 1 / 4, "¾": 3 / 4, "⅓": 1 / 3, "⅔": 2 / 3}
_FRACTION_CHARS = "".join(_FRACTIONS)

# A number: "1 1/2", "1/2", "1.5", "1½", "1 ½" or "½".
_NUM = rf"(?:\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?(?:\s?[{_FRACTION_CHARS}])?|[{_FRACTION_CHARS}])"
# A number or a range of them: "25-30", "25\u201330" (en dash), "1 to 2".
_DASHES = "-\u2013\u2014"  # hyphen, en dash, em dash
_RANGE = rf"{_NUM}(?:\s*(?:[{_DASHES}]|to)\s*{_NUM})?"
_RANGE_SPLIT = re.compile(rf"\s*(?:[{_DASHES}]|\bto\b)\s*")
_HOURS = r"(?:hours?|hrs?)\b"
_MINUTES = r"(?:minutes?|mins?)\b"
# "1 hour", "1 hour 30 minutes", "1 hr and 15 min", "10 minutes", "25-30 min".
# The lookbehind stops a match starting part-way through a number or word.
_TIMER = re.compile(
    rf"(?<![\w.,/])(?:(?P<hours>{_RANGE})\s*{_HOURS}"
    rf"(?:,?\s*(?:and\s+)?(?P<extra>{_RANGE})\s*{_MINUTES})?"
    rf"|(?P<minutes>{_RANGE})\s*{_MINUTES})",
    re.IGNORECASE,
)


class Timer(TypedDict):
    minutes: int
    label: str
    start: int
    end: int


class IngredientLine(TypedDict):
    kind: str  # "header" or "item"
    text: str


class DirectionLine(TypedDict):
    kind: str  # "header" or "step"
    text: str
    timers: list[Timer]


class _TextExtractor(HTMLParser):
    _BREAKS = frozenset({"br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in self._BREAKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._BREAKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def plain_text(text: str | None) -> str:
    """Return `text` with any HTML tags removed and entities decoded."""
    if not text:
        return ""
    if "<" not in text and "&" not in text:
        return text.strip()
    parser = _TextExtractor()
    parser.feed(text)
    parser.close()
    joined = "".join(parser.parts)
    return re.sub(r"\n{3,}", "\n\n", joined).strip()


def _number(text: str) -> float:
    text = text.strip()
    total = 0.0
    for part in text.split():
        if "/" in part:
            numerator, denominator = part.split("/")
            total += int(numerator) / int(denominator) if int(denominator) else 0
            continue
        digits = part
        if part[-1] in _FRACTIONS:
            total += _FRACTIONS[part[-1]]
            digits = part[:-1]
        if digits:
            total += float(digits)
    return total


def _upper(range_text: str) -> float:
    """The upper bound of "25-30" (30), or the number itself."""
    return _number(_RANGE_SPLIT.split(range_text.strip())[-1])


def find_timers(text: str) -> list[Timer]:
    """Find durations in a direction step, with their character offsets in `text`.

    A range counts as its upper bound. Only hours and minutes are recognised, so
    temperatures and quantities ("350°F", "2 cups") are never matched.
    """
    timers: list[Timer] = []
    for match in _TIMER.finditer(text):
        if match.group("hours"):
            minutes = _upper(match.group("hours")) * 60
            if match.group("extra"):
                minutes += _upper(match.group("extra"))
        else:
            minutes = _upper(match.group("minutes"))
        rounded = round(minutes)
        if rounded <= 0:
            continue
        timers.append(
            Timer(minutes=rounded, label=match.group(0), start=match.start(), end=match.end())
        )
    return timers


def parse_ingredients(text: str | None) -> list[IngredientLine]:
    """Split ingredients into headers and items, as recipe_format does."""
    lines: list[IngredientLine] = []
    for line in _lines(plain_text(text)):
        if (header := _header_text(line)) is not None:
            lines.append(IngredientLine(kind="header", text=header))
        else:
            lines.append(IngredientLine(kind="item", text=line))
    return lines


def parse_directions(text: str | None) -> list[DirectionLine]:
    """Split directions into headers and steps, each step with its timers."""
    lines: list[DirectionLine] = []
    for line in _lines(plain_text(text)):
        if (header := _header_text(line)) is not None:
            lines.append(DirectionLine(kind="header", text=header, timers=[]))
        else:
            lines.append(DirectionLine(kind="step", text=line, timers=find_timers(line)))
    return lines
