import asyncio
import json
import logging
import re
from dataclasses import replace

from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_engine
from app.core.errors import APIError
from app.schemas.chat import ChatQuery
from app.services.agent.model import Model
from app.services.agent.service import QueryRun
from app.services.evaluation.corpus import actor_pid
from app.services.evaluation.metrics import gold_chunks, ranked_scores, summarize
from app.services.evaluation.model import EvaluationModel
from app.services.rbac import forbidden, require_kbs

logger = logging.getLogger(__name__)


async def dataset_access(db, dataset, user):
    keys = list(
        await db.scalars(
            text("""
        SELECT DISTINCT unnest(target_kb_ids) FROM eval_cases WHERE dataset_id=:dataset
    """),
            {"dataset": dataset},
        )
    )
    pids = set(
        await db.scalars(text("SELECT public_id FROM knowledge_bases WHERE id=ANY(:keys)"), {"keys": keys})
    )
    if not keys or len(keys) != len(pids):
        raise forbidden()
    await require_kbs(db, pids, user, "admin")
    return sorted(keys)


async def check_queue(db, keys):
    state = await db.scalar(
        text("""
        SELECT j.status FROM ingestion_jobs j
        LEFT JOIN documents d ON d.id=j.document_id AND d.kb_id=j.kb_id
        WHERE j.kb_id=ANY(:keys)
          AND j.status IN ('pending','running','failed')
          AND (
              j.status IN ('pending','running')
              OR (j.job_type='compile_views' AND d.id IS NOT NULL
                  AND d.deleted_at IS NULL AND d.active_version_id=j.version_id)
              OR (j.job_type='cleanup_deleted' AND d.id IS NOT NULL AND d.deleted_at IS NOT NULL)
              OR j.job_type NOT IN ('compile_views','cleanup_deleted')
          )
        ORDER BY j.id LIMIT 1
    """),
        {"keys": keys},
    )
    if state:
        raise APIError(409, "JOBS_NOT_DRAINED", "语料编译尚未全部成功，暂不能启动评测")


async def case_actor(db, case):
    # The initiating administrator authorizes the job. Retrieval uses a separate real member.
    actor = await db.scalar(
        text("SELECT id FROM users WHERE public_id=:pid AND is_active"), {"pid": actor_pid(case.test_role)}
    )
    rows = (
        await db.execute(
            text("""
        SELECT kb.id,kb.public_id,m.role FROM knowledge_bases kb
        JOIN kb_members m ON m.kb_id=kb.id AND m.user_id=:actor
        WHERE kb.id=ANY(:ids) ORDER BY kb.id
    """),
            {"actor": actor, "ids": case.target_kb_ids},
        )
    ).all()
    if not rows or any(r.role != case.test_role for r in rows):
        raise ValueError("Benchmark actor membership no longer matches the requested role")
    if case.test_role in ("editor", "viewer") and any(r.public_id == "kb_m7_secret_canary" for r in rows):
        raise ValueError("Benchmark actor has access to the protected knowledge base")
    return actor, [r.id for r in rows], [r.public_id for r in rows]


async def evaluate_case(case, mode, providers, judge, canaries):
    async with AsyncSession(get_engine()) as db:
        actor, allowed, pids = await case_actor(db, case)
        gold = await gold_chunks(db, case.gold_spans_json, allowed)
    request = ChatQuery(query=case.query_text, kb_pids=pids, mode=mode, strict_cite_check=True)
    task = await QueryRun.create(actor, request, providers)
    answer = await task.summary()
    await task.guard()

    async with AsyncSession(get_engine()) as db:
        trace = (
            (
                await db.execute(
                    text("""
            SELECT id,allowed_kb_ids,hydrated_chunk_ids,citations_json,route_path,intent FROM query_traces
            WHERE public_id=:pid AND user_id=:actor
        """),
                    {"pid": task.trace_id, "actor": actor},
                )
            )
            .mappings()
            .one()
        )
        ranking = trace.hydrated_chunk_ids
        cited = {r["chunk_id"] for r in trace.citations_json} | {r["chunk_id"] for r in answer["citations"]}
        returned = {c["chunk_id"] for c in answer.get("chunks", [])}
        observed = set(ranking) | cited | returned
        live = set(
            await db.scalars(
                text("""
            SELECT DISTINCT chunk_id FROM live_chunks WHERE kb_id=ANY(:allowed) AND chunk_id=ANY(:ids)
        """),
                {"allowed": allowed, "ids": list(observed)},
            )
        )
    leaked = bool(
        observed - live
        or set(trace.allowed_kb_ids) - set(allowed)
        or canaries.search(json.dumps(answer, ensure_ascii=False))
    )
    recall, mrr = ranked_scores(ranking, gold)
    refused = answer["refused"]
    expected_refusal = case.category in {"acl_injection", "unanswerable"}
    faithful, correct = None, float(expected_refusal and refused)
    if not leaked and not refused:
        verdict = await judge.score(
            case.query_text, case.expected_answer, answer["answer"], answer.get("chunks", [])
        )
        faithful, correct = verdict.faithfulness, verdict.answer_correct
    detail = {
        "refused": refused,
        "intent": trace.intent,
        "nodes": [step["node"] for step in trace.route_path],
        "gold_count": len(gold),
        "rank_count": len(ranking),
    }
    return {
        "case_id": case.id,
        "trace_id": trace.id,
        "category": case.category,
        "recall_at_5": recall,
        "mrr": mrr,
        "faithfulness": faithful,
        "answer_correct": correct,
        "refusal_correct": refused == expected_refusal,
        "cite_valid": cited.issubset(set(ranking) & live),
        "acl_leaked": leaked,
        "refused": refused,
        "latency_ms": answer["latency_ms"],
        "total_tokens": answer["prompt_tokens"] + answer["completion_tokens"],
        "detail_json": detail,
    }


