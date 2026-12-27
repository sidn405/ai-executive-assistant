"""What the assistant may do, and how far a business can loosen or tighten that.

The assistant can only ask for a tool listed here. Each tool has a risk class, and the class
decides which settings exist for it, so no configuration can let a commitment or a payment
through without the owner.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

# call_control: what happens to the phone call itself, within the owner's answering rules.
Risk = Literal[
    "read", "call_control", "internal_write", "external_message", "commitment", "financial"
]
Mode = Literal["allow", "ask", "deny"]

# The first mode is the default.
MODES: dict[Risk, tuple[Mode, ...]] = {
    "read": ("allow", "deny"),
    "call_control": ("allow", "deny"),
    "internal_write": ("ask", "allow", "deny"),
    # What the assistant writes to someone always waits for a person to approve it.
    "external_message": ("ask", "deny"),
    "commitment": ("ask", "deny"),
    "financial": ("ask", "deny"),
}


@dataclass(frozen=True)
class Tool:
    key: str
    label: str  # shown to the owner
    risk: Risk

    @property
    def modes(self) -> tuple[Mode, ...]:
        return MODES[self.risk]

    @property
    def default(self) -> Mode:
        return self.modes[0]


def catalog(*tools: Tool) -> dict[str, Tool]:
    found = {tool.key: tool for tool in tools}
    if len(found) != len(tools):
        raise ValueError("Two tools share a key")
    return found


TOOLS = catalog(
    Tool("get_business_info", "Share contact details, areas served and policies", "read"),
    Tool("get_business_hours", "Share opening hours and closures", "read"),
    Tool("list_services", "Describe your services", "read"),
    Tool("get_service_price", "Give the prices you marked as shareable", "read"),
    Tool("search_faqs", "Use your answers to common questions", "read"),
    Tool("search_documents", "Answer from the documents you uploaded, naming the source", "read"),
    Tool(
        "find_free_times",
        "Offer free appointment times, from your hours, closures and service lengths",
        "read",
    ),
    # A commitment: under "ask" it only holds the time, and the owner approves or declines.
    Tool(
        "hold_appointment",
        "Hold a free time a caller asks for, until you approve or decline it",
        "commitment",
    ),
    # Financial: under "ask" it only drafts a quote, which the owner checks, issues and sends.
    Tool(
        "draft_quote",
        "Draft a quote from your stored prices, for you to check and send",
        "financial",
    ),
    # External message: under "ask" it only drafts the email, which the owner checks and sends.
    Tool(
        "draft_email",
        "Draft an email a caller asks for, for you to check and send",
        "external_message",
    ),
    # Financial: under "ask" it only drafts the email. The customer pays on the provider's page.
    Tool(
        "draft_payment_link",
        "Draft an email with an invoice's payment link, for you to check and send",
        "financial",
    ),
    # Phone calls only. Each also follows the answering rules.
    Tool(
        "transfer_call",
        "Put callers through to your phone, when your answering rules allow",
        "call_control",
    ),
    Tool(
        "end_call", "End a call after saying goodbye, or a robocall or sales call", "call_control"
    ),
)

# Tools that act on the live call, offered only on the phone.
CALL_CONTROLS = frozenset({"transfer_call", "end_call"})


# On the owner's own phone line only, after their PIN, and never for customers. The owner is
# the one acting, so there are no settings for these: the gate is the PIN and their role, and a
# commitment also needs their key press.
OWNER_TOOLS = catalog(
    Tool("owner_day", "Read out a day's appointments and tasks", "read"),
    Tool("owner_find_appointments", "Find upcoming appointments by name", "read"),
    Tool("owner_waiting", "Read out what is waiting for a decision", "read"),
    Tool("owner_recent_calls", "Read out recent calls and messages", "read"),
    Tool("owner_free_times", "Find free times for a service", "read"),
    Tool("owner_add_task", "Add a task", "internal_write"),
    Tool("owner_finish_task", "Mark a task as done", "internal_write"),
    Tool("owner_propose_change", "Change an appointment once a key is pressed", "commitment"),
    Tool("owner_end_call", "End the call", "call_control"),
)


# On calls with customers, and not a choice of the business's: nobody can switch off that someone
# asks for no more calls, and the assistant must know why it rang them.
CALL_TOOLS = catalog(
    Tool("stop_calls", "Take a number off your call list when they ask", "internal_write"),
    Tool("get_call_details", "Look up why it is calling", "read"),
)


def effective_mode(tool: Tool, stored: Mapping[str, str]) -> Mode:
    """The mode to apply, whatever the database holds.

    Checked again here because a stored row can outlive the rule it was saved under.
    """
    saved = stored.get(tool.key)
    if saved is None:
        return tool.default
    for mode in tool.modes:
        if mode == saved:
            return mode
    return "ask" if "ask" in tool.modes else "deny"
