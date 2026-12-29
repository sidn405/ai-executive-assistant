"""The site's terms, privacy policy and refund rules.

The text is in the files beside this one. Who runs the site is a setting, and numbers the app
already has come from the code, so the pages can't say something else.
"""

from dataclasses import dataclass
from functools import cache
from hashlib import sha256
from pathlib import Path
from typing import Literal, get_args

from app.config import Settings
from app.models import BusinessProfile
from app.services import card_payments, leaving, plans

Page = Literal["terms", "privacy", "refunds"]
TITLES: dict[Page, str] = {
    "terms": "Terms of service",
    "privacy": "Privacy policy",
    "refunds": "Refunds and cancelling",
}
# `app.config.TERMS_VERSION` is the version people agree to. This stands for the
# text that goes with it. A test compares them, so the text can't change while the date stays.
DIGEST = "db529dc13c5ed756"


@dataclass(frozen=True)
class Operator:
    """Who runs the site. As shown to anyone."""

    name: str
    address: str
    email: str


def operator(settings: Settings) -> Operator | None:
    name, address = settings.operator_name, settings.operator_address
    email = settings.contact_email
    return Operator(name, address, email) if name and address and email else None


@cache
def source(page: Page) -> str:
    return (Path(__file__).parent / f"{page}.md").read_text(encoding="utf-8")


def digest() -> str:
    return sha256("".join(source(page) for page in get_args(Page)).encode()).hexdigest()[:16]


def read(page: Page, settings: Settings) -> str:
    runs = operator(settings) or Operator("[company name]", "[postal address]", "[contact email]")
    default = BusinessProfile.__table__.c.call_transcript_days.server_default
    text = source(page)
    for name, value in {
        "product": settings.product_name,
        "company": runs.name,
        "address": runs.address,
        "email": runs.email,
        "fee": f"{card_payments.FEE_BP / 100:g}%",
        "grace": str(plans.GRACE.days),
        "kept": str(leaving.KEPT_FOR.days),
        "transcript": str(getattr(default, "arg", "")),
    }.items():
        text = text.replace(f"{{{name}}}", value)
    return text


def signature(settings: Settings) -> str:
    """At the end of the site's own emails, so that people know who wrote and can answer."""
    runs = operator(settings)
    if runs is None:
        return ""
    return (
        f"\n\n--\n{settings.product_name}, from {runs.name}\n{runs.address}\n"
        f"Questions? Write to {runs.email}"
    )
