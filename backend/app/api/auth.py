from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from app.api.fields import Email, Name
from app.auth import rate_limit, service
from app.auth.dependencies import (
    SESSION_COOKIE,
    AppDatabase,
    AppSettings,
    CurrentDevice,
    CurrentUser,
    Limiter,
)
from app.config import Settings
from app.services.platform import is_operator

router = APIRouter(prefix="/auth", tags=["auth"])

# Length rules for new passwords live in app.auth.passwords. This only bounds the input.
Password = Annotated[str, StringConstraints(min_length=1, max_length=1000)]
Token = Annotated[str, StringConstraints(min_length=20, max_length=200)]


class Registration(BaseModel):
    email: Email
    password: Password
    full_name: Name


class Login(BaseModel):
    email: Email
    password: Password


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


class Account(BaseModel):
    id: UUID
    email: str
    full_name: str
    businesses: list[BusinessSummary]
    site_operator: bool = Field(description="Whether the admin page exists for this person")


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
    body: Registration, database: AppDatabase, limiter: Limiter, device: CurrentDevice
) -> None:
    service.check_password(body.password, body.email)  # a rejected choice is not an attempt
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
    limiter: Limiter,
    device: CurrentDevice,
    settings: AppSettings,
) -> None:
    await limiter.hit(rate_limit.LOGIN_IP, device.ip_prefix)
    await limiter.hit(rate_limit.LOGIN_ACCOUNT, body.email)
    cookie = await service.login(
        database,
        email=body.email,
        password=body.password,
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
    limiter: Limiter,
    device: CurrentDevice,
    settings: AppSettings,
) -> None:
    await limiter.hit(rate_limit.TOKEN_IP, device.ip_prefix)
    email = await service.reset_password(database, token=body.token, password=body.password)
    await limiter.clear(rate_limit.LOGIN_ACCOUNT, email)
    clear_session_cookie(response, settings)


@router.get("/me")
async def me(user: CurrentUser, database: AppDatabase, settings: AppSettings) -> Account:
    found, businesses = await service.account(database, user.user_id)
    return Account(
        id=found.id,
        email=found.email,
        full_name=found.full_name,
        businesses=[BusinessSummary.model_validate(b, from_attributes=True) for b in businesses],
        site_operator=is_operator(settings, found.email),
    )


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
