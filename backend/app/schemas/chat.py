from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.schemas.common import Input

Mode = Literal["naive", "hybrid", "hybrid_wiki_graph", "agentic"]
Intent = Literal["simple_fact", "multi_hop", "global_wiki", "out_of_scope"]


class Question(Input):
    query: str = Field(min_length=1, max_length=4000)
    kb_pids: list[str] = Field(min_length=1)
    strict_cite_check: bool = False

    @model_validator(mode="after")
    def normalized(self):
        self.query = self.query.strip()
        if not self.query:
            raise ValueError("问题不能为空")
        self.kb_pids = list(dict.fromkeys(self.kb_pids))
        return self


class ChatQuery(Question):
    mode: Mode = "agentic"


class Compare(Question):
    modes: tuple[Mode, Mode]

    @model_validator(mode="after")
    def distinct_modes(self):
        if self.modes[0] == self.modes[1]:
            raise ValueError("请选择两种不同的模式")
        return self


class Citation(BaseModel):
    ref_no: int
    chunk_id: int
    doc_public_id: str
    loc_meta: dict


class HydratedChunk(Citation):
    doc_title: str
    heading_path: str
    content: str
    score: float


class TraceSummary(BaseModel):
    trace_id: str
    mode: Mode
    intent: Intent
    route_path: list[dict]
    hydrated_chunk_ids: list[int]
    latency_ms: int
    prompt_tokens: int
    completion_tokens: int
    refused: bool


class ComparedAnswer(TraceSummary):
    answer: str
    citations: list[Citation]
    chunks: list[HydratedChunk]
    cite_check_status: Literal["passed", "stripped", "refused"]


class Comparison(BaseModel):
    left: ComparedAnswer
    right: ComparedAnswer


class TraceDetail(TraceSummary):
    user_id: int
    allowed_kb_ids: list[int]
    query_text: str
    citations_json: list[Citation]
    created_at: datetime
