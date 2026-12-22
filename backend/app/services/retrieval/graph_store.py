from typing import Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class GraphStore(Protocol):
    async def subgraph(
        self, db: AsyncSession, allowed_kb_ids: list[int], seed_entity_ids: list[int], hops: int
    ) -> dict: ...


SUBGRAPH = text("""
    WITH RECURSIVE live_edges AS NOT MATERIALIZED (
        SELECT r.id,r.kb_id,r.src_entity_id AS src,r.dst_entity_id AS dst,r.rel_type
        FROM relations r
        JOIN knowledge_bases kb ON kb.id=r.kb_id AND kb.enable_graph
        JOIN entities a ON a.id=r.src_entity_id AND a.kb_id=r.kb_id
        JOIN entities b ON b.id=r.dst_entity_id AND b.kb_id=r.kb_id
        WHERE r.kb_id=ANY(:allowed_kb_ids) AND EXISTS (
            SELECT FROM relation_sources s JOIN live_chunks lc ON lc.chunk_id=s.chunk_id AND lc.kb_id=r.kb_id
            WHERE s.relation_id=r.id
        )
    ), walk(entity_id, path, edge_id, depth) AS (
        SELECT e.id, ARRAY[e.id], NULL::bigint, 0 FROM entities e
        WHERE e.id=ANY(:seeds) AND e.kb_id=ANY(:allowed_kb_ids)
        UNION ALL
        SELECT step.next_id, w.path || step.next_id, le.id, w.depth+1
        FROM walk w JOIN live_edges le ON w.entity_id IN (le.src,le.dst)
        CROSS JOIN LATERAL (SELECT CASE WHEN le.src=w.entity_id THEN le.dst ELSE le.src END AS next_id) step
        WHERE w.depth<:hops AND NOT step.next_id=ANY(w.path)
    ), selected AS (
        SELECT edge_id FROM walk WHERE depth>0 GROUP BY edge_id ORDER BY min(depth),edge_id LIMIT 60
    ), edges AS (
        SELECT le.*, ARRAY(SELECT DISTINCT s.chunk_id FROM relation_sources s
                           JOIN live_chunks lc ON lc.chunk_id=s.chunk_id AND lc.kb_id=le.kb_id
                           WHERE s.relation_id=le.id ORDER BY s.chunk_id) AS chunk_ids
        FROM selected JOIN live_edges le ON le.id=selected.edge_id
    ), node_ids AS (
        SELECT src AS id FROM edges UNION SELECT dst AS id FROM edges
    ), entity_chunks AS (
        SELECT DISTINCT e_id, chunk_id FROM (
            SELECT f.subject_entity_id AS e_id, s.chunk_id
            FROM node_ids n
            JOIN atomic_claims f ON f.subject_entity_id=n.id AND f.kb_id=ANY(:allowed_kb_ids)
            JOIN claim_sources s ON s.claim_id=f.id
            JOIN live_chunks lc ON lc.chunk_id=s.chunk_id AND lc.kb_id=f.kb_id
            UNION ALL
            SELECT r.src_entity_id AS e_id, s.chunk_id
            FROM node_ids n
            JOIN relations r ON r.src_entity_id=n.id AND r.kb_id=ANY(:allowed_kb_ids)
            JOIN relation_sources s ON s.relation_id=r.id
            JOIN live_chunks lc ON lc.chunk_id=s.chunk_id AND lc.kb_id=r.kb_id
            UNION ALL
            SELECT r.dst_entity_id AS e_id, s.chunk_id
            FROM node_ids n
            JOIN relations r ON r.dst_entity_id=n.id AND r.kb_id=ANY(:allowed_kb_ids)
            JOIN relation_sources s ON s.relation_id=r.id
            JOIN live_chunks lc ON lc.chunk_id=s.chunk_id AND lc.kb_id=r.kb_id
        ) u
    )
    SELECT
        COALESCE((SELECT jsonb_agg(to_jsonb(n) ORDER BY n.id) FROM (
            SELECT e.id,
              CASE
                WHEN EXISTS (
                  SELECT 1 FROM entity_chunks ec JOIN chunks c ON c.id=ec.chunk_id AND c.kb_id=e.kb_id
                  WHERE ec.e_id=e.id AND strpos(lower(c.content),lower(e.canonical_name))>0
                ) THEN e.canonical_name
                ELSE COALESCE(
                  (SELECT alias FROM unnest(e.aliases) alias
                   WHERE EXISTS (
                     SELECT 1 FROM entity_chunks ec JOIN chunks c ON c.id=ec.chunk_id AND c.kb_id=e.kb_id
                     WHERE ec.e_id=e.id AND strpos(lower(c.content),lower(alias))>0
                   )
                   ORDER BY alias LIMIT 1),
                  e.canonical_name
                )
              END AS canonical_name,
              e.entity_type,p.public_id AS wiki_public_id
            FROM entities e LEFT JOIN wiki_pages p ON p.kb_id=e.kb_id AND p.linked_entity_id=e.id
                AND p.page_type='entity'
                AND EXISTS (SELECT FROM knowledge_bases kb WHERE kb.id=e.kb_id AND kb.enable_wiki)
                AND EXISTS (SELECT FROM wiki_citations wc JOIN live_chunks lc
                            ON lc.chunk_id=wc.chunk_id AND lc.kb_id=e.kb_id
                            WHERE wc.revision_id=p.current_revision_id)
            WHERE e.kb_id=ANY(:allowed_kb_ids) AND e.id IN (SELECT id FROM node_ids)
        ) n),'[]'::jsonb) AS nodes,
        COALESCE((SELECT jsonb_agg(to_jsonb(e)-'kb_id' ORDER BY e.id) FROM edges e),'[]'::jsonb) AS edges
""")


class PostgresGraphStore:
    async def subgraph(
        self, db: AsyncSession, allowed_kb_ids: list[int], seed_entity_ids: list[int], hops: int = 2
    ) -> dict:
        if hops not in (1, 2):
            raise ValueError("hops must be 1 or 2")
        row = (
            (
                await db.execute(
                    SUBGRAPH, {"allowed_kb_ids": allowed_kb_ids, "seeds": seed_entity_ids, "hops": hops}
                )
            )
            .mappings()
            .one()
        )
        return dict(row)
