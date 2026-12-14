"""Account messages. Links are created here, at sending time, so no usable link is ever queued."""

from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import select

from app.auth.tokens import hash_token, new_token
from app.database import Database
from app.integrations.ports import TransactionalMailer
from app.models import EmailToken, User

LIFETIMES = {"verify": timedelta(hours=24), "reset": timedelta(hours=1)}


async def send_account_email(
    database: Database, mailer: TransactionalMailer, origin: str, payload: dict[str, Any]
) -> None:
    email, purpose = payload["email"], payload["purpose"]
    async with database.system_session() as session:
        user = await session.scalar(
            select(User).where(User.email == email, User.status == "active")
        )
    if user is None:
        return  # nobody to write to

    # The person's name is left out on purpose: anyone can register someone else's address,
    # and the name would let them put their own words in an email we send.
    if purpose == "verify" and user.email_verified_at is None:
        link = await _link(database, user, "verify", origin, "verify-email")
        subject = "Confirm your email address"
        text = (
            "Confirm your email address to finish setting up your account:\n\n"
            f"{link}\n\n"
            "The link works once, for 24 hours. You will need the password you chose.\n"
            "If you did not create an account, ignore this email."
        )
    elif purpose == "verify":
        subject = "You already have an account"
        text = (
            "Someone, probably you, tried to register with this email address. "
            "You already have an account, so you can sign in:\n\n"
            f"{origin}/login\n\n"
            f"If you forgot your password, reset it here:\n\n{origin}/forgot-password\n\n"
            "If this was not you, ignore this email. Nothing has changed."
        )
    elif purpose == "reset":
        link = await _link(database, user, "reset", origin, "reset-password")
        subject = "Reset your password"
        text = (
            f"Choose a new password:\n\n{link}\n\n"
            "The link works once, for one hour. Using it signs you out everywhere.\n"
            "If you did not ask for this, ignore this email. Your password has not changed."
        )
    elif purpose == "password_changed":
        subject = "Your password was changed"
        text = (
            "The password for your account was just changed, and all devices were signed out.\n\n"
            f"If this was not you, reset it now:\n\n{origin}/forgot-password"
        )
    else:
        raise ValueError("unknown purpose")
    await mailer.send(to=user.email, subject=subject, text=text)


async def _link(
    database: Database, user: User, purpose: Literal["verify", "reset"], origin: str, path: str
) -> str:
    token = new_token()
    async with database.system_session() as session:
        session.add(
            EmailToken(
                user_id=user.id,
                purpose=purpose,
                token_hash=hash_token(token),
                expires_at=datetime.now(UTC) + LIFETIMES[purpose],
            )
        )
    # After "#" so that browsers never send the token to a server or in a Referer header.
    return f"{origin}/{path}#{token}"
