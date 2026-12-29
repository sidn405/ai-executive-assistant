from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from app.api.fields import Email, Name
from app.auth import rate_limit, second_step, service, totp
from app.auth.dependencies import (
    SESSION_COOKIE,
    AppDatabase,
    AppSealer,
    AppSettings,
    Breached,
    CurrentDevice,
    CurrentUser,
    Limiter,
)
from app.config import Settings
from app.errors import AppError
from app.services.platform import is_operator

router = APIRouter(prefix="/auth", tags=["auth"])

# Length rules for new passwords live in app.auth.passwords. This only bounds the input.
Password = Annotated[str, StringConstraints(min_length=1, max_length=1000)]
Token = Annotated[str, StringConstraints(min_length=20, max_length=200)]


TermsVersion = Annotated[
    str,
    StringConstraints(min_length=1, max_length=40),
    Field(description="The version of the terms the person was shown and agreed to"),
]


class Registration(BaseModel):
    email: Email
    password: Password
    full_name: Name
    terms_version: TermsVersion


Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]


class Login(BaseModel):
    email: Email
    password: Password
    code: Code | None = Field(
        default=None,
        description="From the authenticator app, or a recovery code. Asked for with `code_needed`",
    )


class Identity(BaseModel):
    """The person's password again, and a code if they have two-step sign-in on."""

    password: Password
    code: Code | None = None


class NewPassword(Identity):
    new_password: Password


class NewEmail(Identity):
    email: Email


class AppCode(BaseModel):
    code: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[0-9]{3} ?[0-9]{3}$")]


class TwoStep(BaseModel):
    on: bool
    recovery_codes_left: int
    available: bool = Field(description="Whether it can be turned on at this site")


class TwoStepSetup(BaseModel):
    key: str = Field(description="To type into an authenticator app")
    link: str = Field(description="Opens an authenticator app on this device")
    picture: str = Field(description="The link as a QR code: an SVG path of one-unit squares")
    picture_size: int = Field(description="The width and height of the picture")


class RecoveryCodes(BaseModel):
    codes: list[str] = Field(description="Shown once: only their hashes are kept")


class EmailRequest(BaseModel):
    email: Email


class TokenAndPassword(BaseModel):
    token: Token
    password: Password


class BusinessSummary(BaseModel):
    id: UUID
    name: str
    status: str
    role: str
    is_demo: bool
    erase_after: datetime | None = Field(description="Set while it is being deleted")


class Account(BaseModel):
    id: UUID
    email: str
    full_name: str
    businesses: list[BusinessSummary]
    site_operator: bool = Field(description="Whether the admin page exists for this person")
    terms_due: bool = Field(description="They have yet to agree to the terms as they are now")


class Agreement(BaseModel):
    version: TermsVersion


class SessionInfo(BaseModel):
    id: UUID
    created_at: datetime
    last_seen_at: datetime
    user_agent: str | None
    ip_prefix: str | None
    current: bool


def set_session_cookie(response: Response, value: str, settings: Settings) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        value,
        max_age=int(service.SESSION_LIFETIME.total_seconds()),
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
    )


def clear_session_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        SESSION_COOKIE, httponly=True, secure=settings.secure_cookies, samesite="lax"
    )


@router.post("/register", status_code=204)
async def register(
    body: Registration,
    database: AppDatabase,
    breached: Breached,
    limiter: Limiter,
    device: CurrentDevice,
) -> None:
    # A rejected choice is not an attempt.
    service.check_terms(body.terms_version)
    service.check_password(body.password, body.email)
    await limiter.hit(rate_limit.PASSWORD_CHECK, device.ip_prefix)
    await service.check_new_password(breached, body.password, body.email)
    await limiter.hit(rate_limit.REGISTER_IP, device.ip_prefix)
    await limiter.hit(rate_limit.EMAIL_ADDRESS, body.email)
    await service.register(
        database, email=body.email, password=body.password, full_name=body.full_name
    )


@router.post("/resend-verification", status_code=204)
async def resend_verification(
    body: EmailRequest, database: AppDatabase, limiter: Limiter, device: CurrentDevice
) -> None:
    await limiter.hit(rate_limit.EMAIL_IP, device.ip_prefix)
    await limiter.hit(rate_limit.EMAIL_ADDRESS, body.email)
    await service.request_email(database, email=body.email, reset=False)


