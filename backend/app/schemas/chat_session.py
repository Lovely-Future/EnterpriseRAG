from datetime import datetime
from typing import Any

from pydantic import Field, field_validator

from app.schemas.chat import Citation, HydratedChunk, Mode
from app.schemas.common import Input


class SessionAnswer(Input):
    mode: Mode
    answer: str = ""
    trace_id: str = ""
    intent: str | None = None
    chunks: list[HydratedChunk] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)
    refused: bool | None = None
    latency_ms: int | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    route_path: list[dict[str, Any]] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)
    complete: bool = False


class SessionTurn(Input):
    id: int
    question: str
    answers: list[SessionAnswer] = Field(default_factory=list)
    error: str = ""


class ChatSessionWrite(Input):
    title: str = Field(min_length=1, max_length=200)
    kb_pids: list[str] = Field(min_length=1)
    mode: Mode = "agentic"
    paired: bool = False
    other_mode: Mode = "naive"
    sort_key: datetime | None = None
    turns: list[SessionTurn] = Field(min_length=1)

    @field_validator("kb_pids")
    @classmethod
    def unique_kb(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))


class ChatSessionReplace(ChatSessionWrite):
    revision: int = Field(ge=1)


class ChatSessionSummary(Input):
    public_id: str
    title: str
    kb_pids: list[str]
    mode: Mode
    paired: bool
    other_mode: Mode
    turn_count: int
    revision: int
    sort_key: datetime
    updated_at: datetime


class ChatSessionDetail(ChatSessionSummary):
    turns: list[SessionTurn]


class ChatSessionList(Input):
    items: list[ChatSessionSummary | ChatSessionDetail]
    total: int