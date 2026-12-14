"""A sample business to explore: an invented cleaning company.

Everything here is fictional. It is saved through the same functions as an owner's own edits, so
it obeys the same rules and behaves like any other business.
"""

from dataclasses import dataclass
from datetime import time
from typing import Any
from uuid import UUID

from app.auth.tenancy import Access
from app.database import Database
from app.services import assistant, business, catalog

NAME = "Bright Harbor Cleaning"
TEMPLATE = "cleaning"
TIMEZONE = "America/Chicago"


@dataclass(frozen=True)
class Offer:
    price_type: str
    price_minor: int | None = None
    minutes: int | None = None


DETAILS: dict[str, Any] = {
    "description": "Home and office cleaning by a small local team.",
    "phone": "+13125550142",  # 555-01xx numbers are reserved for fiction
    "email": "hello@example.com",
    "website": "https://example.com",
    "address": {"city": "Chicago", "region": "IL", "country": "US"},
    "service_areas": ["Lincoln Park", "Lakeview", "Wicker Park", "Logan Square"],
    "policies": {
        "appointments": "The owner confirms every booking.",
        "cancellation": "Please give 24 hours' notice. Later changes may carry a $40 fee.",
        "refund": "Tell us within 24 hours and we will come back to put it right.",
        "payment": "Card or bank transfer after the visit.",
    },
    "emergency_procedure": "For a gas smell, fire or injury, tell them to call 911 first.",
}
HOURS = [
    *((day, time(8), time(18)) for day in range(5)),
    (5, time(9), time(14)),
]
SERVICES = {
    "Standard home clean": Offer("fixed", 12000, 120),
    "Deep clean": Offer("fixed", 22000, 240),
    "Move-in or move-out clean": Offer("starting_at", 28000, 300),
    "Office cleaning": Offer("quote_only"),  # shows the assistant declining to guess
}
ANSWERS = {
    "Do you bring your own supplies and equipment?": (
        "Yes, we bring everything. Tell us if you would rather we used your own products."
    ),
    "Do I need to be home during the clean?": (
        "No. Many customers leave a key or a door code with us."
    ),
    "What is included in a standard clean?": (
        "Dusting, vacuuming, mopping, the kitchen and bathrooms. "
        "Inside ovens, fridges and windows are part of a deep clean."
    ),
    "Do you clean homes with pets?": (
        "Yes. Please tell us about them first, and keep nervous pets in another room."
    ),
    "What is your cancellation policy?": (
        "Please give 24 hours' notice. Later changes may carry a $40 fee."
    ),
    # "Are you insured?" is left unanswered, so the assistant has something to check on.
}
STYLE = "Keep answers to two or three short sentences."


async def create(database: Database, *, user_id: UUID, request_id: str | None) -> UUID:
    return await business.create(
        database,
        user_id=user_id,
        name=NAME,
        template_key=TEMPLATE,
        timezone=TIMEZONE,
        request_id=request_id,
        is_demo=True,
        then=_fill,
    )


async def _fill(access: Access) -> None:
    profile = await business.get_profile(access)
    await business.update_profile(
        access, version=profile.details.version, details=DETAILS, hours=HOURS, closures=None
    )
    for service in await catalog.list_services(access):
        offer = SERVICES[service.name]
        await catalog.update_service(
            access,
            service.id,
            {
                "price_type": offer.price_type,
                "price_minor": offer.price_minor,
                "duration_minutes": offer.minutes,
                "active": True,
            },
        )
    for faq in await catalog.list_faqs(access):
        if answer := ANSWERS.get(faq.question):
            await catalog.update_faq(access, faq.id, {"answer": answer, "active": True})
    settings = await assistant.get_settings(access)
    await assistant.update_settings(
        access,
        version=settings.assistant.version,
        values={"personality": "friendly", "communication_style": STYLE},
    )
