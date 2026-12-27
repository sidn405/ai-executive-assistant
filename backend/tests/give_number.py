"""Gives a business of the browser tests a phone number: python -m tests.give_number <business>.

Only an operator can connect one, and no page does it. Writes to the test database only.
"""

import asyncio
import sys

from app.database import Database
from tests.database import TestDatabaseSettings, only_test_database
from tests.phone import give_number, new_number


async def main(business: str) -> None:
    database = Database(only_test_database(TestDatabaseSettings().app_url))
    await give_number(database, business, new_number())
    await database.close()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
