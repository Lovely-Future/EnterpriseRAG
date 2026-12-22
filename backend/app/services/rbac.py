from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import APIError
from app.models.content import KnowledgeBase, Member

LEVEL = {"viewer": 0, "editor": 1, "admin": 2, "owner": 3}


def forbidden():
    return APIError(403, "FORBIDDEN_KB", "没有该知识库的操作权限")


async def require_kbs(db: AsyncSession, pids: set[str], user_id: int, minimum: str, *, exclusive=False):
    # Membership mutations take an exclusive KB lock. Acquire all KB locks in the same order before
    # reading membership in a fresh READ COMMITTED statement, including both sides of a move.
    bases = (
        await db.scalars(
            select(KnowledgeBase)
            .where(KnowledgeBase.public_id.in_(pids))
            .order_by(KnowledgeBase.id)
            .with_for_update(read=not exclusive)
        )
    ).all()
    if len(bases) != len(pids):
        raise forbidden()
    roles = dict(
        (
            await db.execute(
                select(Member.kb_id, Member.role).where(
                    Member.user_id == user_id, Member.kb_id.in_([kb.id for kb in bases])
                )
            )
        ).all()
    )
    if any(LEVEL.get(roles.get(kb.id), -1) < LEVEL[minimum] for kb in bases):
        raise forbidden()
    return {kb.public_id: (kb, roles[kb.id]) for kb in bases}


async def require_kb(db, pid, user_id, minimum, *, exclusive=False):
    return (await require_kbs(db, {pid}, user_id, minimum, exclusive=exclusive))[pid]
