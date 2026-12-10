"""Tests for turning recipe text into the library services' structured, plain-text form."""

import pytest

from custom_components.paprika.recipe_text import (
    find_timers,
    parse_directions,
    parse_ingredients,
    plain_text,
)


def test_ingredients_split_into_headers_and_items() -> None:
    lines = parse_ingredients("**SAUCE**\n1 tin tomatoes\n\nDRESSING:\n2 tbsp oil\n")

    assert lines == [
        {"kind": "header", "text": "SAUCE"},
        {"kind": "item", "text": "1 tin tomatoes"},
        {"kind": "header", "text": "DRESSING:"},
        {"kind": "item", "text": "2 tbsp oil"},
    ]


def test_directions_split_into_headers_and_steps_with_timers() -> None:
    lines = parse_directions("FOR THE BASE:\nBake for 10 minutes.\nLeave to cool.")

    assert lines == [
        {"kind": "header", "text": "FOR THE BASE:", "timers": []},
        {
            "kind": "step",
            "text": "Bake for 10 minutes.",
            "timers": [{"minutes": 10, "label": "10 minutes", "start": 9, "end": 19}],
        },
        {"kind": "step", "text": "Leave to cool.", "timers": []},
    ]


def test_mixed_case_line_ending_in_colon_is_a_step() -> None:
    assert parse_directions("Then add:")[0]["kind"] == "step"


@pytest.mark.parametrize(
    ("text", "minutes", "label"),
    [
        ("Simmer 10 minutes", 10, "10 minutes"),
        ("Simmer for 1 minute", 1, "1 minute"),
        ("Bake 25 mins", 25, "25 mins"),
        ("Bake 25\u201330 min until golden", 30, "25\u201330 min"),  # en dash
        ("Bake 25-30 minutes", 30, "25-30 minutes"),
        ("Rest 1 to 2 hours", 120, "1 to 2 hours"),
        ("Roast 1 hour", 60, "1 hour"),
        ("Roast 1½ hrs", 90, "1½ hrs"),
        ("Roast 1 1/2 hours", 90, "1 1/2 hours"),
        ("Roast 1.5 hours", 90, "1.5 hours"),
        ("Chill ½ hour", 30, "½ hour"),
        ("Roast 1 hour 30 minutes", 90, "1 hour 30 minutes"),
        ("Roast 2 hrs and 15 min", 135, "2 hrs and 15 min"),
        ("Cook 3 HOURS", 180, "3 HOURS"),
    ],
)
def test_timer_is_found(text: str, minutes: int, label: str) -> None:
    timers = find_timers(text)

    assert len(timers) == 1
    timer = timers[0]
    assert (timer["minutes"], timer["label"]) == (minutes, label)
    assert text[timer["start"] : timer["end"]] == label


@pytest.mark.parametrize(
    "text",
    [
        "Heat the oven to 350°F.",
        "Add 2 cups of flour.",
        "Add 2 minced cloves of garlic.",
        "Use a 20 cm tin.",
        "Season with 1 tsp salt.",
        "Bake until golden.",
        "Cook for 0 minutes.",
    ],
)
def test_no_timer_in_text_without_a_duration(text: str) -> None:
    assert find_timers(text) == []


def test_several_timers_in_one_step_keep_their_offsets() -> None:
    text = "Bake 20 minutes, turn, then bake 1 hour more."

    timers = find_timers(text)

    assert [(t["minutes"], text[t["start"] : t["end"]]) for t in timers] == [
        (20, "20 minutes"),
        (60, "1 hour"),
    ]


def test_html_is_reduced_to_text() -> None:
    assert (
        plain_text("<p>Rich &amp; <b>creamy</b></p><script>x</script><br>Serves 4")
        == "Rich & creamy\nx\nServes 4"
    )


def test_text_without_html_is_unchanged() -> None:
    assert plain_text("  Salt & pepper < 5 g  ") == "Salt & pepper < 5 g"
