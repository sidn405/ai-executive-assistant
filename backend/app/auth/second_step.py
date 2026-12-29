"""The optional second step of signing in: a code from an authenticator app, or a recovery code.

Nothing here says whether an account has it on until the password was right.
"""

import re
import secrets
from uuid import UUID

import segno
import structlog
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import totp
from app.auth.passwords import verify_password
from app.auth.rate_limit import CONFIRM_PASSWORD, SECOND_STEP, SECOND_STEP_DAY, RateLimiter
from app.auth.sealed import Sealer, SealError
from app.auth.tokens import hash_token
from app.database import Database
from app.errors import AppError
from app.models import RecoveryCode, SecondStep, User, UserSession
from app.services.outbox import enqueue_account_email

log = structlog.get_logger()

RECOVERY_CODES = 10
# No 0, 1, I, L, O or U, which are easily misread. 12 characters are about 59 bits.
LETTERS = "23456789ABCDEFGHJKMNPQRSTVWXYZ"


def code_needed() -> AppError:
    return AppError(403, "code_needed", "Enter the code from your authenticator app.")


def wrong_code() -> AppError:
    return AppError(403, "wrong_code", "That code is wrong, or was already used.")


async def is_on(session: AsyncSession, user_id: UUID) -> bool:
    found = await session.scalar(
        select(SecondStep.id).where(
            SecondStep.user_id == user_id, SecondStep.confirmed_at.is_not(None)
        )
    )
    return found is not None


async def check(
    database: Database, sealer: Sealer | None, limiter: RateLimiter, user_id: UUID, code: str | None
) -> bool:
    """Whether a code was given and is right. False when the person has no second step.

    Each try is counted before it is compared, for the person and not the network, so trying from
    many places gains nothing. Resetting the password by email starts the count again.
    """
    async with database.system_session() as session:
        step = await session.scalar(
            select(SecondStep).where(
                SecondStep.user_id == user_id, SecondStep.confirmed_at.is_not(None)
            )
        )
    if step is None:
        return False
    if not code:
        raise code_needed()
    await limiter.hit(SECOND_STEP, str(user_id))
    await limiter.hit(SECOND_STEP_DAY, str(user_id))
    clean = re.sub(r"[\s-]", "", code).upper()
    if re.fullmatch(r"[0-9]{6}", clean):
        right = await _spend_code(database, sealer, step, clean)
    else:
        right = await _spend_recovery_code(database, user_id, clean)
    if not right:
        log.warning("second_step_refused", user_id=str(user_id))
        raise wrong_code()
    await forget_tries(limiter, user_id)
    return True


async def forget_tries(limiter: RateLimiter, user_id: UUID) -> None:
    await limiter.clear(SECOND_STEP, str(user_id))
    await limiter.clear(SECOND_STEP_DAY, str(user_id))


async def _spend_code(
    database: Database, sealer: Sealer | None, step: SecondStep, code: str
) -> bool:
    key = _open(sealer, step)
    matched = totp.matching_step(key, code)
    if matched is None:
        return False
    async with database.system_session() as session:
        # One statement, so the same code sent twice at once works once.
        spent = await session.scalar(
            update(SecondStep)
            .where(
                SecondStep.id == step.id,
                SecondStep.sealed_key == step.sealed_key,
                SecondStep.last_step < matched,
            )
            .values(last_step=matched)
            .returning(SecondStep.id)
        )
    return spent is not None


def _open(sealer: Sealer | None, step: SecondStep) -> bytes:
    try:
        if sealer is None:
            raise SealError
        return sealer.open_code_key(step.sealed_key, step.user_id)
    except SealError as error:
        log.error("second_step_key_unreadable", user_id=str(step.user_id))
        raise AppError(
            503,
            "codes_unavailable",
            "Codes from the app can't be checked at the moment. Use a recovery code.",
        ) from error


async def _spend_recovery_code(database: Database, user_id: UUID, code: str) -> bool:
    async with database.system_session() as session:
        spent = await session.scalar(
            update(RecoveryCode)
            .where(
                RecoveryCode.user_id == user_id,
                RecoveryCode.code_hash == hash_token(code),
                RecoveryCode.used_at.is_(None),
            )
            .values(used_at=func.now())
            .returning(RecoveryCode.id)
        )
        if spent is None:
            return False
        email = (await session.scalars(select(User.email).where(User.id == user_id))).one()
        await enqueue_account_email(session, email, "recovery_code_used")
    log.info("recovery_code_used", user_id=str(user_id))
    return True


async def confirm_identity(
    database: Database,
    sealer: Sealer | None,
    limiter: RateLimiter,
    *,
    user_id: UUID,
    password: str,
    code: str | None,
) -> User:
    """Before anything that could lock the owner of an account out of it: being signed in isn't
    enough, as a browser may have been left open."""
    await limiter.hit(CONFIRM_PASSWORD, str(user_id))
    async with database.system_session() as session:
        user = (await session.scalars(select(User).where(User.id == user_id))).one()
    if not await verify_password(user.password_hash, password):
        raise AppError(403, "wrong_password", "The password is incorrect.")
    await check(database, sealer, limiter, user_id, code)
    await limiter.clear(CONFIRM_PASSWORD, str(user_id))
    return user


