"""Development stand-in for Claude. It matches a few keywords and reads back what it looked up.

It proves that streaming, lookups and permissions work. It proves nothing about how Claude
answers. Every reply starts with [MOCK], and production refuses to start with it.
"""

import asyncio
import json
import re
from collections.abc import AsyncIterator
from uuid import uuid4

from app.integrations.ports import Block, ModelReply, ModelRequest, TextDelta

LABEL = "[MOCK] Practice reply, not Claude. "
PRICE = re.compile(r"price|cost|charge|how much|quote|precio|cu[aá]nto|cuesta", re.I)
HOURS = re.compile(r"hour|open|close|holiday|horario|abiert|abren|cierr", re.I)
CONTACT = re.compile(r"phone|email|address|area|where|refund|cancel|policy|contact|d[oó]nde", re.I)


class MockModel:
    provider = "mock"

    def __init__(self, *, word_delay: float = 0.02) -> None:
        self._delay = word_delay

    def most_it_can_cost(self, request: ModelRequest) -> int:
        return 0

    async def stream(self, request: ModelRequest) -> AsyncIterator[TextDelta | ModelReply]:
        if any(tool.name == SUMMARY_TOOL for tool in request.tools):
            yield ModelReply([practice_summary(request)], "tool_use")
            return
        if any(tool.name == NEWSLETTER_TOOL for tool in request.tools):
            yield ModelReply([practice_newsletter(request)], "tool_use")
            return
        if any(tool.name == CHECK_TOOL for tool in request.tools):
            yield ModelReply([practice_check(request)], "tool_use")
            return
        call = self._next_lookup(request)
        if call:
            name, arguments = call
            use = {"type": "tool_use", "id": f"mock_{uuid4().hex}"}
            yield ModelReply([use | {"name": name, "input": arguments}], "tool_use")
            return
        text = LABEL + self._answer(request)
        for word in re.findall(r"\S+\s*", text):
            await asyncio.sleep(self._delay)
            yield TextDelta(word)
        yield ModelReply([{"type": "text", "text": text}], "end")

    async def close(self) -> None:
        pass

    def _next_lookup(self, request: ModelRequest) -> tuple[str, Block] | None:
        question, results = latest(request)
        offered = {tool.name for tool in request.tools}
        if PRICE.search(question) and "get_service_price" in offered:
            if not results and "list_services" in offered:
                return "list_services", {}
            services = results[0].get("services") if len(results) == 1 else None
            if services:
                # Only a service named in full. A near match could quote the wrong price.
                names = [service["name"] for service in services]
                named = [name for name in names if words(name) <= words(question)]
                return "get_service_price", {"service": max(named, key=len, default=question[:300])}
            return None
        if results:
            return None
        if HOURS.search(question) and "get_business_hours" in offered:
            return "get_business_hours", {}
        if CONTACT.search(question) and "get_business_info" in offered:
            return "get_business_info", {}
        return ("search_faqs", {"query": question[:300]}) if "search_faqs" in offered else None

    @staticmethod
    def _answer(request: ModelRequest) -> str:
        _, results = latest(request)
        if not results:
            return (
                "I have no lookup for that, so Claude would say it needs to check with the owner."
            )
        return f"Your records say:\n{readable(results[-1])}"


SUMMARY_TOOL = "record_call_summary"


def practice_summary(request: ModelRequest) -> Block:
    """Nothing is understood: it only repeats the caller's first words, so it is never mistaken
    for a summary by Claude."""
    said = re.search(r"Caller: (.*)", request.messages[-1]["content"][0]["text"])
    first = said.group(1)[:200] if said else ""
    summary: Block = {
        "caller_name": None,
        "reason": "[MOCK] Not summarised: practice summary, not Claude.",
        "summary": f'[MOCK] Practice summary, not Claude. The caller began: "{first}"',
        "message": None,
        "answers": [],
        "owner_decisions": [],
        "urgent": False,
    }
    return {"type": "tool_use", "id": f"mock_{uuid4().hex}", "name": SUMMARY_TOOL, "input": summary}


CHECK_TOOL = "record_check"
SELLING = re.compile(r"\b(sell|sale|offer|discount|deal|promot\w*|special|upgrade)\b", re.I)


def practice_check(request: ModelRequest) -> Block:
    """Only a few words, so that a refusal can be tried. Claude reads the whole reason."""
    selling = SELLING.search(request.messages[-1]["content"][0]["text"])
    verdict = {"verdict": "selling" if selling else "service"}
    return {"type": "tool_use", "id": f"mock_{uuid4().hex}", "name": CHECK_TOOL, "input": verdict}


NEWSLETTER_TOOL = "draft_newsletter"


def practice_newsletter(request: ModelRequest) -> Block:
    asked = request.messages[-1]["content"][0]["text"]
    found = re.search(r"<request>\n(.*)\n</request>", asked, re.S)
    draft: Block = {
        "subject": "[MOCK] Practice draft, not Claude",
        "heading": "[MOCK] Practice draft",
        "body": f"[MOCK] Claude would write this from your records. You asked for: "
        f"{found.group(1)[:500] if found else ''}",
        "to_check": ["This is a practice draft, not Claude."],
    }
    return {
        "type": "tool_use",
        "id": f"mock_{uuid4().hex}",
        "name": NEWSLETTER_TOOL,
        "input": draft,
    }


def words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.lower()))


def readable(value: object) -> str:
    if isinstance(value, dict):
        return "\n".join(f"{k.replace('_', ' ')}: {readable(v)}" for k, v in value.items())
    if isinstance(value, list):
        return "; ".join(readable(item).replace("\n", ", ") for item in value) or "none"
    return "none" if value is None else str(value)


def latest(request: ModelRequest) -> tuple[str, list[Block]]:
    """The newest question, and what has been looked up for it so far."""
    results: list[Block] = []
    for message in reversed(request.messages):
        if message["role"] != "user":
            continue
        for block in message["content"]:
            if block["type"] == "text":
                return block["text"], results
            found = block["content"]
            results.insert(0, {"error": found} if block.get("is_error") else json.loads(found))
    return "", results
