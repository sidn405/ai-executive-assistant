"""Input types shared by the API. Messages are shown to people, so they say what to enter."""

import re
from datetime import datetime, time
from typing import Annotated, Any, ClassVar, Self
from urllib.parse import urlsplit
from zoneinfo import available_timezones

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    StringConstraints,
    model_validator,
)

CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _printable(value: str) -> str:
    if CONTROL.search(value):  # PostgreSQL cannot store a null character
        raise ValueError("contains characters that can't be used")
    return value


def _one_line(value: str) -> str:
    if re.search(r"[\r\n\t]", value):
        raise ValueError("must be a single line")
    return value


def _blank_is_none(value: Any) -> Any:
    return None if isinstance(value, str) and not value.strip() else value


def phone(value: str) -> str:
    digits = re.sub(r"[\s().-]", "", value)
    if re.fullmatch(r"[2-9]\d{9}", digits):
        digits = f"+1{digits}"
    elif re.fullmatch(r"1[2-9]\d{9}", digits):
        digits = f"+{digits}"
    if not re.fullmatch(r"\+[1-9]\d{7,14}", digits):
        raise ValueError("enter a full number, with + and the country code outside the US")
    return digits


def _website(value: str) -> str:
    url = value if re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*://", value) else f"https://{value}"
    try:
        parts = urlsplit(url)
        valid = parts.scheme.lower() in ("http", "https") and "." in (parts.hostname or "")
        valid = valid and parts.username is None and not re.search(r"\s", url)
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("enter a web address such as example.com")
    return url


def _timezone(value: str) -> str:
    if value not in available_timezones():
        raise ValueError("choose a time zone from the list")
    return value


def _clock_time(value: time) -> time:
    if value.tzinfo or value.second or value.microsecond:
        raise ValueError("enter hours and minutes only")
    return value


_LINE = (AfterValidator(_printable), AfterValidator(_one_line))
_TEXT = AfterValidator(_printable)

Email = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        to_lower=True,
        max_length=254,
        pattern=r'^[^@\s<>(),;:\\"\[\]]+@[^@\s<>(),;:\\"\[\]]+\.[^@\s<>(),;:\\"\[\].]+$',
    ),
    _TEXT,
]
Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200), *_LINE
]
Question = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300), *_LINE
]
LongText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000), _TEXT]
EmailBody = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=10000), _TEXT
]
TimeZone = Annotated[str, AfterValidator(_timezone)]
ClockTime = Annotated[time, AfterValidator(_clock_time)]

# A cleared form field arrives as "" and is stored as null.
OptionalName = Annotated[Name | None, BeforeValidator(_blank_is_none)]
OptionalText = Annotated[LongText | None, BeforeValidator(_blank_is_none)]
OptionalEmail = Annotated[Email | None, BeforeValidator(_blank_is_none)]
OptionalPhone = Annotated[
    Annotated[str, AfterValidator(phone)] | None, BeforeValidator(_blank_is_none)
]
OptionalWebsite = Annotated[
    Annotated[
        str,
        StringConstraints(strip_whitespace=True, max_length=500),
        _TEXT,
        AfterValidator(_website),
    ]
    | None,
    BeforeValidator(_blank_is_none),
]


class Input(BaseModel):
    """A request body. An unknown field is an error, so a misspelt one is never ignored."""

    model_config = ConfigDict(extra="forbid")


class Changes(Input):
    """A partial update: only the fields that were sent change."""

    not_null: ClassVar[frozenset[str]] = frozenset()

    @model_validator(mode="after")
    def _required_fields_keep_a_value(self) -> Self:
        for name in sorted(self.model_fields_set & self.not_null):
            if getattr(self, name) is None:
                raise ValueError(f"{name.replace('_', ' ')} can't be empty")
        return self

    def sent(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in self.model_fields_set}


def _with_zone(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("include the time zone, as in 2027-01-08T09:00:00-06:00")
    return value


Moment = Annotated[datetime, AfterValidator(_with_zone)]
