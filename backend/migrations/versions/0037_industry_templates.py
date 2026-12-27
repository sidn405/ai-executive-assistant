"""The other 15 industry templates, and more for each to suggest

Revision ID: 0037
Revises: 0036
"""

from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None

Content = dict[str, Any]


def task(
    name: str, trigger: str, title: str, notes: str, *, wait: int = 0, due: int = 0
) -> Content:
    work = {"action": "add_task", "title": title, "notes": notes, "due_in_days": due}
    return {"name": name, "trigger": trigger, "wait_hours": wait, "do": work}


def email(name: str, trigger: str, subject: str, body: str, *, wait: int = 0) -> Content:
    """Always a draft. The owner reads it before it goes."""
    text = f"Hello {{customer_name}},\n\n{body}\n\n{{business_name}}"
    work = {"action": "email_customer", "subject": subject, "body": text, "mode": "draft"}
    return {"name": name, "trigger": trigger, "wait_hours": wait, "do": work}


def weekly(name: str, title: str, notes: str) -> Content:
    schedule = {"every": "week", "at": "09:00", "weekday": 0}
    return task(name, "schedule", title, notes) | {"schedule": schedule}


# Like the first two, these hold no prices and no answers: those are facts about one business, and
# only its owner can supply them. Services and common questions start switched off. The questions
# to ask callers, the appointment settings and what counts as an emergency are in use at once, and
# the owner can change them. Automations are only suggested: none runs until the owner adds it.
#
# key: name, summary, how the greeting ends, services, common questions, questions for callers,
# minutes free after an appointment, days ahead that can be booked, an emergency, automations.
NEW: dict[str, tuple[Any, ...]] = {
    "auto_repair": (
        "Automotive repair",
        "Repairs, diagnostics and routine maintenance, with questions car owners ask.",
        "What is going on with your vehicle?",
        {
            "Oil change": "New oil and filter.",
            "Diagnostic check": "Finding the cause of a fault or warning light.",
            "Brake service": "Inspection and replacement of worn brake parts.",
            "Tire service": "Rotation, repair and replacement of tires.",
            "Battery replacement": "Testing the battery and fitting a new one.",
        },
        [
            "Which makes and models do you work on?",
            "Do I need an appointment?",
            "How long will my car be in the shop?",
            "Do you offer a loaner car or a ride?",
            "Do you guarantee your repairs?",
            "Will you call me before doing extra work?",
        ],
        [
            "What are the year, make and model?",
            "What is the vehicle doing, and when did it start?",
            "Can it be driven safely, or does it need a tow?",
            "Is a warning light on?",
        ],
        0,
        30,
        None,
        [
            task(
                "Call about a finished repair",
                "appointment_finished",
                "Check in with {customer_name} about the vehicle",
                "Ask whether everything has been working since the visit.",
                wait=72,
            ),
            task(
                "Order parts for an accepted quote",
                "quote_accepted",
                "Order parts for quote {number}",
                "Then agree a day with {customer_name}.",
            ),
        ],
    ),
    "beauty": (
        "Beauty professional",
        "Hair, nails, skin and makeup services, with questions clients ask.",
        "Which service would you like?",
        {
            "Haircut and style": "A cut with a finish.",
            "Hair color": "Color or highlights.",
            "Manicure": "Nail care and polish for hands.",
            "Pedicure": "Nail care and polish for feet.",
            "Facial": "A skin care treatment for the face.",
            "Makeup application": "Makeup for an event or occasion.",
        },
        [
            "What is your cancellation and no-show policy?",
            "What happens if I am running late?",
            "Do you take walk-ins?",
            "Do you need a patch test before a treatment?",
            "Which products do you use?",
            "Do you do group or bridal bookings?",
        ],
        [
            "Have you been to us before?",
            "Is there someone you would like to see?",
            "Is it for a special date?",
            "Is there anything you would like us to know before your visit?",
        ],
        15,
        60,
        None,
        [
            email(
                "Thank a client after a visit",
                "appointment_finished",
                "Thank you from {business_name}",
                "Thank you for coming in on {appointment_date}. If anything isn't right, reply to "
                "this email and we'll look into it.",
                wait=24,
            ),
            weekly(
                "Check stock every week",
                "Check products and supplies",
                "Look at what is running low before the week starts.",
            ),
        ],
    ),
    "consulting": (
        "Consultant",
        "Consultations, projects and ongoing work, with questions new clients ask.",
        "What would you like help with?",
        {
            "Introductory call": "A first conversation about what you need.",
            "Consultation": "A working session on one topic.",
            "Project work": "A defined piece of work with an agreed outcome.",
            "Ongoing support": "Regular help from month to month.",
            "Workshop or training": "A session for a team.",
        },
        [
            "What kinds of clients do you work with?",
            "How does a first conversation work?",
            "Do you work remotely or on site?",
            "How do you charge for your work?",
            "How soon can you start?",
            "Will you sign a confidentiality agreement?",
        ],
        [
            "Which company or organization are you with?",
            "What are you hoping to achieve?",
            "When would you like to start?",
            "How did you hear about us?",
        ],
        15,
        60,
        None,
        [
            task(
                "Prepare for a new lead",
                "lead_added",
                "Follow up with {customer_name}",
                "Read what they asked for and suggest a time to talk.",
                due=1,
            ),
            email(
                "Follow up a consultation",
                "appointment_finished",
                "Following up on our conversation",
                "Thank you for your time on {appointment_date}. Reply to this email with any "
                "questions that have come up since.",
                wait=24,
            ),
        ],
    ),
    "courier": (
        "Courier and delivery",
        "Same-day, scheduled and business deliveries, with questions senders ask.",
        "Do you need a pickup, or are you calling about a delivery?",
        {
            "Same-day delivery": "Picked up and delivered on one day.",
            "Rush delivery": "A direct trip, as soon as a driver is available.",
            "Scheduled delivery": "Picked up at an agreed time.",
            "Recurring route": "Regular pickups and deliveries for a business.",
            "Document delivery": "Letters and paperwork, delivered by hand.",
        },
        [
            "Which areas do you deliver to?",
            "What is the latest time for a same-day delivery?",
            "What sizes and weights can you carry?",
            "Is there anything you can't carry?",
            "Do I get proof of delivery?",
            "Are my items insured on the way?",
        ],
        [
            "Where is the pickup, and where is it going?",
            "What are you sending, and about how big and heavy is it?",
            "When does it need to arrive?",
            "Who should we ask for at each address?",
        ],
        15,
        14,
        None,
        [
            task(
                "Assign an accepted job",
                "quote_accepted",
                "Assign a driver for quote {number}",
                "Confirm the pickup time with {customer_name}.",
            ),
            weekly(
                "Check vehicles every week",
                "Check the delivery vehicles",
                "Fuel, tires and anything due for service.",
            ),
        ],
    ),
    "electrical": (
        "Electrician",
        "Repairs, installations and inspections, with questions customers ask.",
        "What electrical work do you need?",
        {
            "Electrical repair": "Finding and fixing a fault.",
            "Outlet or switch installation": "Adding or replacing outlets and switches.",
            "Lighting installation": "Fitting indoor or outdoor lights.",
            "Panel upgrade": "Replacing or upgrading an electrical panel.",
            "EV charger installation": "A charging point for an electric vehicle.",
            "Safety inspection": "A check of a property's wiring.",
        },
        [
            "Are you licensed and insured?",
            "Do you handle emergencies outside normal hours?",
            "Do you charge for a visit or an estimate?",
            "Do you take care of permits?",
            "Do you guarantee your work?",
            "What areas do you serve?",
        ],
        [
            "What is happening, and when did it start?",
            "Is it a home or a business, and what is the address?",
            "Is power out in all of the property or only part of it?",
            "Do you own the property or rent it?",
        ],
        30,
        30,
        "An emergency is: sparks, smoke or a burning smell from wiring, an outlet or a panel; "
        "someone who has had an electric shock; a fallen or exposed live wire; or water reaching "
        "electrical equipment.",
        [
            task(
                "Check a permit for an accepted quote",
                "quote_accepted",
                "Check whether quote {number} needs a permit",
                "Do this before setting a day with {customer_name}.",
            ),
            email(
                "Check on finished work",
                "appointment_finished",
                "Your visit on {appointment_date}",
                "Thank you for choosing us. If anything isn't working as it should, reply to this "
                "email or call {business_phone}.",
                wait=48,
            ),
        ],
    ),
    "freelance": (
        "Freelancer",
        "Projects, revisions and ongoing work, with questions clients ask.",
        "What project can we help you with?",
        {
            "Project": "One piece of work, from brief to delivery.",
            "Hourly work": "Help charged by the hour.",
            "Monthly retainer": "An agreed amount of work each month.",
            "Revision or update": "Changes to earlier work.",
        },
        [
            "What kind of work do you do?",
            "Can I see examples of your work?",
            "How many rounds of changes are included?",
            "Do you ask for a deposit?",
            "How long does a project usually take?",
            "Who owns the finished work?",
        ],
        [
            "What do you need made or done?",
            "When do you need it by?",
            "Do you have a brief or an example you can send?",
            "Do you have a budget in mind?",
        ],
        0,
        60,
        None,
        [
            task(
                "Start an accepted project",
                "quote_accepted",
                "Start the project for {customer_name}",
                "Ask for the brief and any files, and agree the dates.",
            ),
            task(
                "Plan work for a new lead",
                "lead_added",
                "Reply to {customer_name}",
                "Read what they need and decide whether to quote.",
                due=1,
            ),
        ],
    ),
    "hvac": (
        "HVAC technician",
        "Heating and cooling repairs, installation and upkeep, with questions customers ask.",
        "Are you calling about heating, cooling, or something else?",
        {
            "Air conditioning repair": "Finding and fixing a cooling problem.",
            "Heating repair": "Finding and fixing a furnace or heat pump problem.",
            "Seasonal tune-up": "A check and clean before summer or winter.",
            "System installation": "A new or replacement heating or cooling system.",
            "Duct cleaning": "Cleaning the ducts that carry air.",
            "Thermostat installation": "Fitting and setting up a thermostat.",
        },
        [
            "Are you licensed and insured?",
            "Do you handle emergencies outside normal hours?",
            "Which brands do you work on?",
            "Do you charge for a visit or an estimate?",
            "Do you have maintenance plans?",
            "Do you guarantee your work?",
        ],
        [
            "What is the system doing, or not doing?",
            "Is it a home or a business, and what is the address?",
            "About how old is the system, and what make is it?",
            "Is there anyone there who needs heating or cooling urgently?",
        ],
        30,
        30,
        "An emergency is: a smell of gas; a carbon monoxide alarm; smoke or a burning smell from "
        "the system; or no heating in freezing weather or no cooling in extreme heat where someone "
        "very young, elderly or unwell lives.",
        [
            weekly(
                "Plan tune-ups every week",
                "See which customers are due a tune-up",
                "Look through recent customers and note who asked to be reminded.",
            ),
            email(
                "Check on finished work",
                "appointment_finished",
                "Your visit on {appointment_date}",
                "Thank you for choosing us. If the system isn't running as it should, reply to "
                "this email or call {business_phone}.",
                wait=48,
            ),
        ],
    ),
    "landscaping": (
        "Landscaper",
        "Lawn care, planting and outdoor projects, with questions customers ask.",
        "What would you like done outdoors?",
        {
            "Lawn mowing": "Mowing and edging, once or on a schedule.",
            "Yard cleanup": "Clearing leaves, weeds and debris.",
            "Hedge and shrub trimming": "Shaping and cutting back.",
            "Planting and mulching": "New beds, plants and mulch.",
            "Landscape design": "A plan for a garden or yard.",
            "Irrigation service": "Installing or repairing sprinklers.",
        },
        [
            "What areas do you serve?",
            "Do I need to be home when you come?",
            "What happens if it rains?",
            "Do you take the clippings and debris away?",
            "Do you offer regular visits?",
            "Are you insured?",
        ],
        [
            "What is the address, and about how big is the yard?",
            "Is it a one-time job or regular visits?",
            "Is there a gate, a code or a pet we should know about?",
            "When would you like it done?",
        ],
        30,
        30,
        None,
        [
            weekly(
                "Look at the week ahead",
                "Check the weather for this week's jobs",
                "Tell customers early about any visit that has to move.",
            ),
            task(
                "Order for an accepted quote",
                "quote_accepted",
                "Order plants and materials for quote {number}",
                "Then agree a day with {customer_name}.",
            ),
        ],
    ),
    "notary": (
        "Notary",
        "In-office and mobile notarization, with questions signers ask. The assistant gives no "
        "legal advice and doesn't choose documents.",
        "Do you have a document to be notarized?",
        {
            "Notarization": "Notarizing a signature on a document.",
            "Mobile notary visit": "A notary comes to you.",
            "Loan signing": "Signing a set of loan documents.",
            "Remote online notarization": "Notarization by video call.",
        },
        [
            "What identification do I need to bring?",
            "Do all signers need to be present?",
            "Should I sign the document before I come?",
            "Do you provide witnesses?",
            "Do you travel to homes, hospitals or offices?",
            "Can you notarize a document in another language?",
        ],
        [
            "What kind of document is it, and how many signatures are there?",
            "How many people are signing, and do they all have a current photo ID?",
            "Do you need witnesses?",
            "Where and when would you like to sign?",
        ],
        30,
        30,
        None,
        [
            task(
                "Record a finished signing",
                "appointment_finished",
                "Complete the records for {customer_name}",
                "Finish any journal entry and paperwork for the signing.",
            ),
            task(
                "Prepare for a new request",
                "lead_added",
                "Confirm the details with {customer_name}",
                "Number of signers, identification, witnesses and place.",
            ),
        ],
    ),
    "personal_training": (
        "Personal trainer",
        "Private, group and online training, with questions clients ask. The assistant gives no "
        "medical advice.",
        "Are you looking to start training?",
        {
            "First assessment": "A first meeting about goals and experience.",
            "Personal training session": "One client with one trainer.",
            "Partner session": "Two people training together.",
            "Small group class": "Training in a small group.",
            "Online coaching": "Training plans and check-ins from a distance.",
        },
        [
            "Where do sessions take place?",
            "Do I need any experience?",
            "What should I bring?",
            "What is your cancellation policy?",
            "Do you offer packages?",
            "What qualifications do you have?",
        ],
        [
            "What would you like to achieve?",
            "Have you trained before?",
            "Which days and times suit you?",
            "Is there anything you would like the trainer to know before you start?",
        ],
        15,
        30,
        None,
        [
            task(
                "Write up a session",
                "appointment_finished",
                "Write up the session with {customer_name}",
                "Note progress and plan the next one.",
            ),
            task(
                "Welcome a new client",
                "lead_won",
                "Plan the first session for {customer_name}",
                "Agree a time, and send any forms you need signed.",
                due=1,
            ),
        ],
    ),
    "photography": (
        "Photographer",
        "Portraits, events and commercial work, with questions clients ask.",
        "What would you like photographed?",
        {
            "Portrait session": "One person or a couple.",
            "Family session": "A family or group.",
            "Wedding photography": "A wedding day.",
            "Event photography": "A party, conference or other event.",
            "Product photography": "Images of products for a business.",
        },
        [
            "How far ahead should I book?",
            "Do you ask for a deposit?",
            "How many photos will I get, and when?",
            "Can I print and share the photos?",
            "Do you travel?",
            "What happens if the weather is bad?",
        ],
        [
            "What is the occasion, and what is the date?",
            "Where will it be?",
            "About how many people will be in the photos?",
            "Is there a style or an example you like?",
        ],
        30,
        180,
        None,
        [
            task(
                "Edit after a session",
                "appointment_finished",
                "Edit the photos for {customer_name}",
                "Back up the files first.",
                due=7,
            ),
            task(
                "Reply to a new inquiry",
                "lead_added",
                "Check the date for {customer_name}",
                "Reply with whether the day is open.",
                due=1,
            ),
        ],
    ),
    "plumbing": (
        "Plumber",
        "Repairs, drains and installations, with questions customers ask.",
        "What plumbing problem can we help with?",
        {
            "Leak repair": "Finding and fixing a leak.",
            "Drain cleaning": "Clearing a slow or blocked drain.",
            "Toilet repair": "Fixing or replacing a toilet.",
            "Water heater service": "Repairing or replacing a water heater.",
            "Fixture installation": "Fitting faucets, sinks and showers.",
            "Pipe replacement": "Replacing damaged or old pipes.",
        },
        [
            "Are you licensed and insured?",
            "Do you handle emergencies outside normal hours?",
            "Do you charge for a visit or an estimate?",
            "How soon can someone come out?",
            "Do you guarantee your work?",
            "What areas do you serve?",
        ],
        [
            "What is happening, and when did it start?",
            "Is water still running or leaking now, and have you been able to shut it off?",
            "Is it a home or a business, and what is the address?",
            "Do you own the property or rent it?",
        ],
        30,
        30,
        "An emergency is: a burst pipe or a leak that can't be shut off; sewage coming back up; no "
        "water in the whole property; water near electrical equipment; or a smell of gas.",
        [
            email(
                "Check on finished work",
                "appointment_finished",
                "Your visit on {appointment_date}",
                "Thank you for choosing us. If anything is still leaking or draining slowly, reply "
                "to this email or call {business_phone}.",
                wait=48,
            ),
            task(
                "Order parts for an accepted quote",
                "quote_accepted",
                "Order parts for quote {number}",
                "Then agree a day with {customer_name}.",
            ),
        ],
    ),
    "process_serving": (
        "Process server",
        "Serving and filing legal papers, with questions law firms and individuals ask. The "
        "assistant gives no legal advice.",
        "Do you have papers to be served, or are you calling about an existing job?",
        {
            "Standard service of process": "Delivering legal papers in the usual time.",
            "Rush service": "A first attempt sooner than usual.",
            "Same-day service": "A first attempt on the day the papers arrive.",
            "Skip tracing": "Looking for a current address.",
            "Court filing": "Filing papers with a court.",
            "Document retrieval": "Collecting copies of records from a court.",
        },
        [
            "What areas do you serve?",
            "How do I send you the papers?",
            "How many attempts are included?",
            "What proof of service will I get?",
            "What happens if the person can't be found?",
            "How soon is the first attempt made?",
        ],
        [
            "Are you calling from a law firm, or for yourself?",
            "What kind of papers are they, and which county is the case in?",
            "In which city should they be served?",
            "Is there a hearing date or a deadline?",
        ],
        0,
        14,
        None,
        [
            task(
                "Start an accepted job",
                "quote_accepted",
                "Check the papers for quote {number}",
                "Confirm the address, the deadline and that every page has arrived.",
            ),
            weekly(
                "Review open jobs every week",
                "Review jobs still open",
                "Look at deadlines, attempts made and clients who need an update.",
            ),
        ],
    ),
    "professional_services": (
        "Professional services",
        "For offices such as accounting, bookkeeping, legal or insurance. The assistant takes "
        "details and books time, and gives no legal, tax or financial advice.",
        "Are you a client already, or is this your first time calling?",
        {
            "First consultation": "A first meeting about what you need.",
            "Follow-up meeting": "A meeting for an existing client.",
            "Document preparation": "Preparing papers for a client.",
            "Document review": "Reading papers a client provides.",
            "Ongoing service": "Regular work for a client.",
        },
        [
            "Are you taking new clients?",
            "What should I bring to a first meeting?",
            "Do you charge for a first consultation?",
            "How do I send you documents safely?",
            "Do you meet in person, by phone or by video?",
            "How quickly do you reply to clients?",
        ],
        [
            "What do you need help with, in a sentence or two?",
            "Is there a deadline we should know about?",
            "Would you like to meet in person, by phone or by video?",
            "How did you hear about us?",
        ],
        15,
        60,
        None,
        [
            task(
                "Follow up a meeting",
                "appointment_finished",
                "Send the next steps to {customer_name}",
                "Include any documents still needed.",
                due=1,
            ),
            task(
                "Check a new inquiry",
                "lead_added",
                "Check for conflicts before replying to {customer_name}",
                "Then offer a time for a first meeting.",
                due=1,
            ),
        ],
    ),
    "real_estate": (
        "Real estate professional",
        "Buying, selling and renting, with questions clients ask. The assistant gives no "
        "legal or financial advice.",
        "Are you looking to buy, sell or rent?",
        {
            "Buyer consultation": "A first meeting about finding a home.",
            "Seller consultation": "A first meeting about selling a home.",
            "Property showing": "A visit to a property.",
            "Rental search": "Help with finding a rental.",
            "Property management": "Looking after a rental for its owner.",
        },
        [
            "Which areas do you cover?",
            "How do I arrange a showing?",
            "Do I need to be pre-approved before looking?",
            "How are you paid?",
            "What happens at a first meeting?",
            "Do you help with rentals?",
        ],
        [
            "Are you buying, selling or renting?",
            "Which property or area are you interested in?",
            "When are you hoping to move?",
            "Are you already working with an agent?",
        ],
        30,
        30,
        None,
        [
            task(
                "Reply to a new lead",
                "lead_added",
                "Call {customer_name}",
                "Ask what they are looking for and when they hope to move.",
            ),
            task(
                "Follow up a showing or meeting",
                "appointment_finished",
                "Ask {customer_name} what they thought",
                "Note what they liked and what to look for next.",
                wait=24,
            ),
        ],
    ),
}

