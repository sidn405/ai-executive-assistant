"""Services with their approved prices, and approved answers.

These records are the only source the assistant has for prices and answers.
"""

from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.auth.tenancy import Access
from app.errors import AppError
from app.models import Faq, Service
from app.services import audit

# Keeps both lists small enough to return whole and, later, to give to the assistant.
MAX_ITEMS = 200
PRICE = ("price_type", "price_minor")


async def list_services(access: Access) -> list[Service]:
    return list(await access.session.scalars(select(Service).order_by(Service.id)))


async def create_service(access: Access, values: dict[str, Any]) -> Service:
    await _check_room(access, Service)
    service = Service(tenant_id=access.tenant_id, **values)
    _check_price(service)
    access.session.add(service)
    await _save_service(access)
    audit.record(access, "service.create", target=service.id, changes=_price(service))
    return service


async def update_service(access: Access, service_id: UUID, values: dict[str, Any]) -> Service:
    service = await _find(access, Service, service_id)
    before = _price(service)
    for field, value in values.items():
        setattr(service, field, value)
    _check_price(service)
    await _save_service(access)
    changes: dict[str, Any] = {"fields": sorted(values)}
    if _price(service) != before:
        changes |= {"price_before": before, "price_after": _price(service)}
    audit.record(access, "service.update", target=service_id, changes=changes)
    return service


async def delete_service(access: Access, service_id: UUID) -> None:
    service = await _find(access, Service, service_id)
    audit.record(access, "service.delete", target=service_id, changes=_price(service))
    await access.session.delete(service)


async def list_faqs(access: Access) -> list[Faq]:
    return list(await access.session.scalars(select(Faq).order_by(Faq.id)))


async def create_faq(access: Access, values: dict[str, Any]) -> Faq:
    await _check_room(access, Faq)
    faq = Faq(tenant_id=access.tenant_id, **values)
    _check_answer(faq)
    access.session.add(faq)
    await access.session.flush()
    audit.record(access, "faq.create", target=faq.id)
    return faq


async def update_faq(access: Access, faq_id: UUID, values: dict[str, Any]) -> Faq:
    faq = await _find(access, Faq, faq_id)
    for field, value in values.items():
        setattr(faq, field, value)
    _check_answer(faq)
    await access.session.flush()
    audit.record(access, "faq.update", target=faq_id, changes={"fields": sorted(values)})
    return faq


async def delete_faq(access: Access, faq_id: UUID) -> None:
    faq = await _find(access, Faq, faq_id)
    audit.record(access, "faq.delete", target=faq_id)
    await access.session.delete(faq)


async def _find[T: (Service, Faq)](access: Access, model: type[T], item_id: UUID) -> T:
    item = await access.session.scalar(select(model).where(model.id == item_id).with_for_update())
    if item is None:
        raise AppError(404, "not_found", "That item was not found. It may have been deleted.")
    return item


async def _check_room(access: Access, model: type[Service] | type[Faq]) -> None:
    count = await access.session.scalar(select(func.count()).select_from(model)) or 0
    if count >= MAX_ITEMS:
        raise AppError(409, "limit_reached", f"You can have up to {MAX_ITEMS}. Delete one first.")


async def _save_service(access: Access) -> None:
    try:
        await access.session.flush()
    except IntegrityError as error:
        if "uq_services_name" not in str(error.orig):
            raise
        raise AppError(
            409, "duplicate_name", "You already have a service with that name."
        ) from error


def _price(service: Service) -> dict[str, Any]:
    return {field: getattr(service, field) for field in PRICE}


def _check_price(service: Service) -> None:
    if service.price_type == "quote_only":
        if service.price_minor is not None:
            raise AppError(
                422, "price_not_allowed", "A quote-only service can't have a price. Remove it."
            )
    elif service.price_minor is None:
        raise AppError(422, "price_required", "Enter a price, or choose quote only.")


def _check_answer(faq: Faq) -> None:
    if faq.active and not faq.answer:
        raise AppError(422, "answer_required", "Write an answer before turning this question on.")
