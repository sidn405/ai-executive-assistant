"""Account messages. Links are created here, at sending time, so no usable link is ever queued."""

from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import select

from app.auth.tokens import hash_token, new_token
from app.database import Database
from app.integrations.ports import TransactionalMailer
from app.models import EmailToken, User

LIFETIMES = {
    "verify": timedelta(hours=24),
    "reset": timedelta(hours=1),
    "change": timedelta(hours=24),
}


async def send_account_email(
    database: Database, mailer: TransactionalMailer, origin: str, payload: dict[str, Any]
) -> None:
    email, purpose = payload["email"], payload["purpose"]
    if purpose == "account_deleted":  # there is no account left to look up
        await mailer.send(
            to=email,
            subject="Your account was deleted",
            text=(
                "Your account was deleted, along with your name, email address and password. "
                "This address no longer signs in.\n\n"
                "If this was not you, someone knew your password: change it anywhere else you "
                "use it."
            ),
        )
        return
    async with database.system_session() as session:
        user = await session.scalar(
            select(User).where(User.email == email, User.status == "active")
        )
        named = UUID(payload["user_id"]) if "user_id" in payload else None
        account = (
            await session.scalar(select(User).where(User.id == named, User.status == "active"))
            if named
            else user
        )
    if account is None:
        return  # nobody to write to
    if purpose == "change_email" and user is not None:
        purpose = "address_taken"

    # The person's name is left out on purpose: anyone can register someone else's address,
    # and the name would let them put their own words in an email we send.
    if purpose == "verify" and account.email_verified_at is None:
        link = await _link(database, account, "verify", origin, "verify-email")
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
        link = await _link(database, account, "reset", origin, "reset-password")
        subject = "Reset your password"
        text = (
            f"Choose a new password:\n\n{link}\n\n"
            "The link works once, for one hour. Using it signs you out everywhere.\n"
            "If you did not ask for this, ignore this email. Your password has not changed."
        )
    elif purpose == "password_changed":
        subject = "Your password was changed"
        text = (
            "The password for your account was just changed, and other devices were signed out."
            "\n\n"
            f"If this was not you, reset it now:\n\n{origin}/forgot-password"
        )
    elif purpose == "change_email":
        link = await _link(database, account, "change", origin, "change-email", new_email=email)
        subject = "Confirm your new email address"
        text = (
            f"Confirm that you want to sign in with this address from now on:\n\n{link}\n\n"
            "The link works once, for 24 hours. You will need your password.\n"
            "If you did not ask for this, ignore this email. Nothing has changed."
        )
    elif purpose == "address_taken":
        subject = "You already have an account"
        text = (
            "Someone, probably you, asked to use this email address for another account. "
            "It already has an account of its own, so nothing has changed.\n\n"
            "If this was not you, ignore this email."
        )
    elif purpose == "change_email_asked":
        subject = "A change of email address was asked for"
        text = (
            "Someone signed in to your account asked to change its email address. It changes "
            "once they open the link sent to the new address.\n\n"
            "If this was not you, reset your password now. That signs everyone out and stops the "
            f"change:\n\n{origin}/forgot-password"
        )
    elif purpose == "email_changed":
        subject = "Your email address was changed"
        text = (
            "Your account now has a different email address, and this one no longer signs in."
            "\n\nIf this was not you, someone knows your password: change it "
            "anywhere else you use it."
        )
    elif purpose == "two_step_on":
        subject = "Two-step sign-in is on"
        text = (
            "Signing in to your account now needs a code from your authenticator app. Keep your "
            "recovery codes somewhere safe: each one signs you in once without the app.\n\n"
            f"If this was not you, reset your password now:\n\n{origin}/forgot-password"
        )
    elif purpose == "two_step_off":
        subject = "Two-step sign-in is off"
        text = (
            "Your account can now be opened with the password alone.\n\n"
            f"If this was not you, reset your password now:\n\n{origin}/forgot-password"
        )
    elif purpose == "recovery_code_used":
        subject = "A recovery code was used"
        text = (
            "One of your recovery codes was just used in place of a code from your authenticator "
            "app. It won't work again.\n\n"
            f"If this was not you, reset your password now:\n\n{origin}/forgot-password"
        )
    else:
        raise ValueError("unknown purpose")
    await mailer.send(to=email, subject=subject, text=text)


async def _link(
    database: Database,
    user: User,
    purpose: Literal["verify", "reset", "change"],
    origin: str,
    path: str,
    *,
    new_email: str | None = None,
) -> str:
    token = new_token()
    async with database.system_session() as session:
        session.add(
            EmailToken(
                user_id=user.id,
                purpose=purpose,
                token_hash=hash_token(token),
                expires_at=datetime.now(UTC) + LIFETIMES[purpose],
                new_email=new_email,
            )
        )
    # After "#" so that browsers never send the token to a server or in a Referer header.
    return f"{origin}/{path}#{token}"
