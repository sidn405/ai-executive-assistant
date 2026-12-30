"""The labelled practice model at a speed like Claude's, so that a call holds what it would hold.

How long Claude takes is an assumption, not a measurement. Each reply says how long it pretended to
think, so the test can subtract that and report the time this site adds, which is the real result.
"""

import asyncio
import random
from collections.abc import AsyncIterator
from contextvars import ContextVar
from decimal import Decimal

from app.integrations.mock.model import SUMMARY_TOOL, MockModel
from app.integrations.ports import Charge, ModelReply, ModelRequest, TextDelta

SPREAD = 0.3  # of a log-normal: 95% of replies take less than 1.6 times the usual
SUMMARY_SECONDS = 6.0
MOST_MICROS = 20_000
_waited: ContextVar[int] = ContextVar("waited", default=0)  # each turn runs in a task of its own


class PacedModel(MockModel):
    def __init__(self, seconds: float) -> None:
        super().__init__(word_delay=0)
        self._seconds = seconds

    def most_it_can_cost(self, request: ModelRequest) -> int:
        return MOST_MICROS  # not nothing, so that spending is held and settled as for Claude

    async def stream(self, request: ModelRequest) -> AsyncIterator[TextDelta | ModelReply]:
        summary = any(tool.name == SUMMARY_TOOL for tool in request.tools)
        usual = SUMMARY_SECONDS if summary else self._seconds
        wait = usual * random.lognormvariate(0, SPREAD)
        _waited.set(_waited.get() + round(wait * 1000))
        await asyncio.sleep(wait)
        charge = Charge("practice", "output_tokens", 100, Decimal(20))
        async for event in super().stream(request):
            if isinstance(event, TextDelta):
                yield event
                continue
            if event.stop != "tool_use":
                yield TextDelta(f"\nwaited={_waited.get()}")
            yield ModelReply(event.content, event.stop, [charge])
