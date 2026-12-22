from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt


class Passage(BaseModel):
    """Each citation independently supports the entire passage."""

    model_config = ConfigDict(extra="forbid")
    body_md: str = Field(min_length=1)
    citations: list[PositiveInt] = Field(min_length=1)


class Block(BaseModel):
    model_config = ConfigDict(extra="forbid")
    block_id: str = Field(min_length=1)
    parts: list[Passage] = Field(min_length=1)

    def public(self):
        return {
            "block_id": self.block_id,
            "body_md": "\n".join(p.body_md for p in self.parts),
            "citations": sorted({c for p in self.parts for c in p.citations}),
        }


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    verdict: Literal["supplement", "temporal_supersede", "hard_conflict"]
    scope_compatible: bool
    reason: str


class Review(BaseModel):
    base_revision_id: PositiveInt
    review_note: str = ""


class Rollback(BaseModel):
    base_revision_id: PositiveInt | None = None


class ManualTopic(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=200)
    topic_key: str = Field(min_length=1, max_length=200)
    seed_query: str = Field(min_length=1, max_length=1000)


class WikiSource(BaseModel):
    chunk_id: int
    doc_public_id: str
    doc_title: str
    heading_path: str
    content: str
    loc_meta: dict
