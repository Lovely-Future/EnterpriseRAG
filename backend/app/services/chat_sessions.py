"""聊天会话持久化：CRUD、瘦身存储与配额。"""

import json
from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import APIError
from app.models.content import public_id
from app.schemas.chat_session import ChatSessionDetail, ChatSessionSummary, ChatSessionWrite
from app.services.agent.model import encode
from app.services.chat_hydration import hydrate_many_sessions, hydrate_session_turns
from app.services.rbac import require_kbs

SESSION_LIMIT = 15
MAX_PAYLOAD_BYTES = 512 * 1024


def _syncable_turns(turns: list[dict]) -> list[dict]:
    cleaned = []
    for turn in turns:
        copy_turn = {k: v for k, v in turn.items() if k not in ("verifying", "verifyFailedTemporary")}
        answers = copy_turn.get("answers") or []
        if answers and not all(a.get("complete") for a in answers) and not copy_turn.get("error"):
            continue
        cleaned.append(copy_turn)
    return cleaned


def strip_turns_for_storage(turns: list[dict]) -> list[dict]:
    syncable = _syncable_turns(turns)
    stored = []
    for turn in syncable:
        answers = []
        for raw in turn.get("answers") or []:
            item = {k: v for k, v in raw.items() if k != "chunks"}
            item["chunks"] = []
            answers.append(item)
        stored.append({**turn, "answers": answers})
    return stored


def _payload_bytes(turns: list[dict]) -> int:
    return len(json.dumps({"turns": turns}, ensure_ascii=False).encode("utf-8"))


async def assert_trace_ownership(db: AsyncSession, user_id: int, turns: list[dict]) -> None:
    pids = [a.get("trace_id") for t in turns for a in t.get("answers") or [] if a.get("trace_id")]
    if not pids:
        return
    unique = list(dict.fromkeys(pids))
    found = (
        await db.execute(
            text("SELECT public_id FROM query_traces WHERE user_id=:user AND public_id=ANY(:pids)"),
            {"user": user_id, "pids": unique},
        )
    ).scalars().all()
    owned = set(found)
    missing = [p for p in pids if p not in owned]
    if missing:
        raise APIError(403, "FORBIDDEN_TRACE", "会话引用了无效的问答轨迹")


async def assert_under_quota(db: AsyncSession, user_id: int) -> None:
    count = await db.scalar(
        text("SELECT count(*) FROM chat_sessions WHERE user_id=:user"),
        {"user": user_id},
    )
    if count >= SESSION_LIMIT:
        raise APIError(
            409,
            "SESSION_QUOTA_EXCEEDED",
            "已超过 15 个会话上限，请先删除或清理不需要的历史会话",
        )


def _row_to_summary(row: dict) -> ChatSessionSummary:
    payload = row["payload"] or {}
    turns = payload.get("turns") or []
    return ChatSessionSummary(
        public_id=row["public_id"],
        title=row["title"],
        kb_pids=list(row["kb_pids"]),
        mode=row["mode"],
        paired=row["paired"],
        other_mode=row["other_mode"],
        turn_count=len(turns),
        revision=row["revision"],
        sort_key=row["sort_key"],
        updated_at=row["updated_at"],
    )


async def _detail_from_row(db: AsyncSession, user_id: int, row: dict, *, hydrate: bool) -> ChatSessionDetail:
    payload = row["payload"] or {}
    turns = payload.get("turns") or []
    if hydrate:
        turns = await hydrate_session_turns(db, user_id, turns)
    summary = _row_to_summary(row)
    return ChatSessionDetail(**summary.model_dump(), turns=turns)


async def list_sessions(
    db: AsyncSession,
    user_id: int,
    *,
    limit: int = 15,
    include_payload: bool = False,
) -> tuple[list[ChatSessionDetail | ChatSessionSummary], int]:
    limit = min(max(limit, 1), SESSION_LIMIT)
    total = await db.scalar(text("SELECT count(*) FROM chat_sessions WHERE user_id=:user"), {"user": user_id})
    rows = (
        await db.execute(
            text("""
            SELECT public_id, title, kb_pids, mode, paired, other_mode, payload, revision, sort_key, updated_at
            FROM chat_sessions WHERE user_id=:user
            ORDER BY sort_key DESC, id DESC LIMIT :limit
        """),
            {"user": user_id, "limit": limit},
        )
    ).mappings()
    records = [dict(r) for r in rows]
    if not include_payload:
        return [_row_to_summary(r) for r in records], total
    payloads = [((r["payload"] or {}).get("turns") or []) for r in records]
    hydrated = await hydrate_many_sessions(db, user_id, payloads)
    items: list[ChatSessionDetail] = []
    for row, turns in zip(records, hydrated, strict=True):
        summary = _row_to_summary(row)
        items.append(ChatSessionDetail(**summary.model_dump(), turns=turns))
    return items, total