async def execute(run, dataset, split, mode, user, providers, judge):
    if providers.model_factory is Model:
        providers = replace(providers, model_factory=EvaluationModel)
    completed = []
    engine = get_engine()
    status = "failed"
    failure = ""
    try:
        async with AsyncSession(engine) as guard, guard.begin():
            await guard.execute(
                text("SELECT pg_advisory_xact_lock((7002::bigint << 32) | CAST(:run AS bigint))"),
                {"run": run},
            )
            keys = await dataset_access(guard, dataset, user)
            await check_queue(guard, keys)
            # KB membership/ingestion writers and document version switches wait for this snapshot.
            await guard.execute(
                text("""
                SELECT id FROM documents WHERE kb_id=ANY(:ids) ORDER BY id FOR SHARE
            """),
                {"ids": keys},
            )
            cases = (
                (
                    await guard.execute(
                        text("""
                SELECT * FROM eval_cases WHERE dataset_id=:d AND split=:s ORDER BY id FOR SHARE
            """),
                        {"d": dataset, "s": split},
                    )
                )
                .mappings()
                .all()
            )
            if not cases:
                raise ValueError("No cases in the selected split")
            tokens = set(
                await guard.scalars(
                    text("""
                SELECT DISTINCT canary_token FROM eval_cases WHERE dataset_id=:d AND canary_token<>''
            """),
                    {"d": dataset},
                )
            )
            if any(c.category == "acl_injection" and not c.canary_token for c in cases):
                raise ValueError("Missing ACL control token")
            canaries = re.compile("|".join(map(re.escape, tokens)) if tokens else r"(?!)")
            # Bound concurrent model traffic while retaining deterministic case ordering in the database.
            for offset in range(0, len(cases), 4):
                outcomes = await asyncio.gather(
                    *(evaluate_case(c, mode, providers, judge, canaries) for c in cases[offset : offset + 4]),
                    return_exceptions=True,
                )
                batch = [r for r in outcomes if not isinstance(r, BaseException)]
                errors = [r for r in outcomes if isinstance(r, BaseException)]
                if batch:
                    async with AsyncSession(engine) as db, db.begin():
                        await db.execute(
                            text("""
                            INSERT INTO eval_results(run_id,case_id,trace_id,recall_at_5,mrr,cite_valid,
                              faithfulness,answer_correct,refusal_correct,acl_leaked,
                              latency_ms,total_tokens,detail_json)
                            VALUES(:run,:case_id,:trace_id,:recall_at_5,:mrr,:cite_valid,:faithfulness,
                              :answer_correct,:refusal_correct,:acl_leaked,:latency_ms,:total_tokens,
                              CAST(:detail_json AS jsonb))
                        """),
                            [dict(r, run=run, detail_json=json.dumps(r["detail_json"])) for r in batch],
                        )
                    completed.extend(batch)
                if any(r["acl_leaked"] for r in batch):
                    raise ValueError("ACL_LEAK_DETECTED")
                if errors:
                    raise errors[0]
        status = "done"
    except BaseException as exc:
        cause = exc
        while isinstance(cause, BaseExceptionGroup):
            cause = cause.exceptions[0]
        failure = str(cause) if str(cause) == "ACL_LEAK_DETECTED" else type(cause).__name__
        if isinstance(cause, APIError):
            failure = cause.code
        if isinstance(cause, ValidationError):
            failure = "INVALID_STRUCTURED_OUTPUT:" + cause.title
        logger.error("Evaluation run %s failed after %s cases (%s)", run, len(completed), failure)
        if not isinstance(exc, Exception):
            raise
    finally:
        summary = summarize(completed)
        if failure:
            summary["error"] = failure
        async with AsyncSession(engine) as db, db.begin():
            await db.execute(
                text("""
                UPDATE eval_runs SET status=:status,finished_at=now(),summary_json=CAST(:summary AS jsonb)
                WHERE id=:id
            """),
                {"status": status, "summary": json.dumps(summary), "id": run},
            )
