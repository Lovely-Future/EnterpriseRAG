import hashlib
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.config import get_settings
from app.core.errors import APIError
from app.models.content import Chunk, Document, Job, KnowledgeBase, Version, VersionChunk
from app.schemas.document import DocumentReady
from app.services.parser import parse_document
from app.services.tokenizer import segment

Embedder = Callable[[list[str]], Awaitable[list[list[float]]]]


def store_file(data: bytes, key: str):
    path = get_settings().upload_dir / key
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("xb") as f:
            f.write(data)
    except FileExistsError:
        raise
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


async def enqueue(db, kb, doc, version_id, kind):
    if not (kb.enable_graph or kb.enable_wiki):
        return None
    job = Job(kb_id=kb.id, document_id=doc.id, version_id=version_id, job_type=kind)
    db.add(job)
    await db.flush()
    return job.id


async def ingest(
    db: AsyncSession,
    kb: KnowledgeBase,
    user_id: int,
    title: str,
    ext: str,
    data: bytes,
    embed: Embedder,
    doc: Document | None = None,
    *,
    compile_views: bool = True,
):
    digest = hashlib.sha256(data).hexdigest()
    if (
        doc is not None
        and await db.scalar(
            select(Version.id).where(Version.document_id == doc.id, Version.file_hash == digest)
        )
        is not None
    ):
        raise APIError(409, "DUPLICATE_FILE_HASH", "该文件版本已存在")
    blocks = await run_in_threadpool(parse_document, ext, data)
    if doc is None:
        doc = Document(
            kb_id=kb.id, title=title, file_ext=ext, storage_key="", status="pending", created_by=user_id
        )
        db.add(doc)
        await db.flush()
        version_no = 1
    else:
        version_no = 1 + await db.scalar(
            select(func.max(Version.version_no)).where(Version.document_id == doc.id)
        )
    compile_status = "pending" if compile_views and (kb.enable_graph or kb.enable_wiki) else "skipped"
    version = Version(
        document_id=doc.id,
        version_no=version_no,
        file_hash=digest,
        file_size=len(data),
        parse_status="done",
        compile_status=compile_status,
        created_by=user_id,
    )
    db.add(version)
    await db.flush()
    hashes = [hashlib.sha256(b.content.encode()).hexdigest() for b in blocks]
    unique = dict(zip(hashes, blocks, strict=True))
    existing = await db.execute(
        select(Chunk.chunk_hash, Chunk.id, Chunk.embedding.is_not(None)).where(
            Chunk.kb_id == kb.id, Chunk.document_id == doc.id, Chunk.chunk_hash.in_(unique)
        )
    )
    ids = {}
    ready = set()
    for key, chunk_id, has_vector in existing:
        ids[key] = chunk_id
        if has_vector:
            ready.add(key)
    reused = len(ids)
    needed = [key for key in unique if key not in ready]
    if needed:
        vectors = await embed([unique[key].content for key in needed])
        inserted = []
        for key, vector in zip(needed, vectors, strict=True):
            if key in ids:
                await db.execute(
                    Chunk.__table__.update()
                    .where(Chunk.id == ids[key], Chunk.kb_id == kb.id, Chunk.document_id == doc.id)
                    .values(embedding=vector)
                )
                continue
            content = unique[key].content
            words = await run_in_threadpool(segment, content, kb.dict_version)
            segmented = " ".join(words)
            chunk = Chunk(
                kb_id=kb.id,
                document_id=doc.id,
                chunk_hash=key,
                content=content,
                segmented_text=segmented,
                tsv=func.to_tsvector("simple", segmented),
                embedding=vector,
                token_count=len(words),
            )
            inserted.append(chunk)
        db.add_all(inserted)
        await db.flush()
        ids.update((chunk.chunk_hash, chunk.id) for chunk in inserted)
    db.add_all(
        [
            VersionChunk(
                version_id=version.id,
                seq_no=i,
                chunk_id=ids[key],
                heading_path=block.heading_path,
                loc_meta=block.loc_meta,
            )
            for i, (key, block) in enumerate(zip(hashes, blocks, strict=True), start=1)
        ]
    )
    doc.active_version_id = version.id
    doc.status = "ready"
    doc.title, doc.file_ext = title, ext
    doc.storage_key = f"{kb.public_id}/{doc.public_id}/{uuid4().hex}.{ext}"
    await db.flush()
    await db.execute(
        text("""
            UPDATE ingestion_jobs
            SET status='discarded', locked_until=NULL, updated_at=now()
            WHERE kb_id=:kb AND document_id=:doc AND job_type='compile_views'
              AND version_id IS DISTINCT FROM :ver AND status IN ('pending', 'failed')
        """),
        {"kb": kb.id, "doc": doc.id, "ver": version.id},
    )
    job_id = await enqueue(db, kb, doc, version.id, "compile_views") if compile_status == "pending" else None
    new_path = await run_in_threadpool(store_file, data, doc.storage_key)
    db.info.setdefault("uncommitted_files", []).append(new_path)
    return DocumentReady(
        public_id=doc.public_id,
        version_no=version_no,
        new_chunks=len(unique) - reused,
        reused_chunks=reused,
        parse_status="done",
        compile_status=compile_status,
    ), job_id


async def retire(db, kb, doc):
    version_id = doc.active_version_id
    doc.deleted_at = datetime.now(UTC)
    doc.active_version_id = None
    await db.flush()
    await db.execute(
        text("""
            UPDATE ingestion_jobs
            SET status='discarded', locked_until=NULL, updated_at=now()
            WHERE kb_id=:kb AND document_id=:doc AND job_type='compile_views'
              AND status IN ('pending', 'failed')
        """),
        {"kb": kb.id, "doc": doc.id},
    )
    return await enqueue(db, kb, doc, version_id, "cleanup_deleted")


async def original_bytes(doc):
    path = get_settings().upload_dir / doc.storage_key
    try:
        return await run_in_threadpool(Path.read_bytes, path)
    except OSError as exc:
        raise APIError(503, "FILE_UNAVAILABLE", "原文件暂时不可读取") from exc
