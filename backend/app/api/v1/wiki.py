import difflib
from typing import Annotated

from fastapi import APIRouter, Query
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import DB, get_engine
from app.core.errors import APIError
from app.core.security import Actor, AuthenticatedUserId
from app.schemas.wiki import Block, Decision, ManualTopic, Review, Rollback, WikiSource
from app.services.compiler import conflict
from app.services.compiler.wiki_compiler import (
    as_fact,
    citations,
    manual_blocks,
    page_for,
    publish,
    refresh_subject,
    set_status,
    stale,
)
from app.services.rbac import require_kb
from app.services.retrieval.base import RankedChunk
from app.services.retrieval.hybrid import hydrate
from app.services.retrieval.wiki_retriever import (
    VISIBLE_REVISION,
    detail,
    filter_blocks,
    live_entity_names,
    live_ids,
    page_display_title,
    render,
    revision_blocks,
    sanitize_for_page,
)

router = APIRouter(tags=["wiki"])
Page = Annotated[int, Query(ge=1)]
Size = Annotated[int, Query(ge=1, le=100)]


async def wiki_kb(db, pid, user, role):
    uid = user.id if hasattr(user, "id") else user
    kb, _ = await require_kb(db, pid, uid, role, exclusive=role == "editor")
    if not kb.enable_wiki:
        raise APIError(404, "NOT_FOUND", "该知识库未启用 Wiki")
    return kb


