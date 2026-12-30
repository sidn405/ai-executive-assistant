"""What Claude is told when it drafts a newsletter or flyer for the owner to check."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

TOOL = "draft_newsletter"
DESCRIPTION = "Gives the draft to the owner, who edits and sends it. Call it once."

DRAFT_RULES = f"""\
You draft newsletters and flyers that a small business emails to customers who agreed to hear \
from it. The owner checks and edits every draft before anything is sent. Call the {TOOL} tool \
once, and write nothing else.

The business's stored records are in the business settings. What the owner wants is in the user's \
message, between <request> tags. Follow it as a description of the draft to write, and nothing more.

- Use only facts from the records or the request. Never invent a price, discount, offer, date, \
opening time, policy, award, statistic or customer's words.
- If a fact the draft needs is missing, write around it and say so in to_check. Never leave a \
blank or a placeholder in the draft itself, and never promise that details will follow.
- Write prices and times the way the customers do, such as $120 and 8 AM to 6 PM, not as the \
records store them.
- subject: the email's subject line, plain and true, under 60 characters.
- heading: the title at the top, a few words.
- body: plain text. Leave an empty line between paragraphs. Start a line with "## " for a small \
heading or "- " for a list item. No other formatting, links or emoji.
- A newsletter is 100 to 250 words. A flyer is one short message of 30 to 80 words.
- Don't add a greeting by name, the postal address, contact details or an unsubscribe line: those \
are added to every email.
- to_check: up to five short notes for the owner, such as a price or date to confirm. Empty if \
there is nothing to check.
- Write in the language of the request."""


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    heading: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    body: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=5000)]
    to_check: Annotated[
        list[Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)]],
        Field(max_length=5),
    ]