@router.post("/verify-email", status_code=204)
async def verify_email(
    body: TokenAndPassword,
    request: Request,
    response: Response,
    database: AppDatabase,
    limiter: Limiter,
    device: CurrentDevice,
    settings: AppSettings,
) -> None:
    await limiter.hit(rate_limit.TOKEN_IP, device.ip_prefix)
    await limiter.hit(rate_limit.LOGIN_ACCOUNT, body.token)
    cookie = await service.verify_email(
        database,
        token=body.token,
        password=body.password,
        device=device,
        replaces=request.cookies.get(SESSION_COOKIE),
    )
    set_session_cookie(response, cookie, settings)


@router.post("/login", status_code=204)
async def login(
    body: Login,
    request: Request,
    response: Response,
    database: AppDatabase,
    sealer: AppSealer,
    limiter: Limiter,
    device: CurrentDevice,
    settings: AppSettings,
) -> None:
    await limiter.hit(rate_limit.LOGIN_IP, device.ip_prefix)
    await limiter.hit(rate_limit.LOGIN_ACCOUNT, body.email)
    cookie = await service.login(
        database,
        sealer,
        limiter,
        email=body.email,
        password=body.password,
        code=body.code,
        device=device,
        replaces=request.cookies.get(SESSION_COOKIE),
    )
    await limiter.clear(rate_limit.LOGIN_ACCOUNT, body.email)
    set_session_cookie(response, cookie, settings)


@router.post("/logout", status_code=204)
async def logout(
    user: CurrentUser, response: Response, database: AppDatabase, settings: AppSettings
) -> None:
    await service.revoke_session(database, user_id=user.user_id, session_id=user.session_id)
    clear_session_cookie(response, settings)


@router.post("/forgot-password", status_code=204)
async def forgot_password(
    body: EmailRequest, database: AppDatabase, limiter: Limiter, device: CurrentDevice
) -> None:
    await limiter.hit(rate_limit.EMAIL_IP, device.ip_prefix)
    await limiter.hit(rate_limit.EMAIL_ADDRESS, body.email)
    await service.request_email(database, email=body.email, reset=True)


@router.post("/reset-password", status_code=204)
async def reset_password(
    body: TokenAndPassword,
    response: Response,
    database: AppDatabase,
    breached: Breached,
    limiter: Limiter,
    device: CurrentDevice,
    settings: AppSettings,
) -> None:
    await limiter.hit(rate_limit.TOKEN_IP, device.ip_prefix)
    user = await service.reset_password(
        database, breached, token=body.token, password=body.password
    )
    await limiter.clear(rate_limit.LOGIN_ACCOUNT, user.email)
    await second_step.forget_tries(limiter, user.id)
    clear_session_cookie(response, settings)


@router.post("/change-password", status_code=204)
async def change_password(
    body: NewPassword,
    user: CurrentUser,
    database: AppDatabase,
    sealer: AppSealer,
    breached: Breached,
    limiter: Limiter,
) -> None:
    """Signs out every other device."""
    account = await second_step.confirm_identity(
        database, sealer, limiter, user_id=user.user_id, password=body.password, code=body.code
    )
    await service.change_password(
        database, breached, user=account, session_id=user.session_id, password=body.new_password
    )


@router.post("/change-email", status_code=204)
async def change_email(
    body: NewEmail,
    user: CurrentUser,
    database: AppDatabase,
    sealer: AppSealer,
    limiter: Limiter,
    settings: AppSettings,
) -> None:
    """Sends a link to the new address. The answer is the same if another account has it."""
    account = await second_step.confirm_identity(
        database, sealer, limiter, user_id=user.user_id, password=body.password, code=body.code
    )
    if is_operator(settings, account.email):
        raise AppError(
            409,
            "operator_email",
            "This address opens the admin page. Change PLATFORM_ADMIN_EMAIL in the hosting "
            "settings first.",
        )
    await limiter.hit(rate_limit.EMAIL_ADDRESS, str(user.user_id))
    await limiter.hit(rate_limit.EMAIL_ADDRESS, body.email)
    await service.ask_to_change_email(database, user=account, email=body.email)


