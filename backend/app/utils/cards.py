"""Removing card numbers from what people say or type, before it is stored or sent anywhere.

A caller's words arrive as text from speech, so a number may come as "four two four two", and the
expiry date often follows it at once. Not caught: a number given in pieces, with the assistant
speaking in between, or read as larger numbers ("forty-two forty-two").
"""

import re

WORDS = {
    **dict.fromkeys(("zero", "oh", "o", "cero"), "0"),
    **dict.fromkeys(("one", "uno"), "1"),
    **dict.fromkeys(("two", "dos"), "2"),
    **dict.fromkeys(("three", "tres"), "3"),
    **dict.fromkeys(("four", "cuatro"), "4"),
    **dict.fromkeys(("five", "cinco"), "5"),
    **dict.fromkeys(("six", "seis"), "6"),
    **dict.fromkeys(("seven", "siete"), "7"),
    **dict.fromkeys(("eight", "ocho"), "8"),
    **dict.fromkeys(("nine", "nueve"), "9"),
}
WORD = rf"\b(?:{'|'.join(WORDS)})\b"
DIGIT = rf"(?:\d|{WORD})"
GAP = r"[ \-.,]{0,3}"
PATTERNS = [
    re.compile(pattern, re.I)
    for pattern in (
        # Written the way cards are, or a digit at a time, whatever follows: often the expiry date.
        rf"(?<!\d)(?:\d{{4}}{GAP}){{3}}\d{{4}}(?!\d)",
        rf"(?<!\d)\d{{4}}{GAP}\d{{6}}{GAP}\d{{5}}(?!\d)",
        rf"(?<!\d)(?:{DIGIT}[ \-.,]{{1,3}}){{15}}{DIGIT}(?!\d)",
        rf"(?<!\d)(?:{DIGIT}[ \-.,]{{1,3}}){{14}}{DIGIT}(?!\d)",
        # 13 to 19 digits, however they are spaced or hyphenated.
        rf"(?<!\d){DIGIT}(?:{GAP}{DIGIT}){{12,18}}(?!\d)",
    )
]
REMOVED = "[card number removed]"


def _digits(text: str) -> str:
    found = re.findall(rf"\d|{WORD}", text, re.I)
    return "".join(WORDS.get(part.lower(), part) for part in found)


def _is_card(digits: str) -> bool:
    """The check every card number passes and nine in ten other numbers don't."""
    total = 0
    for place, digit in enumerate(reversed(digits)):
        value = int(digit) * (2 if place % 2 else 1)
        total += value - 9 if value > 9 else value
    return total % 10 == 0


def _hide(found: re.Match[str]) -> str:
    return REMOVED if _is_card(_digits(found[0])) else found[0]


def hide_card_numbers(text: str) -> str:
    for pattern in PATTERNS:
        text = pattern.sub(_hide, text)
    return text
