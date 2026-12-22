import asyncio
import json
import logging
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.embeddings import embed_texts
from app.services.compiler import conflict
from app.services.compiler.entity_resolver import resolve_entities
from app.services.compiler.extractor import Accepted, extract, select_items
from app.services.compiler.wiki_compiler import sync_wiki
from app.services.tokenizer import segment

logger = logging.getLogger(__name__)
LEASE_SECONDS = 120

POLL = text("""
    WITH candidate AS (
        SELECT id FROM ingestion_jobs WHERE job_type IN ('compile_views','cleanup_deleted')
        AND (status='pending' OR (status='running' AND locked_until<=clock_timestamp()))
        ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED
    )
    UPDATE ingestion_jobs j SET status='running',attempt=j.attempt+1,updated_at=now(),
        locked_until=clock_timestamp()+make_interval(secs=>:lease)
    FROM candidate WHERE j.id=candidate.id RETURNING j.*
""")

NEW_CHUNKS = text("""
    SELECT DISTINCT c.id,c.content FROM chunks c
    JOIN live_chunks lc ON lc.chunk_id=c.id AND lc.kb_id=c.kb_id AND lc.document_id=c.document_id
    WHERE c.kb_id=ANY(:allowed_kb_ids) AND c.document_id=:doc AND lc.version_id=:version
      AND NOT EXISTS (SELECT FROM relation_sources s WHERE s.chunk_id=c.id)
      AND NOT EXISTS (SELECT FROM claim_sources s WHERE s.chunk_id=c.id)
    ORDER BY c.id
""")


@dataclass
class ChunkFacts:
    chunk_id: int
    items: Accepted
    entity_vectors: list[list[float]]
    claim_vectors: list[list[float]]


async def prepare(chunks, extractor, embed):
    slots = asyncio.Semaphore(4)

    async def one(chunk):
        async with slots:
            items = select_items(await extractor(chunk.content), chunk.content)
            labels = [e.name for e in items.entities]
            claims = [
                " ".join([c.subject, c.attribute, c.value, c.scope_condition]).strip()
                for _, c in items.claims
            ]
            texts = labels + claims
            vectors = await embed(texts) if texts else []
            if len(vectors) != len(texts):
                raise ValueError("Embedding count mismatch")
            return ChunkFacts(chunk.id, items, vectors[: len(labels)], vectors[len(labels) :])

    async with asyncio.TaskGroup() as group:
        tasks = [group.create_task(one(c)) for c in chunks]
    return [task.result() for task in tasks]


async def with_lease(db, job, work):
    task = asyncio.create_task(work)
    try:
        while not (await asyncio.wait([task], timeout=LEASE_SECONDS / 3))[0]:
            async with db.begin():
                owned = await db.scalar(
                    text("""
                    UPDATE ingestion_jobs SET locked_until=clock_timestamp()+make_interval(secs=>:lease)
                    WHERE id=:id AND attempt=:attempt AND status='running' RETURNING id
                """),
                    dict(job, lease=LEASE_SECONDS),
                )
            if owned is None:
                return []
        return task.result()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def cleanup(db, job):
    # Only remove anchors from obsolete chunks of this document. A shared edge/claim survives.
    for table, sources, fk in (
        ("relations", "relation_sources", "relation_id"),
        ("atomic_claims", "claim_sources", "claim_id"),
    ):
        removed = (
            await db.scalars(
                text(f"""
            DELETE FROM {sources} s USING chunks c WHERE s.chunk_id=c.id
              AND c.document_id=:document_id AND c.kb_id=:kb_id
              AND NOT EXISTS (SELECT FROM live_chunks lc WHERE lc.chunk_id=c.id AND lc.kb_id=c.kb_id)
            RETURNING s.{fk}
        """),
                job,
            )
        ).all()
        if removed:
            await db.execute(
                text(f"""
                DELETE FROM {table} t WHERE t.kb_id=:kb_id AND t.id=ANY(:ids)
                  AND NOT EXISTS (SELECT FROM {sources} s WHERE s.{fk}=t.id)
            """),
                dict(job, ids=list(set(removed))),
            )
    await db.execute(
        text("""
        UPDATE chunks c SET embedding=NULL WHERE c.document_id=:document_id AND c.kb_id=:kb_id
          AND embedding IS NOT NULL
          AND NOT EXISTS (SELECT FROM live_chunks lc WHERE lc.chunk_id=c.id AND lc.kb_id=c.kb_id)
    """),
        job,
    )


