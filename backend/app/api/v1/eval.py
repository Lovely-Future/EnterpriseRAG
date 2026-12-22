from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.core.db import DB
from app.core.errors import APIError
from app.core.security import Actor
from app.models.content import public_id
from app.schemas.chat import Mode
from app.services.agent.service import Providers, get_providers
from app.services.evaluation.judge import Judge
from app.services.evaluation.runner import check_queue, dataset_access, execute
from app.services.rbac import forbidden, require_kbs

router = APIRouter(prefix="/eval/runs", tags=["evaluation"])


class StartRun(BaseModel):
    dataset_pid: str = Field(min_length=1)
    split: Literal["dev", "test"]
    mode: Mode


class RunSummary(StartRun):
    public_id: str
    status: Literal["running", "done", "failed"]
    judge_model: str
    summary_json: dict


class CaseResult(BaseModel):
    case_id: int
    query_text: str = ""
    category: str
    recall_at_5: float | None
    mrr: float | None
    cite_valid: bool
    faithfulness: float | None
    answer_correct: float
    refusal_correct: bool
    acl_leaked: bool
    latency_ms: int
    total_tokens: int
    refused: bool
    detail_json: dict


class RunDetail(RunSummary):
    results: list[CaseResult]


class RunPage(BaseModel):
    items: list[RunSummary]
    total: int
    page: int
    page_size: int


@router.post("", response_model=RunDetail, status_code=202)
async def start(
    body: StartRun,
    db: DB,
    user: Actor,
    background: BackgroundTasks,
    providers: Annotated[Providers, Depends(get_providers)],
    judge: Annotated[Judge, Depends(Judge)],
):
    dataset = await db.scalar(
        text("SELECT id FROM eval_datasets WHERE public_id=:pid"), {"pid": body.dataset_pid}
    )
    if dataset is None:
        raise APIError(404, "NOT_FOUND", "评测集不存在")
    ids = await dataset_access(db, dataset, user.id)
    await check_queue(db, ids)
    if not await db.scalar(
        text("SELECT 1 FROM eval_cases WHERE dataset_id=:d AND split=:s LIMIT 1"),
        {"d": dataset, "s": body.split},
    ):
        raise APIError(422, "VALIDATION_ERROR", "该划分中没有评测题")
    pid = public_id("evr")
    run = await db.scalar(
        text("""
        INSERT INTO eval_runs(public_id,dataset_id,split,mode,judge_model,status,created_by)
        VALUES(:pid,:d,:s,:m,:j,'running',:u) RETURNING id
    """),
        {"pid": pid, "d": dataset, "s": body.split, "m": body.mode, "j": judge.name, "u": user.id},
    )
    background.add_task(execute, run, dataset, body.split, body.mode, user.id, providers, judge)
    return RunDetail(
        **body.model_dump(),
        public_id=pid,
        status="running",
        judge_model=judge.name,
        summary_json={},
        results=[],
    )


RUN_SELECT = """
    SELECT r.id,r.public_id,r.dataset_id,d.public_id AS dataset_pid,r.split,r.mode,r.status,
           r.judge_model,r.summary_json
    FROM eval_runs r JOIN eval_datasets d ON d.id=r.dataset_id
"""


@router.get("", response_model=RunPage)
async def list_runs(
    db: DB,
    user: Actor,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
):
    pids = set(
        await db.scalars(
            text("""
        SELECT kb.public_id FROM kb_members m JOIN knowledge_bases kb ON kb.id=m.kb_id
        WHERE m.user_id=:u AND m.role IN ('owner','admin')
    """),
            {"u": user.id},
        )
    )
    if not pids:
        raise forbidden()
    roles = [kb.id for kb, _ in (await require_kbs(db, pids, user.id, "admin")).values()]
    visible = """
        WHERE EXISTS (SELECT FROM eval_cases c WHERE c.dataset_id=r.dataset_id)
          AND NOT EXISTS (SELECT FROM eval_cases c CROSS JOIN LATERAL unnest(c.target_kb_ids) k(id)
            WHERE c.dataset_id=r.dataset_id AND NOT (k.id=ANY(:allowed)))
    """
    params = {"allowed": roles, "n": page_size, "offset": (page - 1) * page_size}
    rows = (
        await db.execute(text(RUN_SELECT + visible + " ORDER BY r.id DESC LIMIT :n OFFSET :offset"), params)
    ).mappings()
    total = await db.scalar(text("SELECT count(*) FROM eval_runs r " + visible), params)
    return {"items": rows.all(), "total": total, "page": page, "page_size": page_size}


@router.get("/{evr_pid}", response_model=RunDetail)
async def detail(evr_pid: str, db: DB, user: Actor):
    row = (
        (await db.execute(text(RUN_SELECT + " WHERE r.public_id=:pid"), {"pid": evr_pid})).mappings().first()
    )
    if not row:
        raise APIError(404, "NOT_FOUND", "评测运行不存在")
    await dataset_access(db, row.dataset_id, user.id)
    results = (
        (
            await db.execute(
                text("""
        SELECT c.id AS case_id,c.query_text,c.category,r.recall_at_5,r.mrr,r.cite_valid,
          r.faithfulness,r.answer_correct,
          r.refusal_correct,r.acl_leaked,r.latency_ms,r.total_tokens,r.detail_json,
          (r.detail_json->>'refused')::boolean AS refused FROM eval_results r
        JOIN eval_cases c ON c.id=r.case_id WHERE r.run_id=:id ORDER BY c.id
    """),
                {"id": row.id},
            )
        )
        .mappings()
        .all()
    )
    return dict(row, results=results)