# ----- Turning it on and off -----


async def state(database: Database, user_id: UUID) -> tuple[bool, int]:
    """Whether it is on, and how many recovery codes are left."""
    async with database.system_session() as session:
        on = await is_on(session, user_id)
        left = await session.scalar(
            select(func.count())
            .select_from(RecoveryCode)
            .where(RecoveryCode.user_id == user_id, RecoveryCode.used_at.is_(None))
        )
    return on, left or 0


async def start(database: Database, sealer: Sealer | None, user_id: UUID) -> str:
    """A new key for the authenticator app. Nothing changes until a code from it is given."""
    if sealer is None:
        raise AppError(503, "not_set_up", "Two-step sign-in isn't set up on this site yet.")
    key = totp.new_key()
    sealed = sealer.seal_code_key(totp.decode_key(key), user_id)
    async with database.system_session() as session:
        saved = await session.scalar(
            insert(SecondStep)
            .values(user_id=user_id, sealed_key=sealed)
            .on_conflict_do_update(
                index_elements=[SecondStep.user_id],
                set_={"sealed_key": sealed, "created_at": func.now(), "last_step": 0},
                where=SecondStep.confirmed_at.is_(None),
            )
            .returning(SecondStep.id)
        )
    if saved is None:
        raise AppError(409, "already_on", "Two-step sign-in is already on.")
    return key


async def confirm(
    database: Database, sealer: Sealer | None, limiter: RateLimiter, user_id: UUID, code: str
) -> list[str]:
    """Turns it on, and returns the recovery codes. They can't be shown again."""
    await limiter.hit(SECOND_STEP, str(user_id))
    async with database.system_session() as session:
        step = await session.scalar(
            select(SecondStep).where(
                SecondStep.user_id == user_id,
                SecondStep.confirmed_at.is_(None),
                # A key shown and left on a screen doesn't stay usable.
                SecondStep.created_at > func.now() - func.make_interval(0, 0, 0, 0, 1),
            )
        )
    if step is None:
        raise AppError(409, "start_again", "Start again to get a new key.")
    matched = totp.matching_step(_open(sealer, step), code)
    if matched is None:
        raise wrong_code()
    async with database.system_session() as session:
        done = await session.scalar(
            update(SecondStep)
            .where(
                SecondStep.id == step.id,
                SecondStep.sealed_key == step.sealed_key,
                SecondStep.confirmed_at.is_(None),
            )
            .values(confirmed_at=func.now(), last_step=matched)
            .returning(SecondStep.id)
        )
        if done is None:
            raise AppError(409, "start_again", "Start again to get a new key.")
        codes = await _new_codes(session, user_id)
        email = (await session.scalars(select(User.email).where(User.id == user_id))).one()
        await enqueue_account_email(session, email, "two_step_on")
    await limiter.clear(SECOND_STEP, str(user_id))
    log.info("second_step_on", user_id=str(user_id))
    return codes


async def new_codes(database: Database, user_id: UUID) -> list[str]:
    async with database.system_session() as session:
        if not await is_on(session, user_id):
            raise AppError(409, "not_on", "Two-step sign-in is off.")
        return await _new_codes(session, user_id)


async def _new_codes(session: AsyncSession, user_id: UUID) -> list[str]:
    codes = ["".join(secrets.choice(LETTERS) for _ in range(12)) for _ in range(RECOVERY_CODES)]
    await session.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user_id))
    session.add_all(RecoveryCode(user_id=user_id, code_hash=hash_token(code)) for code in codes)
    return [f"{code[:4]}-{code[4:8]}-{code[8:]}" for code in codes]


async def turn_off(database: Database, user_id: UUID) -> None:
    async with database.system_session() as session:
        await _remove(session, user_id)
    log.info("second_step_off", user_id=str(user_id))


async def turn_off_for(database: Database, email: str) -> None:
    """For the site's operator, once someone who lost both their app and their codes has shown who
    they are. It signs them out everywhere, and they still need their password."""
    async with database.system_session() as session:
        user_id = await session.scalar(select(User.id).where(User.email == email))
        if user_id is None or not await is_on(session, user_id):
            raise AppError(404, "not_on", "No account with that address has two-step sign-in on.")
        await _remove(session, user_id)
        await session.execute(
            update(UserSession)
            .where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
            .values(revoked_at=func.now())
        )
    log.warning("second_step_off_by_operator", user_id=str(user_id))


async def _remove(session: AsyncSession, user_id: UUID) -> None:
    await session.execute(delete(SecondStep).where(SecondStep.user_id == user_id))
    await session.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user_id))
    email = (await session.scalars(select(User.email).where(User.id == user_id))).one()
    await enqueue_account_email(session, email, "two_step_off")


def picture(link: str) -> tuple[str, int]:
    """The setup link as a QR code: an SVG path of one-unit squares, and its width. Drawn here, so
    the key goes to no other site."""
    rows = [bytes(row) for row in segno.make_qr(link, error="m").matrix]
    path = "".join(
        f"M{x} {y}h1v1h-1z" for y, row in enumerate(rows) for x, dark in enumerate(row) if dark
    )
    return path, len(rows)