async def write_facts(db, job, facts, dict_version):
    kb_id = job["kb_id"]
    ids = await resolve_entities(
        db, kb_id, [(e, v) for f in facts for e, v in zip(f.items.entities, f.entity_vectors, strict=True)]
    )
    rejected = []
    for f in facts:
        items = f.items
        for i, rel in items.relations:
            src, dst = ids[rel.src], ids[rel.dst]
            if src == dst:
                items.rejected.append({"kind": "relation", "index": i, "reason": "self_loop"})
                continue
            rid = await db.scalar(
                text("""
                INSERT INTO relations(kb_id,src_entity_id,dst_entity_id,rel_type)
                VALUES (:kb,:src,:dst,:kind) ON CONFLICT(kb_id,src_entity_id,dst_entity_id,rel_type)
                DO UPDATE SET rel_type=EXCLUDED.rel_type RETURNING id
            """),
                {"kb": kb_id, "src": src, "dst": dst, "kind": rel.rel_type},
            )
            await db.execute(
                text("""
                INSERT INTO relation_sources(relation_id,chunk_id,evidence_quote) VALUES (:id,:chunk,:quote)
                ON CONFLICT DO NOTHING
            """),
                {"id": rid, "chunk": f.chunk_id, "quote": rel.evidence_quote},
            )
        for (_, claim), vector in zip(items.claims, f.claim_vectors, strict=True):
            params = dict(claim.model_dump(), kb=kb_id, subject_id=ids[claim.subject], chunk=f.chunk_id)
            cid = await db.scalar(
                text("""
                SELECT c.id FROM atomic_claims c WHERE c.kb_id=ANY(:allowed_kb_ids)
                AND subject_entity_id=:subject_id AND attribute=:attribute AND value=:value
                AND scope_condition=:scope_condition AND effective_date IS NOT DISTINCT FROM :effective_date
                AND status='active' AND EXISTS (SELECT FROM claim_sources s JOIN live_chunks lc
                    ON lc.chunk_id=s.chunk_id AND lc.kb_id=c.kb_id WHERE s.claim_id=c.id)
                ORDER BY c.id LIMIT 1
            """),
                dict(params, allowed_kb_ids=[kb_id]),
            )
            if cid is None:
                words = segment(
                    " ".join([claim.subject, claim.attribute, claim.value, claim.scope_condition]),
                    dict_version,
                )
                cid = await db.scalar(
                    text("""
                    INSERT INTO atomic_claims(kb_id,subject_entity_id,attribute,value,scope_condition,
                        effective_date,embedding,tsv)
                    VALUES (:kb,:subject_id,:attribute,:value,:scope_condition,:effective_date,
                        CAST(:vector AS vector),to_tsvector('simple',:words)) RETURNING id
                """),
                    dict(params, vector=vector, words=" ".join(words)),
                )
            await db.execute(
                text("""
                INSERT INTO claim_sources(claim_id,chunk_id,evidence_quote)
                VALUES (:cid,:chunk,:evidence_quote) ON CONFLICT DO NOTHING
            """),
                dict(params, cid=cid),
            )
        rejected.extend(dict(r, chunk_id=f.chunk_id) for r in items.rejected)
    return rejected


