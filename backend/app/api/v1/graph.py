from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel, ValidationInfo, field_validator
from sqlalchemy import text

from app.core.db import DB
from app.core.errors import APIError
from app.core.security import Actor
from app.schemas.extraction import EntityType
from app.services.compiler.extractor import normalize_type
from app.services.rbac import require_kb
from app.services.retrieval.graph_store import PostgresGraphStore

router = APIRouter(tags=["graph"])


class Node(BaseModel):
    id: int
    canonical_name: str
    entity_type: EntityType
    wiki_public_id: str | None

    @field_validator("entity_type", mode="before")
    @classmethod
    def legacy_type(cls, value, info: ValidationInfo):
        # Older knowledge bases can still contain labels written before the enum was introduced.
        return normalize_type(value, info.data.get("canonical_name", "")) if isinstance(value, str) else value


class Edge(BaseModel):
    id: int
    src: int
    dst: int
    rel_type: str
    chunk_ids: list[int]


class Subgraph(BaseModel):
    nodes: list[Node]
    edges: list[Edge]


class OverviewNode(Node):
    degree: int
    aliases: list[str]


class GraphOverview(BaseModel):
    nodes: list[OverviewNode]
    edges: list[Edge]


@router.get("/kbs/{kb_pid}/graph/overview", response_model=GraphOverview)
async def graph_overview(kb_pid: str, db: DB, user: Actor, limit: Annotated[int, Query(ge=1, le=120)] = 80):
    kb, _ = await require_kb(db, kb_pid, user.id, "viewer")
    if not kb.enable_graph:
        raise APIError(404, "NOT_FOUND", "该知识库未启用图谱")
    return (
        (
            await db.execute(
                text("""
        WITH live_edges AS (
            SELECT r.id,r.src_entity_id AS src,r.dst_entity_id AS dst,r.rel_type,
                   array_agg(DISTINCT s.chunk_id ORDER BY s.chunk_id) AS chunk_ids
            FROM relations r JOIN entities a ON a.id=r.src_entity_id AND a.kb_id=r.kb_id
            JOIN entities b ON b.id=r.dst_entity_id AND b.kb_id=r.kb_id
            JOIN relation_sources s ON s.relation_id=r.id
            JOIN live_chunks l ON l.chunk_id=s.chunk_id AND l.kb_id=r.kb_id
            WHERE r.kb_id=ANY(:allowed) AND a.id<>b.id GROUP BY r.id
        ), ranked AS (
            SELECT entity,count(*) AS degree FROM (
              SELECT src AS entity FROM live_edges UNION ALL SELECT dst FROM live_edges
            ) ends GROUP BY entity ORDER BY degree DESC,entity LIMIT :limit
        ), edges AS (
            SELECT r.* FROM live_edges r JOIN ranked a ON r.src=a.entity JOIN ranked b ON r.dst=b.entity
        ), entity_chunks AS (
            SELECT DISTINCT e_id, chunk_id FROM (
                SELECT f.subject_entity_id AS e_id, s.chunk_id
                FROM ranked t
                JOIN atomic_claims f ON f.subject_entity_id=t.entity AND f.kb_id=ANY(:allowed)
                JOIN claim_sources s ON s.claim_id=f.id
                JOIN live_chunks l ON l.chunk_id=s.chunk_id AND l.kb_id=f.kb_id
                UNION ALL
                SELECT r.src AS e_id, cid AS chunk_id
                FROM live_edges r JOIN ranked t ON t.entity=r.src, unnest(r.chunk_ids) AS cid
                UNION ALL
                SELECT r.dst AS e_id, cid AS chunk_id
                FROM live_edges r JOIN ranked t ON t.entity=r.dst, unnest(r.chunk_ids) AS cid
            ) u
        ), live_names AS (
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
              END AS display_name,
              ARRAY(
                SELECT alias FROM unnest(e.aliases) alias
                WHERE EXISTS (
                  SELECT 1 FROM entity_chunks ec JOIN chunks c ON c.id=ec.chunk_id AND c.kb_id=e.kb_id
                  WHERE ec.e_id=e.id AND strpos(lower(c.content),lower(alias))>0
                )
                ORDER BY alias
              ) AS live_aliases
            FROM ranked t JOIN entities e ON e.id=t.entity
            WHERE e.kb_id=ANY(:allowed)
        ), nodes AS (
            SELECT e.id,ln.display_name AS canonical_name,e.entity_type,t.degree,
              p.public_id AS wiki_public_id,
              ARRAY(SELECT a FROM unnest(ln.live_aliases) a WHERE lower(a)<>lower(ln.display_name)) AS aliases
            FROM ranked t JOIN entities e ON e.id=t.entity JOIN live_names ln ON ln.id=e.id
            LEFT JOIN wiki_pages p ON :wiki AND p.kb_id=e.kb_id AND p.linked_entity_id=e.id
              AND p.page_type='entity' AND EXISTS (
                SELECT FROM wiki_citations c JOIN live_chunks l ON l.chunk_id=c.chunk_id AND l.kb_id=e.kb_id
                WHERE c.revision_id=p.current_revision_id)
            WHERE e.kb_id=ANY(:allowed) AND e.id IN (SELECT src FROM edges UNION SELECT dst FROM edges)
        )
        SELECT COALESCE((SELECT jsonb_agg(to_jsonb(n) ORDER BY degree DESC,id) FROM nodes n),'[]') AS nodes,
               COALESCE((SELECT jsonb_agg(to_jsonb(e) ORDER BY id) FROM edges e),'[]') AS edges
    """),
                {"allowed": [kb.id], "wiki": kb.enable_wiki, "limit": limit},
            )
        )
        .mappings()
        .one()
    )


@router.get("/kbs/{kb_pid}/graph/subgraph", response_model=Subgraph)
async def subgraph(
    kb_pid: str, entity_id: int, db: DB, user: Actor, hops: Annotated[int, Query(ge=1, le=2)] = 2
):
    kb, _ = await require_kb(db, kb_pid, user.id, "viewer")
    return await PostgresGraphStore().subgraph(db, [kb.id], [entity_id], hops)