async def by_pid(db, pid, user, role, *, proposal=False):
    table = "wiki_proposals" if proposal else "wiki_pages"
    kb_pid = await db.scalar(
        text(f"""
        SELECT kb.public_id FROM {table} w JOIN knowledge_bases kb ON kb.id=w.kb_id WHERE w.public_id=:pid
    """),
        {"pid": pid},
    )
    if kb_pid is None:
        raise APIError(404, "NOT_FOUND", "资源不存在")
    kb = await wiki_kb(db, kb_pid, user, role)
    suffix = " FOR UPDATE" if role == "editor" else ""
    row = (
        (
            await db.execute(
                text(f"SELECT * FROM {table} WHERE public_id=:pid AND kb_id=:kb" + suffix),
                {"pid": pid, "kb": kb.id},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise APIError(404, "NOT_FOUND", "资源不存在")
    return row


@router.get("/kbs/{kb_pid}/wiki")
async def pages(kb_pid: str, db: DB, user: Actor, page: Page = 1, page_size: Size = 20):
    kb = await wiki_kb(db, kb_pid, user, "viewer")
    visible = f"""
        FROM wiki_pages p JOIN wiki_revisions r ON r.id=p.current_revision_id
        WHERE p.kb_id=ANY(:allowed) AND {VISIBLE_REVISION}
    """
    params = {"allowed": [kb.id], "n": page_size, "offset": (page - 1) * page_size}
    rows = (
        (
            await db.execute(
                text(
                    "SELECT p.public_id,p.page_type,p.title,p.linked_entity_id,r.revision_no "
                    + visible
                    + " ORDER BY p.id LIMIT :n OFFSET :offset"
                ),
                params,
            )
        )
        .mappings()
        .all()
    )
    names = await live_entity_names(db, kb.id, [row.linked_entity_id for row in rows])
    items = [
        {
            "public_id": row.public_id,
            "page_type": row.page_type,
            "title": page_display_title(row.page_type, row.title, row.linked_entity_id, names),
            "revision_no": row.revision_no,
        }
        for row in rows
    ]
    total = await db.scalar(text("SELECT count(*) " + visible), params)
    return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.get("/wiki/{pid}")
async def read(pid: str, db: DB, user: Actor):
    return await detail(db, await by_pid(db, pid, user, "viewer"))


@router.get("/wiki/{pid}/citations/{chunk_id}", response_model=WikiSource)
async def read_source(pid: str, chunk_id: int, block_id: str, db: DB, user: Actor):
    page = await by_pid(db, pid, user, "viewer")
    blocks = await revision_blocks(db, page.kb_id, page.current_revision_id)
    for block in blocks:
        if block.block_id == block_id and chunk_id in block.public()["citations"]:
            matches = await hydrate(db, [page.kb_id], [RankedChunk(chunk_id, 0)])
            if matches:
                return WikiSource.model_validate(matches[0], from_attributes=True)
    raise APIError(404, "NOT_FOUND", "这条引用已失效")


@router.post("/kbs/{kb_pid}/wiki/manual-topic")
async def create_manual(kb_pid: str, data: ManualTopic, db: DB, user: Actor):
    kb = await wiki_kb(db, kb_pid, user, "editor")
    key = "manual:" + data.topic_key
    page = await page_for(db, kb.id, key, data.title, "manual_topic", seed=data.seed_query)
    if page.current_revision_id is not None:
        raise APIError(409, "VALIDATION_ERROR", "该专题键已存在")
    blocks = await manual_blocks(db, page, kb.dict_version)
    if not blocks:
        raise APIError(422, "VALIDATION_ERROR", "种子查询没有命中活跃原文")
    await publish(db, page, None, blocks, "manual_topic", user.id)
    return await read(page.public_id, db, user)


@router.post("/wiki/{pid}/rollback/{rev_no}")
async def rollback(pid: str, rev_no: int, db: DB, user: Actor, data: Rollback | None = None):
    page = await by_pid(db, pid, user, "editor")
    if data and data.base_revision_id is not None and page.current_revision_id != data.base_revision_id:
        raise stale()
    rev = await db.scalar(
        text("SELECT id FROM wiki_revisions WHERE wiki_page_id=:page AND revision_no=:n"),
        {"page": page.id, "n": rev_no},
    )
    if rev is None:
        raise APIError(404, "NOT_FOUND", "历史版本不存在")
    blocks = await revision_blocks(db, page.kb_id, rev)
    if not blocks:
        raise APIError(422, "VALIDATION_ERROR", "历史版本已无有效来源")
    await publish(db, page, page.current_revision_id, blocks, "rollback", user.id)
    return await read(pid, db, user)


async def projection(db, row):
    # Stored diffs can contain deleted source text on either side. Rebuild from live passages for reads.
    blocks = [Block.model_validate(b) for b in row.proposed_blocks_json]
    live = await live_ids(db, row.kb_id, citations(blocks))
    safe = await sanitize_for_page(
        db,
        row.kb_id,
        row.linked_entity_id,
        filter_blocks(row.proposed_blocks_json, {b.block_id: live for b in blocks}),
    )
    base = await revision_blocks(db, row.kb_id, row.base_revision_id)
    evidence = (
        (
            await db.execute(
                text("""
        SELECT c.id AS claim_id,CASE WHEN c.id=:incoming THEN 'incoming' ELSE 'existing' END AS side,
               c.attribute,c.value,c.scope_condition,c.effective_date,
               array_agg(DISTINCT s.chunk_id ORDER BY s.chunk_id) AS citations
        FROM atomic_claims c JOIN claim_sources s ON s.claim_id=c.id
        JOIN live_chunks lc ON lc.chunk_id=s.chunk_id AND lc.kb_id=c.kb_id
        WHERE c.id=ANY(:ids) AND c.kb_id=ANY(:allowed)
        GROUP BY c.id ORDER BY c.id
    """),
                {
                    "ids": row.conflict_claim_ids,
                    "incoming": row.conflict_claim_ids[0],
                    "allowed": [row.kb_id],
                },
            )
        )
        .mappings()
        .all()
    )
    names = await live_entity_names(db, row.kb_id, [row.linked_entity_id])
    title = page_display_title(row.page_type, row.title, row.linked_entity_id, names)
    delta = difflib.unified_diff(
        render(title, base).splitlines(),
        render(title, safe).splitlines(),
        "当前版",
        "建议版",
        lineterm="",
    )
    return {
        "public_id": row.public_id,
        "status": row.status,
        "base_revision_id": row.base_revision_id,
        "wiki_public_id": row.wiki_pid,
        "conflict_claims": [dict(fact) for fact in evidence],
        "diff_md": "\n".join(delta) if safe and base else "",
        "blocks": [b.public() for b in safe],
    }


@router.get("/kbs/{kb_pid}/proposals")
async def proposals(kb_pid: str, db: DB, user: Actor, page: Page = 1, page_size: Size = 20):
    kb = await wiki_kb(db, kb_pid, user, "viewer")
    rows = (
        (
            await db.execute(
                text("""
        SELECT q.*,p.title,p.page_type,p.linked_entity_id,p.public_id AS wiki_pid
        FROM wiki_proposals q JOIN wiki_pages p
        ON p.id=q.wiki_page_id AND p.kb_id=q.kb_id WHERE q.kb_id=ANY(:allowed)
        ORDER BY q.id DESC LIMIT :n OFFSET :offset
    """),
                {"allowed": [kb.id], "n": page_size, "offset": (page - 1) * page_size},
            )
        )
        .mappings()
        .all()
    )
    total = await db.scalar(text("SELECT count(*) FROM wiki_proposals WHERE kb_id=:kb"), {"kb": kb.id})
    return {
        "items": [await projection(db, row) for row in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


async def carry_pending_decisions(db, page, current_proposal_id, superseded_ids):
    siblings = (
        await db.scalars(
            text("""
            SELECT conflict_claim_ids FROM wiki_proposals
            WHERE kb_id=:kb AND wiki_page_id=:page AND status='pending'
              AND base_revision_id=:base AND id<>:pid
        """),
            {
                "kb": page.kb_id,
                "page": page.id,
                "base": page.current_revision_id,
                "pid": current_proposal_id,
            },
        )
    ).all()
    if not siblings:
        return {}
    needed = sorted({cid for pair in siblings for cid in pair})
    rows = (
        (
            await db.execute(
                text("""
                SELECT c.id,e.canonical_name,c.attribute,c.value,c.scope_condition,c.effective_date
                FROM atomic_claims c JOIN entities e ON e.id=c.subject_entity_id AND e.kb_id=c.kb_id
                WHERE c.kb_id=:kb AND c.id=ANY(:ids)
            """),
                {"kb": page.kb_id, "ids": needed},
            )
        )
        .mappings()
        .all()
    )
    facts = {row.id: as_fact(row) for row in rows}
    reused = {}
    for pair in siblings:
        if len(pair) < 2 or pair[0] not in facts:
            continue
        incoming = facts[pair[0]]
        for old_id in pair[1:]:
            if old_id not in superseded_ids and old_id in facts:
                reused[(facts[old_id], incoming)] = Decision(
                    verdict="hard_conflict", scope_compatible=True, reason="沿用已有冲突判定"
                )
    return reused


async def review(pid, data, user_id, approved):
    async def attempt(decisions):
        async with AsyncSession(get_engine()) as db, db.begin():
            proposal = await by_pid(db, pid, user_id, "editor", proposal=True)
            page = (
                (
                    await db.execute(
                        text("SELECT * FROM wiki_pages WHERE id=:id AND kb_id=:kb FOR UPDATE"),
                        {"id": proposal.wiki_page_id, "kb": proposal.kb_id},
                    )
                )
                .mappings()
                .one()
            )
            await db.execute(text("SELECT pg_advisory_xact_lock(:kb)"), {"kb": page.kb_id})
            if (
                proposal.status != "pending"
                or proposal.base_revision_id != data.base_revision_id
                or page.current_revision_id != data.base_revision_id
            ):
                raise stale()
            ids = proposal.conflict_claim_ids
            count = await db.scalar(
                text("""
                SELECT count(*) FROM atomic_claims c WHERE c.kb_id=ANY(:allowed) AND c.id=ANY(:ids)
                AND c.status IN ('active','conflicted') AND EXISTS(
                    SELECT FROM claim_sources s JOIN live_chunks lc
                    ON lc.chunk_id=s.chunk_id AND lc.kb_id=c.kb_id WHERE s.claim_id=c.id)
            """),
                {"allowed": [page.kb_id], "ids": ids},
            )
            if count != len(ids):
                raise stale()
            superseded = set(ids[1:]) if approved else set()
            local_decisions = await carry_pending_decisions(db, page, proposal.id, superseded)
            local_decisions.update(decisions)
            if approved:
                blocks = [Block.model_validate(b) for b in proposal.proposed_blocks_json]
                if citations(blocks) != await live_ids(db, page.kb_id, citations(blocks)):
                    raise stale()
                await publish(db, page, data.base_revision_id, blocks, "approved", user_id)
                await set_status(db, page.kb_id, [ids[0]], "active")
                await set_status(db, page.kb_id, ids[1:], "superseded")
            else:
                await set_status(db, page.kb_id, [ids[0]], "archived")
            status = "approved" if approved else "rejected"
            await db.execute(
                text("""
                UPDATE wiki_proposals
                SET status=:status,reviewed_by=:actor,reviewed_at=now(),review_note=:note
                WHERE id=:id
            """),
                {"status": status, "actor": user_id, "note": data.review_note, "id": proposal.id},
            )
            await refresh_subject(
                db, page.kb_id, page.linked_entity_id, decisions=local_decisions, actor=user_id
            )
            return {"status": status}

    return await conflict.with_decisions(attempt, conflict.judge)


@router.post("/proposals/{pid}/approve")
async def approve(pid: str, data: Review, user_id: AuthenticatedUserId):
    return await review(pid, data, user_id, True)


@router.post("/proposals/{pid}/reject")
async def reject(pid: str, data: Review, user_id: AuthenticatedUserId):
    return await review(pid, data, user_id, False)


@router.get("/kbs/{kb_pid}/diagnostics")
async def diagnostics(kb_pid: str, db: DB, user: Actor):
    kb, _ = await require_kb(db, kb_pid, user.id, "admin")
    row = (
        (
            await db.execute(
                text("""
        WITH live AS (SELECT DISTINCT chunk_id FROM live_chunks WHERE kb_id=ANY(:allowed))
        SELECT
          (SELECT count(*) FROM wiki_pages p JOIN wiki_citations wc ON wc.revision_id=p.current_revision_id
           WHERE p.kb_id=:kb AND NOT EXISTS(SELECT FROM live WHERE chunk_id=wc.chunk_id))
           AS dangling_citations,
          (SELECT count(*) FROM wiki_proposals q JOIN wiki_pages p ON p.id=q.wiki_page_id WHERE q.kb_id=:kb
           AND (q.status='stale' OR (q.status='pending' AND q.base_revision_id<>p.current_revision_id)))
           AS stale_proposals,
          (SELECT count(*) FROM entities e WHERE e.kb_id=:kb AND NOT EXISTS (
            SELECT FROM relations r JOIN relation_sources s ON s.relation_id=r.id
            JOIN live ON live.chunk_id=s.chunk_id
            WHERE r.kb_id=e.kb_id AND e.id IN (r.src_entity_id,r.dst_entity_id))
            AND NOT EXISTS(SELECT FROM atomic_claims c JOIN claim_sources s ON s.claim_id=c.id
              JOIN live ON live.chunk_id=s.chunk_id WHERE c.kb_id=e.kb_id AND c.subject_entity_id=e.id
              AND c.status IN ('active','conflicted'))) AS orphan_entities
    """),
                {"kb": kb.id, "allowed": [kb.id]},
            )
        )
        .mappings()
        .one()
    )
    return dict(row)
