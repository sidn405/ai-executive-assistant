"""What to tell people when a request to the model fails."""

from app.integrations.ports import Failure

FAILURES: dict[Failure, str] = {
    "timeout": "The assistant took too long to answer. Try again.",
    "busy": "The assistant is busy right now. Try again in a minute.",
    "unavailable": "The assistant couldn't finish its answer. Try again.",
    "setup": "The assistant isn't working because of a setup problem on our side.",
}
