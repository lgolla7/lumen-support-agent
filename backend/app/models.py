"""Request schemas for the HTTP API."""
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

SessionId = Annotated[str, Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]
ChaosMode = Literal["off", "tools", "llm"]


class ChatRequest(BaseModel):
    session_id: SessionId
    message: str = Field(min_length=1, max_length=2000)
    chaos: ChaosMode = "off"


class VoiceSessionRequest(BaseModel):
    session_id: SessionId


class VoiceToolRequest(BaseModel):
    session_id: SessionId
    call_id: str = Field(max_length=128)
    name: str = Field(max_length=64)
    arguments: str = Field(default="{}", max_length=8000)
    chaos: ChaosMode = "off"


class VoiceEventRequest(BaseModel):
    session_id: SessionId
    type: Literal["transcript", "usage"]
    role: Literal["user", "assistant"] | None = None
    text: str | None = Field(default=None, max_length=4000)
    interrupted: bool = False
    usage: dict[str, Any] | None = None
    steps: list[dict[str, Any]] = Field(default_factory=list)
