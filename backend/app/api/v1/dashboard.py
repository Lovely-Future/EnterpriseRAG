from datetime import datetime

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import text

from app.core.db import DB
from app.core.security import Actor
from app.schemas.chat import Mode
from app.services.retrieval.wiki_retriever import VISIBLE_REVISION

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


class Assets(BaseModel):
    knowledge_bases: int
    documents: int
    live_chunks: int
    entities: int
    relations: int
    wiki_pages: int
    pending_proposals: int


class Pipeline(BaseModel):
    parsed: int
    queued: int
    compiling: int
    compiled: int
    failed: int
    graph_enabled: int
    wiki_enabled: int
    queryable_documents: int
    parse_status_counts: dict[str, int]
    compile_status_counts: dict[str, int]


class RecentDocument(BaseModel):
    public_id: str
    kb_public_id: str
    kb_name: str
    title: str
    file_ext: str
    parse_status: str
    compile_status: str | None
    updated_at: datetime


class EvaluationSnapshot(BaseModel):
    mode: Mode
    recall_at_5: float | None
    mrr: float | None
    faithfulness: float | None
    refusal_accuracy: float | None
    acl_leak_rate: float | None
    acl_cases: int | None = None
    p95_latency_ms: float | None


class StageTelemetry(BaseModel):
    node: str
    runs: int
    pass_rate: float


class ModeTelemetry(BaseModel):
    mode: str
    runs: int
    avg_latency_ms: float | None
    p95_latency_ms: float | None
    answer_rate: float


class IntentStat(BaseModel):
    intent: str
    count: int


class RecentTrace(BaseModel):
    public_id: str
    mode: str
    query_text: str
    intent: str | None
    refused: bool
    latency_ms: int
    citation_count: int
    created_at: datetime


class Telemetry(BaseModel):
    total_queries: int
    answered_queries: int
    refused_queries: int
    avg_latency_ms: float | None
    p95_latency_ms: float | None
    total_tokens: int
    latency_series: list[int]
    token_series: list[int]
    stages: list[StageTelemetry]
    mode_stats: list[ModeTelemetry]
    intents: list[IntentStat]
    recent_traces: list[RecentTrace]


class DashboardOverview(BaseModel):
    assets: Assets
    pipeline: Pipeline
    recent_documents: list[RecentDocument]
    evaluations: list[EvaluationSnapshot]
    latest_acl_alert: bool = False
    review_kb_public_id: str | None
    telemetry: Telemetry


