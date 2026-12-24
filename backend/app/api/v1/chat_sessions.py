from typing import Annotated

from fastapi import APIRouter, Query, Response

from app.core.db import DB
from app.core.security import AuthenticatedUserId
from app.schemas.chat_session import ChatSessionDetail, ChatSessionList, ChatSessionReplace, ChatSessionWrite
from app.services import chat_sessions as svc

router = APIRouter(prefix="/chat/sessions", tags=["chat-sessions"])
Limit = Annotated[int, Query(ge=1, le=15)]


@router.get("", response_model=ChatSessionList)
async def list_chat_sessions(
    db: DB,
    user_id: AuthenticatedUserId,
    limit: Limit = 15,
    include_payload: bool = False,
):
    items, total = await svc.list_sessions(db, user_id, limit=limit, include_payload=include_payload)
    return ChatSessionList(items=items, total=total)


@router.get("/{ses_pid}", response_model=ChatSessionDetail)
async def get_chat_session(db: DB, user_id: AuthenticatedUserId, ses_pid: str):
    return await svc.get_session(db, user_id, ses_pid)


@router.post("", response_model=ChatSessionDetail, status_code=201)
async def create_chat_session(db: DB, user_id: AuthenticatedUserId, body: ChatSessionWrite):
    return await svc.create_session(db, user_id, body)


@router.put("/{ses_pid}", response_model=ChatSessionDetail)
async def replace_chat_session(
    db: DB, user_id: AuthenticatedUserId, ses_pid: str, body: ChatSessionReplace
):
    return await svc.replace_session(db, user_id, ses_pid, body, body.revision)


@router.delete("/{ses_pid}", status_code=204)
async def delete_chat_session(db: DB, user_id: AuthenticatedUserId, ses_pid: str):
    await svc.delete_session(db, user_id, ses_pid)
    return Response(status_code=204)