import asyncio
from typing import Any
from uuid import uuid4

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Connection, NullPool, text
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from app.models import Base
from tests.database import TestDatabaseSettings, alembic_config


async def public_objects(connection: AsyncConnection) -> set[str]:
    rows = await connection.execute(
        text(
            "SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace "
            "AND relkind IN ('r', 'p', 'v', 'm', 'S') "
            "UNION ALL SELECT extname FROM pg_extension WHERE extname <> 'plpgsql'"
        )
    )
    return set(rows.scalars())


def test_migrations_roll_back_and_reapply(migrated: TestDatabaseSettings) -> None:
    config = alembic_config(migrated.owner_url)
    command.downgrade(config, "base")
    command.upgrade(config, "head")


async def test_schema_contains_only_expected_objects(owner: AsyncConnection) -> None:
    # btree_gist lets appointments' exclusion constraint compare tenant ids.
    expected = {*Base.metadata.tables, "alembic_version", "citext", "btree_gist"}
    assert await public_objects(owner) == expected


async def test_models_match_migrations(owner: AsyncConnection) -> None:
    def differences(connection: Connection) -> list[object]:
        return list(compare_metadata(MigrationContext.configure(connection), Base.metadata))

    assert await owner.run_sync(differences) == []


def test_businesses_from_before_step_1_5_are_given_an_assistant(
    migrated: TestDatabaseSettings,
) -> None:
    config, tenant = alembic_config(migrated.owner_url), str(uuid4())

    async def run(*statements: str) -> list[tuple[str, str]]:
        engine = create_async_engine(migrated.owner_url, poolclass=NullPool)
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    text("SELECT set_config('app.tenant_id', :id, true)"), {"id": tenant}
                )
                for statement in statements:
                    await connection.execute(text(statement), {"id": tenant})
                found = await connection.execute(text("SELECT name, greeting FROM assistants"))
                return [(name, greeting) for name, greeting in found]
        finally:
            await engine.dispose()

    command.downgrade(config, "0003")
    before = asyncio.run(
        run(
            "INSERT INTO tenants (id, name) VALUES (:id, 'Earlier')",
            "INSERT INTO business_profiles (tenant_id, display_name, industry_key, timezone) "
            "VALUES (:id, 'Earlier', 'cleaning', 'America/Chicago')",
        )
    )
    command.upgrade(config, "head")
    after = asyncio.run(run())
    assert before == []
    assert [name for name, _ in after] == ["Ava"]
    assert "a home or an office" in after[0][1]


def test_removing_the_industry_templates_keeps_the_businesses_that_used_them(
    migrated: TestDatabaseSettings,
) -> None:
    config, tenant = alembic_config(migrated.owner_url), str(uuid4())

    async def run(*statements: str) -> list[tuple[Any, ...]]:
        engine = create_async_engine(migrated.owner_url, poolclass=NullPool)
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    text("SELECT set_config('app.tenant_id', :id, true)"), {"id": tenant}
                )
                for statement in statements[:-1]:
                    await connection.execute(text(statement), {"id": tenant})
                return [tuple(r) for r in await connection.execute(text(statements[-1]))]
        finally:
            await engine.dispose()

    first_two = "SELECT key, version, content FROM industry_templates ORDER BY key"
    command.downgrade(config, "0036")
    before = asyncio.run(run(first_two))
    assert [(k, v) for k, v, _ in before] == [("cleaning", 1), ("general", 1)]
    for _, _, content in before:  # exactly what 0003 gave them
        assert content.keys() == {"summary", "greeting", "services", "faqs"}
    command.upgrade(config, "head")
    asyncio.run(
        run(
            "INSERT INTO tenants (id, name) VALUES (:id, 'Trade')",
            "INSERT INTO business_profiles (tenant_id, display_name, industry_key, timezone) "
            "VALUES (:id, 'Trade', 'plumbing', 'America/Chicago')",
            "SELECT 1",
        )
    )
    command.downgrade(config, "0036")
    assert asyncio.run(run(first_two)) == before
    kept = (
        "SELECT industry_key FROM business_profiles "
        "WHERE tenant_id = current_setting('app.tenant_id')::uuid"
    )
    assert asyncio.run(run(kept)) == [("general",)]
    forced = "SELECT relforcerowsecurity FROM pg_class WHERE relname = 'business_profiles'"
    assert asyncio.run(run(forced)) == [(True,)]
    command.upgrade(config, "head")
