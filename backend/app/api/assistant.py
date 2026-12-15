from typing import Annotated, ClassVar, Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field, StringConstraints

from app.agents.tools import Mode, Risk, Tool
from app.api.fields import Changes, Input, Name, OptionalText
from app.auth.tenancy import CurrentBusiness
from app.services import assistant as service

router = APIRouter(prefix="/assistant", tags=["assistant"])

VoiceGender = Literal["female", "male"]
Personality = Literal["professional", "friendly", "formal", "conversational"]
Language = Literal["en-US", "es-US"]
Accent = Literal["american", "british", "australian", "indian", "mexican", "caribbean", "castilian"]
Greeting = Annotated[OptionalText, Field(max_length=500)]


class Assistant(BaseModel):
    name: str
    personality: Personality
    language: Language
    communication_style: str | None
    greeting: str | None
    difficult_customer_instructions: str | None
    intake_questions: list[str]
    voice_gender: VoiceGender
    voice_accent: Accent | None
    speaking_rate: float
    opening: str = Field(description="The greeting as customers get it")
    version: int


class AssistantChanges(Changes):
    not_null: ClassVar = frozenset(
        {"name", "personality", "language", "voice_gender", "speaking_rate", "intake_questions"}
    )

    version: int = Field(description="The version these changes were made to")
    name: Annotated[Name, StringConstraints(max_length=50)] | None = None
    personality: Personality | None = None
    language: Language | None = None
    communication_style: OptionalText = None
    greeting: Greeting = None
    difficult_customer_instructions: OptionalText = None
    intake_questions: (
        Annotated[list[Annotated[Name, StringConstraints(max_length=200)]], Field(max_length=10)]
        | None
    ) = None
    voice_gender: VoiceGender | None = None
    voice_accent: Accent | None = None
    speaking_rate: Annotated[float, Field(ge=0.5, le=2, multiple_of=0.05)] | None = None


class Permission(BaseModel):
    key: str
    label: str
    risk: Risk
    mode: Mode
    modes: list[Mode] = Field(description="The choices this tool's risk leaves open")


class PermissionChoices(Input):
    permissions: dict[str, Mode]


def present(settings: service.Settings) -> Assistant:
    found = settings.assistant
    return Assistant.model_validate(
        {name: getattr(found, name) for name in Assistant.model_fields if name != "opening"}
        | {"opening": settings.opening}
    )


def present_permissions(permissions: list[tuple[Tool, Mode]]) -> list[Permission]:
    return [
        Permission(key=t.key, label=t.label, risk=t.risk, mode=mode, modes=list(t.modes))
        for t, mode in permissions
    ]


@router.get("")
async def get_assistant(current: CurrentBusiness) -> Assistant:
    async with current.open("member") as access:
        return present(await service.get_settings(access))


@router.patch("")
async def update_assistant(body: AssistantChanges, current: CurrentBusiness) -> Assistant:
    values = body.sent()
    values.pop("version")
    async with current.open("admin") as access:
        return present(await service.update_settings(access, version=body.version, values=values))


@router.get("/permissions")
async def get_permissions(current: CurrentBusiness) -> list[Permission]:
    async with current.open("owner") as access:
        return present_permissions(await service.get_permissions(access))


@router.put("/permissions")
async def set_permissions(body: PermissionChoices, current: CurrentBusiness) -> list[Permission]:
    async with current.open("owner") as access:
        return present_permissions(await service.set_permissions(access, body.permissions))