# How the assistant speaks for trades where a careless answer could be taken as advice. The platform's
# own rules already forbid legal, medical and financial advice; the owner can't switch those off.
STYLE = {
    "notary": "Don't say which document someone needs, which kind of notarization to choose, or "
    "whether a document is valid. Suggest asking a lawyer or whoever is to receive it.",
    "personal_training": "Don't suggest exercises, diets or supplements, or say whether training "
    "is safe with an injury or a condition. Suggest asking a doctor, and pass it to the trainer.",
    "process_serving": "Don't explain court papers, deadlines or anyone's rights. Don't confirm to "
    "a caller whether there are papers for anyone, or discuss a job. Take a message instead.",
    "professional_services": "Don't comment on someone's case, taxes, claim or money, or say what "
    "they should do. Take the details and pass them on.",
    "real_estate": "Don't estimate what a property is worth, or describe the kind of people who "
    "live in an area or whom it would suit. Don't comment on contracts or loans.",
}

# What the first two gain. What they had stays as it was, and so do their appointment settings.
MORE: dict[str, Content] = {
    "general": {
        "intake": [
            "What do you need help with?",
            "When would you like it done?",
            "Where is the work, if we come to you?",
        ],
        "automations": [
            task(
                "Follow up a new lead",
                "lead_added",
                "Follow up with {customer_name}",
                "Read what they asked for and reply.",
                due=1,
            ),
        ],
    },
    "cleaning": {
        "intake": [
            "Is it a home or an office, and about how big is it?",
            "Is it a one-time clean or regular visits?",
            "When would you like it done?",
            "Are there any pets, or is there anything we should know about getting in?",
        ],
        "automations": [
            weekly(
                "Check supplies every week",
                "Check cleaning supplies",
                "Look at what is running low before the week starts.",
            ),
        ],
    },
}


