"""Retrieve live source chunks for an authenticated user's selected knowledge bases."""

import re
from collections import defaultdict
from collections.abc import Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from typing import Literal

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_engine
from app.core.embeddings import embed_texts
from app.core.errors import APIError
from app.models.content import KnowledgeBase, Member, User
from app.services.ingestion import Embedder
from app.services.rbac import LEVEL, forbidden
from app.services.retrieval.base import Evidence, RankedChunk, VectorStore
from app.services.retrieval.rerank import rerank_texts
from app.services.retrieval.vector_store import PostgresVectorStore
from app.services.tokenizer import segment

STOP_WORDS = frozenset("我 我们 请 请问 问 一下 的 了 吗 呢 啊 是 有 在 怎么 如何 这个 那个 什么".split())
Reranker = Callable[[str, list[str], int], Awaitable[list[tuple[int, float]]]]

LEXICAL_SQL = text("""
    SELECT c.id AS chunk_id, ts_rank_cd(c.tsv, q) AS score
    FROM chunks c CROSS JOIN to_tsquery('simple', :or_query) AS q
    WHERE c.kb_id = ANY(:allowed_kb_ids) AND c.tsv @@ q
      AND EXISTS (SELECT 1 FROM live_chunks lc WHERE lc.chunk_id = c.id
                  AND lc.kb_id = c.kb_id AND lc.document_id = c.document_id)
    ORDER BY score DESC, c.id LIMIT :limit
""")

HYDRATE_SQL = text("""
    SELECT DISTINCT ON (c.id) c.id AS chunk_id, c.kb_id, lc.doc_public_id, lc.doc_title,
        lc.heading_path, lc.loc_meta, c.content
    FROM chunks c JOIN live_chunks lc ON lc.chunk_id = c.id
        AND lc.kb_id = c.kb_id AND lc.document_id = c.document_id
    WHERE c.kb_id = ANY(:allowed_kb_ids) AND c.id = ANY(:ids)
    ORDER BY c.id, lc.seq_no
""")


@asynccontextmanager
async def authorized_snapshot(user_id: int, kb_pids: set[str]):
    # Membership and live_chunks must describe the same snapshot. Release it before model I/O.
    async with AsyncSession(get_engine()) as db, db.begin():
        await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        rows = (
            await db.execute(
                select(KnowledgeBase.id, KnowledgeBase.dict_version)
                .join(Member, Member.kb_id == KnowledgeBase.id)
                .join(User, User.id == Member.user_id)
                .where(
                    User.id == user_id,
                    User.is_active,
                    Member.role.in_(LEVEL),
                    KnowledgeBase.public_id.in_(kb_pids),
                )
            )
        ).all()
        if not kb_pids or len(rows) != len(kb_pids):
            raise forbidden()
        yield db, dict(rows)


def or_query(query: str, version: str) -> str:
    terms = (term for word in segment(query, version) for term in re.findall(r"[^\W_]+", word))
    return " | ".join(dict.fromkeys(term for term in terms if term not in STOP_WORDS))


async def lexical_search(db, versions, query, limit):
    by_version = defaultdict(list)
    for kb_id, version in versions.items():
        by_version[version].append(kb_id)
    hits = []
    for version, kb_ids in by_version.items():
        expression = or_query(query, version)
        if expression:
            rows = await db.execute(
                LEXICAL_SQL, {"or_query": expression, "allowed_kb_ids": kb_ids, "limit": limit}
            )
            hits.extend(RankedChunk(row.chunk_id, row.score) for row in rows)
    return sorted(hits, key=lambda hit: (-hit.score, hit.chunk_id))[:limit]


def reciprocal_rank_fusion(*rankings: list[RankedChunk]) -> list[RankedChunk]:
    scores = defaultdict(float)
    for ranking in rankings:
        for rank, hit in enumerate(ranking, start=1):
            scores[hit.chunk_id] += 1 / (60 + rank)
    return sorted((RankedChunk(i, s) for i, s in scores.items()), key=lambda hit: (-hit.score, hit.chunk_id))


async def hydrate(db, kb_ids, ranking):
    if not ranking:
        return []
    rows = (
        await db.execute(HYDRATE_SQL, {"ids": [h.chunk_id for h in ranking], "allowed_kb_ids": kb_ids})
    ).mappings()
    metadata = {r["chunk_id"]: r for r in rows}
    return [Evidence(**metadata[h.chunk_id], score=h.score) for h in ranking if h.chunk_id in metadata]


async def retrieve(
    *,
    user_id: int,
    kb_pids: Sequence[str],
    query: str,
    mode: Literal["naive", "hybrid"],
    top_k: int = 5,
    embed: Embedder = embed_texts,
    rerank: Reranker = rerank_texts,
    vector_store: VectorStore | None = None,
) -> list[Evidence]:
    if top_k < 1 or not query.strip() or mode not in ("naive", "hybrid"):
        raise APIError(422, "VALIDATION_ERROR", "请提供检索问题、有效模式和正数 top_k")
    requested = set(kb_pids)
    async with authorized_snapshot(user_id, requested):
        pass
    (vector,) = await embed([query])
    limit = top_k if mode == "naive" else max(20, top_k)
    async with authorized_snapshot(user_id, requested) as (db, versions):
        kb_ids = list(versions)
        store = vector_store if vector_store is not None else PostgresVectorStore()
        ranking = await store.search(db, kb_ids, vector, limit)
        if mode == "naive":
            return await hydrate(db, kb_ids, ranking)
        lexical = await lexical_search(db, versions, query, limit)
        candidates = await hydrate(db, kb_ids, reciprocal_rank_fusion(ranking, lexical)[:limit])
    if not candidates:
        return []
    results = await rerank(query, [c.content for c in candidates], min(top_k, len(candidates)))
    ordered = [RankedChunk(candidates[index].chunk_id, score) for index, score in results]
    async with authorized_snapshot(user_id, requested) as (db, versions):
        return await hydrate(db, list(versions), ordered)
