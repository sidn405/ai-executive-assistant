"""Background jobs in a process of their own, as deployed. Started by the load test."""

import asyncio

from app.workers.__main__ import main
from tests.load.settings import load_settings, pretend

if __name__ == "__main__":
    pretend()
    asyncio.run(main(load_settings()))