def content(key: str, template: tuple[Any, ...]) -> Content:
    _, summary, asks, services, faqs, intake, buffer, ahead, emergency, automations = template
    return {
        "summary": summary,
        "greeting": f"Thank you for calling {{business}}. This is {{assistant}}. {asks}",
        "services": [{"name": n, "description": d} for n, d in services.items()],
        "faqs": faqs,
        "intake": intake,
        "style": STYLE.get(key),
        "buffer_minutes": buffer,
        "booking_days_ahead": ahead,
        "emergency": emergency,
        "automations": automations,
    }


templates = sa.table(
    "industry_templates",
    sa.column("key", sa.Text()),
    sa.column("name", sa.Text()),
    sa.column("content", postgresql.JSONB(astext_type=sa.Text())),
    sa.column("version", sa.Integer()),
    sa.column("updated_at", sa.DateTime(timezone=True)),
)


def upgrade() -> None:
    op.bulk_insert(
        templates,
        [{"key": key, "name": t[0], "content": content(key, t)} for key, t in NEW.items()],
    )
    for key, more in MORE.items():
        op.execute(
            sa.update(templates)
            .where(templates.c.key == key)
            .values(
                content=templates.c.content.op("||")(sa.cast(more, postgresql.JSONB())),
                version=templates.c.version + 1,
                updated_at=sa.func.now(),
            )
        )


def downgrade() -> None:
    # A business keeps what its template gave it, and starts from the general one in name only.
    op.execute("ALTER TABLE business_profiles NO FORCE ROW LEVEL SECURITY")
    profiles = sa.table("business_profiles", sa.column("industry_key", sa.Text()))
    op.execute(
        sa.update(profiles).where(profiles.c.industry_key.in_(NEW)).values(industry_key="general")
    )
    op.execute("ALTER TABLE business_profiles FORCE ROW LEVEL SECURITY")
    names = ("intake", "buffer_minutes", "booking_days_ahead", "emergency", "automations")
    for key in MORE:
        kept: Any = templates.c.content
        for name in names:
            kept = kept.op("-")(sa.cast(name, sa.Text()))
        op.execute(
            sa.update(templates)
            .where(templates.c.key == key)
            .values(content=kept, version=templates.c.version - 1)
        )
    op.execute(sa.delete(templates).where(templates.c.key.in_(NEW)))
