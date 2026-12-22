from typing import Annotated

from fastapi import APIRouter, Query, Response
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert

from app.core.db import DB
from app.core.errors import APIError
from app.core.security import Actor
from app.models.content import Document, KnowledgeBase, Member, User
from app.schemas.common import Page
from app.schemas.kb import KBCreate, KBInfo, KBUpdate, MemberInfo, MemberKey, MemberWrite
from app.services.rbac import forbidden, require_kb

router = APIRouter(prefix="/kbs", tags=["kbs"])
PageNo = Annotated[int, Query(ge=1)]
PageSize = Annotated[int, Query(ge=1, le=100)]


def kb_info(kb, role, count):
    return KBInfo(
        public_id=kb.public_id,
        name=kb.name,
        description=kb.description,
        enable_graph=kb.enable_graph,
        enable_wiki=kb.enable_wiki,
        my_role=role,
        doc_count=count,
    )


def doc_count(kb_id):
    return select(func.count(Document.id)).where(Document.kb_id == kb_id, Document.deleted_at.is_(None))


@router.post("", response_model=KBInfo, status_code=201)
async def create(payload: KBCreate, db: DB, user: Actor):
    kb = KnowledgeBase(owner_id=user.id, **payload.model_dump())
    db.add(kb)
    await db.flush()
    db.add(Member(kb_id=kb.id, user_id=user.id, role="owner"))
    return kb_info(kb, "owner", 0)


@router.get("", response_model=Page[KBInfo])
async def list_kbs(db: DB, user: Actor, page: PageNo = 1, page_size: PageSize = 20):
    stmt = (
        select(KnowledgeBase, Member.role, doc_count(KnowledgeBase.id).scalar_subquery())
        .join(Member, Member.kb_id == KnowledgeBase.id)
        .where(Member.user_id == user.id)
        .order_by(KnowledgeBase.id)
    )
    rows = await db.execute(stmt.offset((page - 1) * page_size).limit(page_size))
    total = await db.scalar(select(func.count()).select_from(Member).where(Member.user_id == user.id))
    return Page(
        items=[kb_info(kb, role, n) for kb, role, n in rows], total=total, page=page, page_size=page_size
    )


@router.patch("/{kb_pid}", response_model=KBInfo)
async def update(kb_pid: str, payload: KBUpdate, db: DB, user: Actor):
    kb, role = await require_kb(db, kb_pid, user.id, "owner", exclusive=True)
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(kb, field, value)
    return kb_info(kb, role, await db.scalar(doc_count(kb.id)))


@router.delete("/{kb_pid}", status_code=204)
async def remove(kb_pid: str, db: DB, user: Actor):
    kb, _ = await require_kb(db, kb_pid, user.id, "owner", exclusive=True)
    await db.delete(kb)
    return Response(status_code=204)


async def member_page(db, kb_id, page=1, page_size=20):
    stmt = (
        select(User.public_id, User.email, User.display_name, Member.role)
        .join(Member)
        .where(Member.kb_id == kb_id)
        .order_by(Member.user_id)
    )
    rows = await db.execute(stmt.offset((page - 1) * page_size).limit(page_size))
    total = await db.scalar(select(func.count()).select_from(Member).where(Member.kb_id == kb_id))
    return Page(
        items=[MemberInfo(user_public_id=p, email=e, display_name=n, role=r) for p, e, n, r in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/{kb_pid}/members", response_model=Page[MemberInfo])
async def members(kb_pid: str, db: DB, user: Actor, page: PageNo = 1, page_size: PageSize = 20):
    kb, _ = await require_kb(db, kb_pid, user.id, "admin")
    return await member_page(db, kb.id, page, page_size)


async def member_target(db, kb, email):
    target = await db.scalar(select(User).where(User.email == str(email).lower(), User.is_active))
    if target is None:
        raise APIError(404, "NOT_FOUND", "用户不存在")
    if target.id == kb.owner_id:
        raise forbidden()
    return target


@router.post("/{kb_pid}/members", response_model=Page[MemberInfo])
async def set_member(kb_pid: str, payload: MemberWrite, db: DB, user: Actor):
    kb, _ = await require_kb(db, kb_pid, user.id, "admin", exclusive=True)
    if payload.role == "owner":
        raise forbidden()
    target = await member_target(db, kb, payload.email)
    stmt = insert(Member).values(kb_id=kb.id, user_id=target.id, role=payload.role)
    await db.execute(
        stmt.on_conflict_do_update(index_elements=[Member.kb_id, Member.user_id], set_={"role": payload.role})
    )
    return await member_page(db, kb.id)


@router.delete("/{kb_pid}/members", response_model=Page[MemberInfo])
async def remove_member(kb_pid: str, payload: MemberKey, db: DB, user: Actor):
    kb, _ = await require_kb(db, kb_pid, user.id, "admin", exclusive=True)
    target = await member_target(db, kb, payload.email)
    await db.execute(delete(Member).where(Member.kb_id == kb.id, Member.user_id == target.id))
    return await member_page(db, kb.id)
