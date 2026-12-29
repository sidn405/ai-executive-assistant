from sqlalchemy import UniqueConstraint
from sqlalchemy.orm import Mapped

from app.models.base import Base, TenantOwned, one_of


class SetupStep(TenantOwned, Base):
    """What the owner said about a step of the guided setup: looked at, or left for later. Steps
    that leave a record of their own, such as opening hours, are judged by that record instead."""

    __tablename__ = "setup_steps"
    __table_args__ = (UniqueConstraint("tenant_id", "step"), one_of("choice", "done", "later"))

    step: Mapped[str]
    choice: Mapped[str]
