"""Request limits kept in Redis. If Redis is unavailable, authentication is refused."""

import hashlib
import ipaddress
from dataclasses import dataclass

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.errors import AppError

log = structlog.get_logger()


@dataclass(frozen=True)
class Limit:
    name: str
    count: int
    seconds: int


LOGIN_IP = Limit("login-ip", 30, 15 * 60)
# Counts attempts for an address whether or not an account exists. A success or a password
# reset clears it, so the owner of a targeted account always has a way back in.
LOGIN_ACCOUNT = Limit("login-account", 10, 15 * 60)
REGISTER_IP = Limit("register-ip", 10, 60 * 60)
EMAIL_IP = Limit("email-ip", 20, 60 * 60)
EMAIL_ADDRESS = Limit("email-address", 5, 60 * 60)
TOKEN_IP = Limit("token-ip", 30, 15 * 60)
# New passwords looked up in the list of breached ones. Being refused isn't an attempt to register.
PASSWORD_CHECK = Limit("password-check", 30, 15 * 60)
# Asking a signed-in person for their password again.
CONFIRM_PASSWORD = Limit("confirm-password", 10, 15 * 60)
# Codes for the second step, per person. Three codes in a million are right at any moment.
SECOND_STEP = Limit("second-step", 5, 15 * 60)
SECOND_STEP_DAY = Limit("second-step-day", 30, 24 * 60 * 60)
INVITE = Limit("invite", 20, 24 * 60 * 60)  # emails to people who may not know the business
DOWNLOAD = Limit("download", 5, 60 * 60)  # everything a business has, per business
CREATE_BUSINESS = Limit("create-business", 10, 24 * 60 * 60)
ADMIN_UNLOCK = Limit("admin-unlock", 5, 15 * 60)
ADMIN_CODE = Limit("admin-code", 1, 5 * 60)  # longer than a code is accepted for
CHAT = Limit("chat", 40, 5 * 60)
# Password tries and sign-ins to a calendar, per business.
CALENDAR_CONNECT = Limit("calendar-connect", 10, 60 * 60)
INTEGRATION_CONNECT = Limit("integration-connect", 10, 60 * 60)
# What one business's Zapier account asks for. Also what ends a Zap that sets itself off.
ZAPIER = Limit("zapier", 200, 10 * 60)
# Searches for a phone number, and picks, per business.
NUMBERS = Limit("numbers", 40, 60 * 60)
# Reasons for calls that Claude reads, per business.
OUTBOUND_CHECK = Limit("outbound-check", 40, 60 * 60)

# Requests that reach the payment provider, per person.
BILLING = Limit("billing", 30, 10 * 60)
# Opening an invoice's payment page, per network. Links are far too long to guess.
PAY_PAGE = Limit("pay-page", 120, 10 * 60)
PAY_START = Limit("pay-start", 20, 10 * 60)

# Unsubscribing, per network. High: a mail provider's one-click requests share a few addresses.
UNSUBSCRIBE = Limit("unsubscribe", 600, 10 * 60)
NEWSLETTER_TEST = Limit("newsletter-test", 10, 60 * 60)


def network(ip: str | None) -> str:
    """The /24 or /64 an address belongs to. One IPv6 customer usually controls a whole /64."""
    try:
        address = ipaddress.ip_address(ip or "")
    except ValueError:
        return "unknown"
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    prefix = 24 if address.version == 4 else 64
    return str(ipaddress.ip_network(f"{address}/{prefix}", strict=False))


class RateLimiter:
    def __init__(self, redis: Redis | None) -> None:
        self._redis = redis

    async def hit(self, limit: Limit, subject: str) -> None:
        """Count one attempt, refusing it once the limit is passed."""
        if self._redis is None:
            raise unavailable()
        key = self._key(limit, subject)
        try:
            async with self._redis.pipeline(transaction=True) as pipeline:
                pipeline.incr(key)
                pipeline.expire(key, limit.seconds, nx=True)
                pipeline.ttl(key)
                count, _, ttl = await pipeline.execute()
        except RedisError as error:
            log.error("rate_limit_unavailable", error_type=type(error).__name__)
            raise unavailable() from error
        if count > limit.count:
            log.warning("rate_limited", limit=limit.name)
            raise AppError(
                429,
                "too_many_attempts",
                f"Too many attempts. Try again in {max(1, round(ttl / 60))} min.",
                headers={"Retry-After": str(max(1, ttl))},
            )

    async def first(self, limit: Limit, subject: str) -> bool:
        """Whether this is the first time within the limit's period."""
        if self._redis is None:
            raise unavailable()
        try:
            key = self._key(limit, subject)
            return bool(await self._redis.set(key, 1, ex=limit.seconds, nx=True))
        except RedisError as error:
            log.error("rate_limit_unavailable", error_type=type(error).__name__)
            raise unavailable() from error

    async def clear(self, limit: Limit, subject: str) -> None:
        if self._redis is None:
            return
        try:
            await self._redis.delete(self._key(limit, subject))
        except RedisError as error:
            # The count expires by itself, so this must not undo a completed sign-in or reset.
            log.warning("rate_limit_unavailable", error_type=type(error).__name__)

    @staticmethod
    def _key(limit: Limit, subject: str) -> str:
        # Hashed so that Redis holds no readable email or IP addresses.
        digest = hashlib.sha256(subject.casefold().encode()).hexdigest()
        return f"rl:{limit.name}:{digest}"


def unavailable() -> AppError:
    return AppError(
        503, "temporarily_unavailable", "This is temporarily unavailable. Try again shortly."
    )