async def finish(db, job, facts, error=None, *, decisions=None):
    # Match API lock order (KB before document), then fence the attempt before any derived write.
    async with db.begin():
        kb = (
            await db.execute(
                text("""
            SELECT enable_graph,enable_wiki,dict_version FROM knowledge_bases WHERE id=:kb_id FOR SHARE
        """),
                job,
            )
        ).first()
        doc = (
            await db.execute(
                text("""
            SELECT active_version_id,deleted_at FROM documents WHERE kb_id=:kb_id AND id=:document_id
            ORDER BY id FOR UPDATE
        """),
                job,
            )
        ).first()
        owned = await db.scalar(
            text("""
            SELECT id FROM ingestion_jobs WHERE id=:id AND status='running' AND attempt=:attempt FOR UPDATE
        """),
            job,
        )
        if owned is None:
            return
        deleting = job["job_type"] == "cleanup_deleted"
        active = (
            doc
            and job["version_id"] is not None
            and doc.deleted_at is None
            and doc.active_version_id == job["version_id"]
        )
        deleted = doc and doc.deleted_at is not None and doc.active_version_id is None
        message = ""
        if not (deleted if deleting else active):
            status = "discarded"
        elif error is not None:
            status = "failed" if job["attempt"] >= job["max_attempts"] else "pending"
            message = error
        else:
            status = "done"
            if not deleting and not (kb.enable_graph or kb.enable_wiki):
                status = "skipped"
            elif not deleting and facts is None:
                # Capabilities were re-enabled since the preflight. Poll again with fresh inputs.
                status = "pending"
            if deleting or status == "skipped":
                await db.execute(text("SELECT pg_advisory_xact_lock(:kb_id)"), job)
            elif status == "done":
                rejected = await write_facts(db, job, facts, kb.dict_version)
                if rejected:
                    message = json.dumps(rejected, ensure_ascii=False)
            if status != "pending":
                await cleanup(db, job)
                if kb.enable_wiki:
                    await sync_wiki(db, job, decisions)
        if not deleting:
            await db.execute(
                text("""
                UPDATE document_versions SET compile_status=:status
                WHERE id=:version_id AND document_id=:document_id
            """),
                dict(job, status=status),
            )
        await db.execute(
            text("""
            UPDATE ingestion_jobs SET status=:status,error_message=:message,locked_until=NULL,
                attempt=least(attempt,max_attempts),updated_at=now()
            WHERE id=:id
        """),
            dict(job, status="done" if status == "skipped" else status, message=message),
        )


async def run_once(session: AsyncSession, *, extractor=extract, embed=embed_texts) -> bool:
    async with session.begin():
        job = (await session.execute(POLL, {"lease": LEASE_SECONDS})).mappings().first()
    if job is None:
        return False
    job = dict(job)
    if job["attempt"] > job["max_attempts"]:
        await finish(session, job, [], "Last worker lease expired")
        return True
    try:
        facts = []
        if job["job_type"] == "compile_views":
            async with session.begin():
                enabled = await session.scalar(
                    text("""
                    SELECT enable_graph OR enable_wiki FROM knowledge_bases WHERE id=:kb_id
                """),
                    job,
                )
                if enabled:
                    await session.execute(
                        text("""
                        WITH active_doc AS (
                            SELECT id FROM documents WHERE id=:document_id AND kb_id=:kb_id
                              AND deleted_at IS NULL AND active_version_id=:version_id ORDER BY id FOR SHARE
                        )
                        UPDATE document_versions v SET compile_status='running'
                        WHERE v.id=:version_id AND v.document_id=:document_id AND v.compile_status='pending'
                        AND EXISTS (SELECT FROM active_doc)
                        AND EXISTS (SELECT FROM ingestion_jobs WHERE id=:id
                                    AND attempt=:attempt AND status='running')
                    """),
                        job,
                    )
                chunks = (
                    (
                        await session.execute(
                            NEW_CHUNKS,
                            {
                                "allowed_kb_ids": [job["kb_id"]],
                                "doc": job["document_id"],
                                "version": job["version_id"],
                            },
                        )
                    ).all()
                    if enabled
                    else []
                )
            facts = await with_lease(session, job, prepare(chunks, extractor, embed)) if enabled else None
        await conflict.with_decisions(
            lambda decisions: finish(session, job, facts, decisions=decisions),
            lambda old, new: with_lease(session, job, conflict.judge(old, new)),
        )
    except Exception as exc:
        # Do not persist model payloads, credentials or DB parameters in queue diagnostics.
        logger.warning("Job %s attempt %s failed (%s)", job["id"], job["attempt"], type(exc).__name__)
        await finish(session, job, [], type(exc).__name__)
    return True
