from dataclasses import dataclass

from sqlalchemy import text

from app.core.errors import APIError
from app.services.ingestion import Embedder
from app.services.retrieval.base import RankedChunk
from app.services.retrieval.graph_store import PostgresGraphStore
from app.services.retrieval.hybrid import (
    Reranker,
    authorized_snapshot,
    hydrate,
    lexical_search,
    reciprocal_rank_fusion,
)
from app.services.retrieval.vector_store import PostgresVectorStore
from app.services.retrieval.wiki_retriever import wiki_evidence

CONFLICT_HINT = "当前证据涉及待审批的声明差异。请逐一核对原文中的适用条件和生效日期。"


async def capabilities(user_id, pids):
    async with authorized_snapshot(user_id, set(pids)) as (db, versions):
        rows = await db.execute(
            text("""
            SELECT id,enable_graph,enable_wiki FROM knowledge_bases WHERE id=ANY(:allowed) ORDER BY id
        """),
            {"allowed": list(versions)},
        )
        return {r.id: {"graph": r.enable_graph, "wiki": r.enable_wiki} for r in rows}


async def current(user_id, pids, evidence):
    async with authorized_snapshot(user_id, set(pids)) as (db, versions):
        fresh = await hydrate(db, list(versions), [RankedChunk(h.chunk_id, h.score) for h in evidence])
    if fresh != list(evidence):
        raise APIError(409, "EVIDENCE_CHANGED", "来源已发生变化，请重新提问")


async def graph_lane(db, allowed, query, starting):
    seeds = list(
        await db.scalars(
            text("""
        WITH deg AS (
            SELECT entity, count(*) AS d FROM (
                SELECT r.src_entity_id AS entity FROM relations r
                WHERE r.kb_id=ANY(:allowed)
                UNION ALL
                SELECT r.dst_entity_id AS entity FROM relations r
                WHERE r.kb_id=ANY(:allowed)
            ) x GROUP BY entity
        )
        SELECT e.id FROM entities e
        LEFT JOIN deg ON deg.entity=e.id
        WHERE e.kb_id=ANY(:allowed) AND (
            strpos(lower(:q),lower(e.canonical_name))>0 OR
            EXISTS(SELECT FROM unnest(e.aliases) a WHERE strpos(lower(:q),lower(a))>0) OR
            EXISTS(SELECT FROM relations r JOIN relation_sources rs ON rs.relation_id=r.id
                   JOIN live_chunks lc ON lc.chunk_id=rs.chunk_id AND lc.kb_id=r.kb_id
                   WHERE r.kb_id=e.kb_id AND e.id IN(r.src_entity_id,r.dst_entity_id)
                   AND rs.chunk_id=ANY(:seeds)))
        ORDER BY
            (strpos(lower(:q),lower(e.canonical_name))>0) DESC,
            (COALESCE(deg.d, 0) <= 20) DESC,
            length(e.canonical_name) DESC,
            e.id
        LIMIT 8
    """),
            {"allowed": allowed, "q": query, "seeds": starting},
        )
    )
    if not seeds:
        return []
    seed_set = set(seeds)
    graph = await PostgresGraphStore().subgraph(db, allowed, seeds, 2)
    scores: dict[int, int] = {}
    for edge in graph["edges"]:
        weight = 2 if (edge["src"] in seed_set or edge["dst"] in seed_set) else 1
        for cid in edge["chunk_ids"]:
            scores[cid] = scores.get(cid, 0) + weight
    ranked = sorted(scores, key=lambda cid: (-scores[cid], cid))[:16]
    return [RankedChunk(i, 0) for i in ranked]


async def conflict_hint(user_id, pids, evidence):
    if not evidence:
        return []
    async with authorized_snapshot(user_id, set(pids)) as (db, versions):
        attributes = await db.scalars(
            text("""
            SELECT DISTINCT left(c.attribute,64) AS attribute FROM wiki_proposals p JOIN knowledge_bases kb
              ON kb.id=p.kb_id AND kb.enable_wiki
              JOIN atomic_claims c ON c.kb_id=p.kb_id AND c.id=ANY(p.conflict_claim_ids)
              WHERE p.kb_id=ANY(:allowed) AND p.status='pending'
              AND EXISTS(SELECT FROM claim_sources s JOIN live_chunks lc ON lc.chunk_id=s.chunk_id
                         AND lc.kb_id=p.kb_id WHERE s.claim_id=c.id
                         AND s.chunk_id=ANY(:ids))
              AND NOT EXISTS(SELECT FROM unnest(p.conflict_claim_ids) cid WHERE NOT EXISTS(
                  SELECT FROM claim_sources s JOIN live_chunks lc
                  ON lc.chunk_id=s.chunk_id AND lc.kb_id=p.kb_id
                  WHERE s.claim_id=cid))
              ORDER BY attribute LIMIT 3
        """),
            {"allowed": list(versions), "ids": [h.chunk_id for h in evidence]},
        )
    return [f"{attr}：{CONFLICT_HINT}" for attr in attributes]


@dataclass
class Retrieval:
    embed: Embedder
    rerank: Reranker

    async def search(self, user_id, pids, query, mode, deep):
        caps = await capabilities(user_id, pids)
        (vector,) = await self.embed([query])
        sources = ["vector"]
        async with authorized_snapshot(user_id, set(pids)) as (db, versions):
            allowed = list(versions)
            vector_hits = await PostgresVectorStore().search(
                db, allowed, vector, 5 if mode == "naive" else 20
            )
            if mode == "naive":
                return await hydrate(db, allowed, vector_hits), sources, caps
            sources.append("fts")
            lanes = [vector_hits, await lexical_search(db, versions, query, 20)]
            graph_ids = [k for k in allowed if caps[k]["graph"]]
            if deep and graph_ids:
                sources.append("graph")
                initial = reciprocal_rank_fusion(*lanes)[:5]
                lanes.append(await graph_lane(db, graph_ids, query, [h.chunk_id for h in initial]))
        if deep and any(c["wiki"] for c in caps.values()):
            sources.append("wiki")
            wiki = await wiki_evidence(user_id=user_id, kb_pids=pids, query=query, vector=vector, top_k=10)
            lanes.append([RankedChunk(h.chunk_id, h.score) for h in wiki])
        async with authorized_snapshot(user_id, set(pids)) as (db, versions):
            pool = await hydrate(db, list(versions), reciprocal_rank_fusion(*lanes)[:30])
        if not pool:
            return [], sources, caps
        ranking = await self.rerank(query, [h.content for h in pool], min(5, len(pool)))
        async with authorized_snapshot(user_id, set(pids)) as (db, versions):
            hits = await hydrate(
                db, list(versions), [RankedChunk(pool[i].chunk_id, score) for i, score in ranking]
            )
        return hits, sources, caps