# One MVCC snapshot keeps membership, live evidence and telemetry counts consistent across the response.
OVERVIEW = text(f"""
    WITH allowed AS (
        SELECT k.id,k.public_id,k.name,k.enable_wiki,k.enable_graph,m.role
        FROM kb_members m JOIN knowledge_bases k ON k.id=m.kb_id WHERE m.user_id=:user
    ), docs AS (
        SELECT d.public_id,k.public_id AS kb_public_id,k.name AS kb_name,d.title,d.file_ext,
               COALESCE(v.parse_status,d.status) AS parse_status,v.compile_status,d.updated_at,d.id
        FROM allowed k JOIN documents d ON d.kb_id=k.id AND d.deleted_at IS NULL
        LEFT JOIN document_versions v ON v.id=d.active_version_id AND v.document_id=d.id
    ), live AS (
        SELECT DISTINCT chunk_id,kb_id,document_id FROM live_chunks
        WHERE kb_id=ANY(ARRAY(SELECT id FROM allowed))
    ), edges AS (
        SELECT r.id,r.src_entity_id,r.dst_entity_id FROM relations r JOIN allowed k ON k.id=r.kb_id
        WHERE k.enable_graph AND EXISTS (
            SELECT FROM relation_sources s JOIN live l ON l.chunk_id=s.chunk_id AND l.kb_id=r.kb_id
            WHERE s.relation_id=r.id)
    ), claims AS (
        SELECT c.id,c.subject_entity_id,c.kb_id FROM atomic_claims c
        JOIN allowed k ON k.id=c.kb_id WHERE c.status IN ('active','conflicted') AND EXISTS (
            SELECT FROM claim_sources s JOIN live l ON l.chunk_id=s.chunk_id AND l.kb_id=c.kb_id
            WHERE s.claim_id=c.id)
    ), pages AS (
        SELECT p.id,p.kb_id,p.current_revision_id FROM wiki_pages p
        JOIN allowed k ON k.id=p.kb_id AND k.enable_wiki JOIN wiki_revisions r ON r.id=p.current_revision_id
        WHERE {VISIBLE_REVISION}
    ), pending AS (
        SELECT q.id,q.kb_id FROM wiki_proposals q JOIN pages p
          ON p.id=q.wiki_page_id AND p.kb_id=q.kb_id AND p.current_revision_id=q.base_revision_id
        WHERE q.status='pending' AND cardinality(q.conflict_claim_ids)>0 AND NOT EXISTS (
          SELECT FROM unnest(q.conflict_claim_ids) x(id) WHERE NOT EXISTS (
            SELECT FROM claims c WHERE c.id=x.id AND c.kb_id=q.kb_id))
    ), visible_eval AS (
        SELECT e.id,e.dataset_id,e.split,e.mode,e.status,e.summary_json,e.finished_at
        FROM eval_runs e
        WHERE EXISTS (SELECT FROM eval_cases c WHERE c.dataset_id=e.dataset_id)
          AND NOT EXISTS (SELECT FROM eval_cases c CROSS JOIN LATERAL unnest(c.target_kb_ids) target(id)
            WHERE c.dataset_id=e.dataset_id AND NOT EXISTS
              (SELECT FROM allowed k WHERE k.id=target.id AND k.role IN ('owner','admin')))
    ), latest AS (
        SELECT DISTINCT ON (e.dataset_id,e.split,e.mode) e.dataset_id,e.split,e.mode,e.summary_json,
               e.finished_at,e.id
        FROM visible_eval e WHERE e.status='done'
        ORDER BY e.dataset_id,e.split,e.mode,e.finished_at DESC,e.id DESC
    ), cohort AS (
        SELECT dataset_id,split,max(finished_at) AS max_finished_at,max(id) AS max_id
        FROM latest GROUP BY dataset_id,split HAVING count(*)=4
        ORDER BY max(finished_at) DESC,max(id) DESC LIMIT 1
    ), traces AS (
        SELECT t.id,t.public_id,t.mode,t.query_text,t.intent,t.route_path,t.citations_json,
               t.refused,t.latency_ms,t.prompt_tokens,t.completion_tokens,t.created_at
        FROM query_traces t
        WHERE (
            (t.user_id = :user AND t.allowed_kb_ids <@ ARRAY(SELECT id FROM allowed))
            OR (
                cardinality(t.allowed_kb_ids) > 0
                AND t.allowed_kb_ids <@ ARRAY(SELECT id FROM allowed WHERE role IN ('owner', 'admin'))
            )
        )
    ), trace_nodes AS (
        SELECT t.id AS trace_id, elem->>'node' AS node, t.refused
        FROM traces t, LATERAL jsonb_array_elements(COALESCE(t.route_path, '[]'::jsonb)) elem
    ), stage_agg AS (
        SELECT n.node,
               count(DISTINCT n.trace_id) AS runs,
               CASE WHEN count(DISTINCT n.trace_id)=0 THEN 0
                    ELSE round(
                        100.0 * count(DISTINCT n.trace_id) FILTER (WHERE NOT n.refused)
                        / count(DISTINCT n.trace_id), 1
                    )
               END AS pass_rate
        FROM trace_nodes n
        WHERE n.node IN ('pre_acl','route','retrieve','grade','generate','cite_check')
        GROUP BY n.node
    ), recent_series AS (
        SELECT latency_ms, COALESCE(prompt_tokens,0)+COALESCE(completion_tokens,0) AS total_tok, id
        FROM traces ORDER BY id DESC LIMIT 24
    )
    SELECT jsonb_build_object(
        'knowledge_bases',(SELECT count(*) FROM allowed),'documents',(SELECT count(*) FROM docs),
        'live_chunks',(SELECT count(*) FROM live),'relations',(SELECT count(*) FROM edges),
        'entities',(SELECT count(*) FROM (SELECT src_entity_id FROM edges UNION SELECT dst_entity_id
          FROM edges
          UNION SELECT subject_entity_id FROM claims) ent),
        'wiki_pages',(SELECT count(*) FROM pages),
        'pending_proposals',(SELECT count(*) FROM pending)
    ) AS assets,
    (SELECT k.public_id FROM allowed k JOIN pending p ON p.kb_id=k.id
     ORDER BY (k.role='viewer'),p.id DESC LIMIT 1) AS review_kb_public_id,
    (SELECT jsonb_build_object(
        'parsed',count(*) FILTER (WHERE parse_status='done'),
        'queued',count(*) FILTER (WHERE compile_status='pending'),
        'compiling',count(*) FILTER (WHERE compile_status='running'),
        'compiled',count(*) FILTER (WHERE compile_status='done'),
        'failed',count(*) FILTER (WHERE parse_status='failed' OR compile_status='failed'),
        'queryable_documents',(SELECT count(DISTINCT document_id) FROM live),
        'parse_status_counts',(SELECT COALESCE(jsonb_object_agg(parse_status,n),'{{}}'::jsonb) FROM
          (SELECT parse_status,count(*) n FROM docs GROUP BY parse_status) d),
        'compile_status_counts',(SELECT COALESCE(jsonb_object_agg(compile_status,n),'{{}}'::jsonb) FROM
          (SELECT compile_status,count(*) n FROM docs WHERE compile_status IS NOT NULL
           GROUP BY compile_status) d),
        'graph_enabled',(SELECT count(*) FROM allowed WHERE enable_graph),
        'wiki_enabled',(SELECT count(*) FROM allowed WHERE enable_wiki)) FROM docs) AS pipeline,
    COALESCE((SELECT jsonb_agg(to_jsonb(d)-'id' ORDER BY d.updated_at DESC,d.id DESC)
        FROM (SELECT * FROM docs ORDER BY updated_at DESC,id DESC LIMIT 6) d),'[]') AS recent_documents,
    COALESCE((SELECT jsonb_agg(jsonb_build_object('mode',mode,'recall_at_5',summary_json->'recall_at_5',
        'mrr',summary_json->'mrr','faithfulness',summary_json->'faithfulness',
        'refusal_accuracy',summary_json->'refusal_correct','acl_leak_rate',summary_json->'acl_leak_rate',
        'acl_cases',summary_json->'acl_cases',
        'p95_latency_ms',summary_json->'p95_latency_ms') ORDER BY mode)
        FROM latest JOIN cohort USING(dataset_id,split)),'[]') AS evaluations,
    EXISTS (
        SELECT FROM visible_eval e
        WHERE e.status='failed' AND e.summary_json->>'error'='ACL_LEAK_DETECTED'
          AND NOT EXISTS (
              SELECT FROM visible_eval ok
              WHERE ok.dataset_id=e.dataset_id AND ok.split=e.split AND ok.mode=e.mode
                AND ok.status='done'
                AND COALESCE((ok.summary_json->>'acl_leak_rate')::double precision, 0) = 0
                AND (
                    COALESCE(ok.finished_at, '-infinity'::timestamptz) >
                        COALESCE(e.finished_at, '-infinity'::timestamptz)
                    OR (
                        ok.finished_at IS NOT DISTINCT FROM e.finished_at
                        AND ok.id > e.id
                    )
                )
          )
    ) AS latest_acl_alert,
    jsonb_build_object(
        'total_queries',(SELECT count(*) FROM traces),
        'answered_queries',(SELECT count(*) FROM traces WHERE NOT refused),
        'refused_queries',(SELECT count(*) FROM traces WHERE refused),
        'avg_latency_ms',(SELECT round(avg(latency_ms)::numeric, 1) FROM traces),
        'p95_latency_ms',(SELECT round(
            (percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms))::numeric, 1
        ) FROM traces),
        'total_tokens',(SELECT COALESCE(
            sum(COALESCE(prompt_tokens,0)+COALESCE(completion_tokens,0)), 0
        ) FROM traces),
        'latency_series',COALESCE(
            (SELECT jsonb_agg(latency_ms ORDER BY id ASC) FROM recent_series), '[]'::jsonb
        ),
        'token_series',COALESCE(
            (SELECT jsonb_agg(total_tok ORDER BY id ASC) FROM recent_series), '[]'::jsonb
        ),
        'stages',COALESCE((SELECT jsonb_agg(
            jsonb_build_object('node',node,'runs',runs,'pass_rate',pass_rate)
            ORDER BY array_position(
                ARRAY['pre_acl','route','retrieve','grade','generate','cite_check'], node
            )
        ) FROM stage_agg),'[]'::jsonb),
        'mode_stats',COALESCE((SELECT jsonb_agg(jsonb_build_object(
            'mode',mode,'runs',runs,'avg_latency_ms',avg_ms,'p95_latency_ms',p95_ms,'answer_rate',ans_rate)
            ORDER BY array_position(ARRAY['naive','hybrid','hybrid_wiki_graph','agentic'], mode))
            FROM (
                SELECT mode, count(*) AS runs,
                       round(avg(latency_ms)::numeric, 1) AS avg_ms,
                       round(
                           (percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms))::numeric, 1
                       ) AS p95_ms,
                       round(100.0 * count(*) FILTER (WHERE NOT refused) / count(*), 1) AS ans_rate
                FROM traces GROUP BY mode
            ) ms),'[]'::jsonb),
        'intents',COALESCE((SELECT jsonb_agg(
            jsonb_build_object('intent',intent,'count',cnt) ORDER BY cnt DESC
        )
            FROM (
                SELECT COALESCE(NULLIF(intent,''), 'general') AS intent, count(*) AS cnt
                FROM traces GROUP BY 1 ORDER BY 2 DESC LIMIT 5
            ) it),'[]'::jsonb),
        'recent_traces',COALESCE((SELECT jsonb_agg(jsonb_build_object(
            'public_id',public_id,'mode',mode,'query_text',query_text,'intent',intent,
            'refused',refused,'latency_ms',latency_ms,
            'citation_count',jsonb_array_length(COALESCE(citations_json,'[]'::jsonb)),
            'created_at',created_at) ORDER BY id DESC)
            FROM (SELECT * FROM traces ORDER BY id DESC LIMIT 6) rt),'[]'::jsonb)
    ) AS telemetry
""")


@router.get("/overview", response_model=DashboardOverview)
async def overview(db: DB, user: Actor):
    return (await db.execute(OVERVIEW, {"user": user.id})).mappings().one()
