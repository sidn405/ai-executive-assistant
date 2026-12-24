"""Removing card numbers from what people say or type, before it is stored or sent anywhere."""

import re

# 13 to 19 digits, however they are spaced or hyphenated.
CANDIDATE = re.compile(r"(?<!\d)\d(?:[ \-.,]{0,3}\d){12,18}(?!\d)")
REMOVED = "[card number removed]"


def _is_card(digits: str) -> bool:
    """The check every card number passes and nine in ten other numbers don't."""
    total = 0
    for place, digit in enumerate(reversed(digits)):
        value = int(digit) * (2 if place % 2 else 1)
        total += value - 9 if value > 9 else value
    return total % 10 == 0


def hide_card_numbers(text: str) -> str:
    return CANDIDATE.sub(
        lambda found: REMOVED if _is_card(re.sub(r"\D", "", found[0])) else found[0], text
    )