async def get_session(db: AsyncSession, user_id: int, ses_pid: str) -> ChatSessionDetail:
    row = (
        await db.execute(
            text("""
            SELECT public_id, title, kb_pids, mode, paired, other_mode, payload, revision, sort_key, updated_at
            FROM chat_sessions WHERE user_id=:user AND public_id=:pid
        """),
            {"user": user_id, "pid": ses_pid},
        )
    ).mappings().first()
    if row is None:
        raise APIError(404, "NOT_FOUND", "会话不存在")
    return await _detail_from_row(db, user_id, dict(row), hydrate=True)


async def _prepare_write(db: AsyncSession, user_id: int, body: ChatSessionWrite) -> tuple[list[dict], list[str]]:
    await require_kbs(db, set(body.kb_pids), user_id, "viewer")
    turns = strip_turns_for_storage([t.model_dump() for t in body.turns])
    if not turns:
        raise APIError(400, "EMPTY_SESSION", "会话至少需要一轮可同步的对话")
    await assert_trace_ownership(db, user_id, turns)
    if _payload_bytes(turns) > MAX_PAYLOAD_BYTES:
        raise APIError(413, "PAYLOAD_TOO_LARGE", "会话内容过大，请删除部分历史轮次")
    return turns, body.kb_pids


async def create_session(db: AsyncSession, user_id: int, body: ChatSessionWrite) -> ChatSessionDetail:
    await assert_under_quota(db, user_id)
    turns, kb_pids = await _prepare_write(db, user_id, body)
    pid = public_id("ses")
    sort_key = body.sort_key or datetime.now(UTC)
    payload = encode({"turns": turns})
    await db.execute(
        text("""
        INSERT INTO chat_sessions(
            public_id, user_id, title, kb_pids, mode, paired, other_mode, payload, sort_key
        ) VALUES (
            :pid, :user, :title, :kb_pids, :mode, :paired, :other_mode, CAST(:payload AS jsonb), :sort_key
        )
    """),
        {
            "pid": pid,
            "user": user_id,
            "title": body.title.strip() or "新对话",
            "kb_pids": kb_pids,
            "mode": body.mode,
            "paired": body.paired,
            "other_mode": body.other_mode,
            "payload": payload,
            "sort_key": sort_key,
        },
    )
    return await get_session(db, user_id, pid)


async def replace_session(
    db: AsyncSession, user_id: int, ses_pid: str, body: ChatSessionWrite, revision: int
) -> ChatSessionDetail:
    current = await db.scalar(
        text("""
            SELECT revision FROM chat_sessions WHERE user_id=:user AND public_id=:pid FOR UPDATE
        """),
        {"user": user_id, "pid": ses_pid},
    )
    if current is None:
        raise APIError(404, "NOT_FOUND", "会话不存在")
    if current != revision:
        raise APIError(409, "REVISION_CONFLICT", "会话已被其他端更新，请刷新后重试")
    turns, kb_pids = await _prepare_write(db, user_id, body)
    sort_key = body.sort_key or datetime.now(UTC)
    payload = encode({"turns": turns})
    await db.execute(
        text("""
        UPDATE chat_sessions SET
            title=:title, kb_pids=:kb_pids, mode=:mode, paired=:paired, other_mode=:other_mode,
            payload=CAST(:payload AS jsonb), revision=revision+1, sort_key=:sort_key, updated_at=now()
        WHERE user_id=:user AND public_id=:pid
    """),
        {
            "user": user_id,
            "pid": ses_pid,
            "title": body.title.strip() or "新对话",
            "kb_pids": kb_pids,
            "mode": body.mode,
            "paired": body.paired,
            "other_mode": body.other_mode,
            "payload": payload,
            "sort_key": sort_key,
        },
    )
    return await get_session(db, user_id, ses_pid)


async def delete_session(db: AsyncSession, user_id: int, ses_pid: str) -> None:
    result = await db.execute(
        text("DELETE FROM chat_sessions WHERE user_id=:user AND public_id=:pid"),
        {"user": user_id, "pid": ses_pid},
    )
    if result.rowcount == 0:
        raise APIError(404, "NOT_FOUND", "会话不存在")