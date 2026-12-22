import logging
from contextlib import aclosing
from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from app.core.errors import APIError
from app.core.security import AuthenticatedUserId
from app.schemas.chat import ChatQuery, Compare, Comparison, TraceDetail
from app.services.agent.model import encode
from app.services.agent.service import Providers, QueryRun, get_providers, read_trace

router = APIRouter(tags=["chat"])
Dependencies = Annotated[Providers, Depends(get_providers)]
logger = logging.getLogger(__name__)


def event(name, data):
    return f"event: {name}\ndata: {encode(data)}\n\n"


@router.post(
    "/chat/query", response_class=StreamingResponse, responses={200: {"content": {"text/event-stream": {}}}}
)
async def query(body: ChatQuery, user_id: AuthenticatedUserId, providers: Dependencies):
    run = await QueryRun.create(user_id, body, providers)

    async def stream():
        try:
            async with aclosing(run.events()) as events:
                async for name, data in events:
                    yield event(name, data)
        except APIError as exc:
            yield event("error", {"code": exc.code, "message": exc.message})
        except Exception as exc:
            logger.warning("Chat stream %s failed (%s)", run.trace_id, type(exc).__name__)
            yield event("error", {"code": "CHAT_FAILED", "message": "问答未能完成，请重试"})

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.post("/chat/compare", response_model=Comparison)
async def compare(body: Compare, user_id: AuthenticatedUserId, providers: Dependencies):
    data = body.model_dump(exclude={"modes"})
    runs = [await QueryRun.create(user_id, ChatQuery(**data, mode=mode), providers) for mode in body.modes]
    left, right = [await run.summary() for run in runs]
    for run in runs:
        await run.guard()
    return {"left": left, "right": right}


@router.get("/traces/{trc_pid}", response_model=TraceDetail)
async def trace(trc_pid: str, user_id: AuthenticatedUserId):
    return await read_trace(user_id, trc_pid)
