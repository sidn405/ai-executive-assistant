"""The only place that opens database sessions.

Row-level security reads `app.tenant_id` and `app.user_id`. Both are set for one transaction
only, so a pooled connection never carries one business's context into the next request.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine


class Database:
    def __init__(self, url: str, *, pool_size: int = 5, max_overflow: int = 10) -> None:
        self._engine = create_async_engine(
            url,
            pool_pre_ping=True,
            pool_size=pool_size,
            max_overflow=max_overflow,
            hide_parameters=True,  # keeps customer data out of exceptions and logs
            # Never keep a query's plan on the connection. Row-level security makes the best plan
            # depend on the business: one kept from a small business took a large one's customer
            # list from 0.02 to 2.1 seconds (docs/LOAD_TEST.md).
            connect_args={"prepared_statement_cache_size": 0},
        )
        self._sessions = async_sessionmaker(self._engine, expire_on_commit=False)

    @asynccontextmanager
    async def tenant_session(
        self, tenant_id: UUID, *, user_id: UUID | None = None
    ) -> AsyncIterator[AsyncSession]:
        """One transaction limited to one business. Commits on success, rolls back on error.

        The caller must already have established that this tenant may be used, for example
        by checking the signed-in user's membership.
        """
        async with self._session(tenant_id=tenant_id, user_id=user_id) as session:
            yield session

    @asynccontextmanager
    async def user_session(self, user_id: UUID) -> AsyncIterator[AsyncSession]:
        """One transaction for a signed-in user before a business is chosen.

        It can read that user's own memberships and businesses, and no business data.
        """
        async with self._session(tenant_id=None, user_id=user_id) as session:
            yield session

    @asynccontextmanager
    async def system_session(self) -> AsyncIterator[AsyncSession]:
        """One transaction with no business and no user: signing in and claiming background work.

        Row-level security hides all business data from it.
        """
        async with self._session(tenant_id=None, user_id=None) as session:
            yield session

    @asynccontextmanager
    async def _session(
        self, *, tenant_id: UUID | None, user_id: UUID | None
    ) -> AsyncIterator[AsyncSession]:
        # Inside `begin()` SQLAlchemy refuses further work after a manual commit, so no
        # statement can run in a second transaction that lacks the context.
        async with self._sessions() as session, session.begin():
            await session.execute(
                select(
                    func.set_config("app.tenant_id", str(tenant_id or ""), True),
                    func.set_config("app.user_id", str(user_id or ""), True),
                )
            )
            yield session

    async def ping(self) -> None:
        async with self._engine.connect() as connection:
            await connection.execute(text("SELECT 1"))

    async def close(self) -> None:
        await self._engine.dispose()