@router.post("/confirm-new-email", status_code=204)
async def confirm_new_email(
    body: TokenAndPassword, database: AppDatabase, limiter: Limiter, device: CurrentDevice
) -> None:
    await limiter.hit(rate_limit.TOKEN_IP, device.ip_prefix)
    await limiter.hit(rate_limit.LOGIN_ACCOUNT, body.token)
    await service.confirm_new_email(database, token=body.token, password=body.password)


@router.get("/two-step")
async def two_step(user: CurrentUser, database: AppDatabase, sealer: AppSealer) -> TwoStep:
    on, left = await second_step.state(database, user.user_id)
    return TwoStep(on=on, recovery_codes_left=left if on else 0, available=sealer is not None)


@router.post("/two-step/start")
async def start_two_step(
    body: Identity,
    user: CurrentUser,
    database: AppDatabase,
    sealer: AppSealer,
    limiter: Limiter,
    settings: AppSettings,
    response: Response,
) -> TwoStepSetup:
    """A key for the authenticator app. Nothing changes until `/two-step/confirm`."""
    account = await second_step.confirm_identity(
        database, sealer, limiter, user_id=user.user_id, password=body.password, code=body.code
    )
    key = await second_step.start(database, sealer, user.user_id)
    link = totp.setup_link(key, account.email, settings.product_name)
    picture, size = second_step.picture(link)
    response.headers["Cache-Control"] = "no-store"
    return TwoStepSetup(key=key, link=link, picture=picture, picture_size=size)


@router.post("/two-step/confirm")
async def confirm_two_step(
    body: AppCode,
    user: CurrentUser,
    database: AppDatabase,
    sealer: AppSealer,
    limiter: Limiter,
    response: Response,
) -> RecoveryCodes:
    response.headers["Cache-Control"] = "no-store"
    return RecoveryCodes(
        codes=await second_step.confirm(
            database, sealer, limiter, user.user_id, body.code.replace(" ", "")
        )
    )


@router.post("/two-step/recovery-codes")
async def replace_recovery_codes(
    body: Identity,
    user: CurrentUser,
    database: AppDatabase,
    sealer: AppSealer,
    limiter: Limiter,
    response: Response,
) -> RecoveryCodes:
    """New codes. The earlier ones stop working."""
    await second_step.confirm_identity(
        database, sealer, limiter, user_id=user.user_id, password=body.password, code=body.code
    )
    response.headers["Cache-Control"] = "no-store"
    return RecoveryCodes(codes=await second_step.new_codes(database, user.user_id))


@router.post("/two-step/off", status_code=204)
async def turn_off_two_step(
    body: Identity, user: CurrentUser, database: AppDatabase, sealer: AppSealer, limiter: Limiter
) -> None:
    await second_step.confirm_identity(
        database, sealer, limiter, user_id=user.user_id, password=body.password, code=body.code
    )
    await second_step.turn_off(database, user.user_id)


@router.get("/me")
async def me(user: CurrentUser, database: AppDatabase, settings: AppSettings) -> Account:
    found, businesses = await service.account(database, user.user_id)
    async with database.system_session() as session:
        agreed = await service.has_agreed(session, found.id)
    return Account(
        id=found.id,
        email=found.email,
        full_name=found.full_name,
        businesses=[BusinessSummary.model_validate(b, from_attributes=True) for b in businesses],
        site_operator=is_operator(settings, found.email),
        terms_due=not agreed,
    )


@router.post("/agree-to-terms", status_code=204)
async def agree_to_terms(body: Agreement, user: CurrentUser, database: AppDatabase) -> None:
    await service.agree_to_terms(database, user.user_id, body.version)


@router.get("/sessions")
async def sessions(user: CurrentUser, database: AppDatabase) -> list[SessionInfo]:
    return [
        SessionInfo(
            id=s.id,
            created_at=s.created_at,
            last_seen_at=s.last_seen_at,
            user_agent=s.user_agent,
            ip_prefix=s.ip_prefix,
            current=s.id == user.session_id,
        )
        for s in await service.list_sessions(database, user.user_id)
    ]


@router.delete("/sessions/{session_id}", status_code=204)
async def revoke_session(session_id: UUID, user: CurrentUser, database: AppDatabase) -> None:
    await service.revoke_session(database, user_id=user.user_id, session_id=session_id)
