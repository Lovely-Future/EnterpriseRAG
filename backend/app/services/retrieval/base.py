"""Shared result types for chunk-level retrieval."""

from dataclasses import dataclass
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True)
class RankedChunk:
    chunk_id: int
    score: float


@dataclass(frozen=True)
class Evidence:
    chunk_id: int
    kb_id: int
    doc_public_id: str
    doc_title: str
    heading_path: str
    content: str
    loc_meta: dict
    score: float


class VectorStore(Protocol):
    async def search(
        self, db: AsyncSession, allowed_kb_ids: list[int], vector: list[float], limit: int
    ) -> list[RankedChunk]: ...
