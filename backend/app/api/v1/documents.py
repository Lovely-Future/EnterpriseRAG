from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Form, Query, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from starlette.concurrency import run_in_threadpool

from app.core.config import get_settings
from app.core.db import DB
from app.core.embeddings import get_embedder
from app.core.errors import APIError
from app.core.security import Actor
from app.models.content import Document, KnowledgeBase, Version
from app.schemas.common import Page
from app.schemas.document import ChangeResult, DocumentInfo, DocumentReady, MoveDocument
from app.services.ingestion import Embedder, ingest, original_bytes, retire
from app.services.rbac import require_kb, require_kbs

router = APIRouter(tags=["documents"])
Embedding = Annotated[Embedder, Depends(get_embedder)]
Title = Annotated[str | None, Form(max_length=500)]
FILE_TYPES = {
    "pdf": "application/pdf",
    "md": "text/markdown",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


async def document_access(db, pid, user, target=None, *, minimum="editor"):
    source = await db.scalar(
        select(KnowledgeBase.public_id)
        .join(Document, Document.kb_id == KnowledgeBase.id)
        .where(Document.public_id == pid, Document.deleted_at.is_(None))
    )
    if source is None:
        raise APIError(404, "NOT_FOUND", "文档不存在")
    bases = await require_kbs(db, {source, target} if target is not None else {source}, user.id, minimum)
    kb, _ = bases[source]
    doc = await db.scalar(
        select(Document)
        .where(Document.public_id == pid, Document.kb_id == kb.id, Document.deleted_at.is_(None))
        .with_for_update(read=minimum == "viewer")
    )
    if doc is None:
        raise APIError(404, "NOT_FOUND", "文档不存在")
    return kb, doc, bases


@router.get(
    "/documents/{doc_pid}/file",
    response_class=FileResponse,
    responses={
        200: {
            "content": {
                mime: {"schema": {"type": "string", "format": "binary"}} for mime in FILE_TYPES.values()
            }
        }
    },
)
async def download_file(doc_pid: str, db: DB, user: Actor):
    _, doc, _ = await document_access(db, doc_pid, user, minimum="viewer")
    if doc.active_version_id is None:
        raise APIError(404, "NOT_FOUND", "文档没有可读取的版本")
    path = get_settings().upload_dir / doc.storage_key
    try:
        stat_result = await run_in_threadpool(path.stat)
    except OSError as exc:
        raise APIError(503, "FILE_UNAVAILABLE", "原文件暂时不可读取") from exc
    suffix = "." + doc.file_ext
    filename = doc.title if doc.title.lower().endswith(suffix) else doc.title + suffix
    return FileResponse(
        path,
        filename=filename,
        media_type=FILE_TYPES[doc.file_ext],
        stat_result=stat_result,
        content_disposition_type="inline" if doc.file_ext == "pdf" else "attachment",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.get(
    "/kbs/{kb_pid}/documents",
    response_model=Page[DocumentInfo],
    response_model_exclude_unset=True,
)
async def list_documents(
    kb_pid: str,
    db: DB,
    user: Actor,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    include_meta: bool = False,
):
    kb, _ = await require_kb(db, kb_pid, user.id, "viewer")
    cols = [
        Document.public_id,
        Document.title,
        Document.file_ext,
        Version.version_no,
        Version.parse_status,
        Version.compile_status,
    ]
    if include_meta:
        cols.extend([Version.file_size, Document.updated_at])
    stmt = (
        select(*cols)
        .join(Version, Version.id == Document.active_version_id)
        .where(Document.kb_id == kb.id, Document.deleted_at.is_(None), Version.document_id == Document.id)
    )
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = await db.execute(stmt.order_by(Document.id.desc()).offset((page - 1) * page_size).limit(page_size))
    return Page(
        items=[DocumentInfo(**row) for row in rows.mappings()], total=total, page=page, page_size=page_size
    )


MAX_UPLOAD_BYTES = 20 * 1024 * 1024
UPLOAD_CHUNK_BYTES = 1024 * 1024


async def read_upload(file):
    filename = Path(file.filename or "").name
    parts: list[bytes] = []
    total = 0
    while piece := await file.read(UPLOAD_CHUNK_BYTES):
        total += len(piece)
        if total > MAX_UPLOAD_BYTES:
            raise APIError(413, "FILE_TOO_LARGE", "单个文件不能超过 20 MB")
        parts.append(piece)
    return filename, Path(filename).suffix.lower().lstrip("."), b"".join(parts)


@router.post("/kbs/{kb_pid}/documents", response_model=DocumentReady, status_code=201)
async def upload(kb_pid: str, file: UploadFile, db: DB, user: Actor, embed: Embedding, title: Title = None):
    kb, _ = await require_kb(db, kb_pid, user.id, "editor")
    name, ext, data = await read_upload(file)
    ready, _ = await ingest(db, kb, user.id, title or name, ext, data, embed)
    return ready


@router.put("/documents/{doc_pid}", response_model=DocumentReady)
async def update(doc_pid: str, file: UploadFile, db: DB, user: Actor, embed: Embedding, title: Title = None):
    kb, doc, _ = await document_access(db, doc_pid, user)
    _, ext, data = await read_upload(file)
    ready, _ = await ingest(db, kb, user.id, title or doc.title, ext, data, embed, doc)
    return ready


@router.post("/documents/{doc_pid}/move", response_model=ChangeResult)
async def move(doc_pid: str, payload: MoveDocument, db: DB, user: Actor, embed: Embedding):
    kb, doc, bases = await document_access(db, doc_pid, user, payload.target_kb_pid)
    target, _ = bases[payload.target_kb_pid]
    if kb.id == target.id:
        raise APIError(422, "VALIDATION_ERROR", "请选择另一个知识库")
    _, target_job = await ingest(
        db, target, user.id, doc.title, doc.file_ext, await original_bytes(doc), embed
    )
    cleanup_job = await retire(db, kb, doc)
    return ChangeResult(job_id=target_job or cleanup_job)


@router.delete("/documents/{doc_pid}", response_model=ChangeResult)
async def delete_document(doc_pid: str, db: DB, user: Actor):
    kb, doc, _ = await document_access(db, doc_pid, user)
    return ChangeResult(job_id=await retire(db, kb, doc))
