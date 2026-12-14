from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from app.agents.planning import Plan

Username = Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True,
                                            pattern=r"^[a-z][a-z0-9_]{2,31}$")]


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: Username
    password: str = Field(min_length=8, max_length=72)

    @field_validator("password")
    @classmethod
    def fits_bcrypt(cls, value: str) -> str:
        if len(value.encode("utf-8")) > 72:
            raise ValueError("password exceeds bcrypt byte limit")
        return value


class ConversationCreate(BaseModel):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)] = "新建会话"


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    conversation_id: UUID | None = None
    reference_image_id: UUID | None = None
    image_ids: list[UUID] = Field(default_factory=list, max_length=8)


class ResumeRequest(BaseModel):
    """interrupt_id 对应一次等待，可防止旧页面确认新的中断。"""

    model_config = ConfigDict(extra="forbid")
    interrupt_id: str = Field(min_length=1, max_length=64)
    action: Literal["approve", "edit", "provide_reference", "use_blind_metrics"]
    plan: Plan | None = None
    reference_image_id: UUID | None = None

