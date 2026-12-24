import logging
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1 import auth, chat, chat_sessions, dashboard, documents, graph, kbs, wiki
from app.api.v1 import eval as evaluation
from app.core.db import configure_event_loop, get_engine
from app.core.errors import install_errors

configure_event_loop()
logger = logging.getLogger(__name__)
MULTIPART_OVERHEAD_BYTES = 1024 * 1024


class _UploadTooLarge(Exception):
    pass


class UploadBodyLimitMiddleware:
    """Reject oversized document upload bodies before multipart temp-file spooling."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        method = scope.get("method", "")
        path = scope.get("path", "")
        is_upload = (
            method == "POST" and path.startswith("/api/v1/kbs/") and path.endswith("/documents")
        ) or (method == "PUT" and path.startswith("/api/v1/documents/") and not path.endswith("/move"))
        if not is_upload:
            return await self.app(scope, receive, send)
        limit = documents.MAX_UPLOAD_BYTES + MULTIPART_OVERHEAD_BYTES
        for key, value in scope.get("headers", ()):
            if key.lower() == b"content-length":
                try:
                    if int(value) > limit:
                        return await self._reject(scope, receive, send)
                except ValueError:
                    pass
                break
        received = 0

        async def bounded_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise _UploadTooLarge()
            return message

        try:
            await self.app(scope, bounded_receive, send)
        except _UploadTooLarge:
            await self._reject(scope, receive, send)

    @staticmethod
    async def _reject(scope, receive, send):
        resp = JSONResponse(
            {"code": "FILE_TOO_LARGE", "message": "单个文件不能超过 20 MB", "detail": {}},
            status_code=413,
        )
        await resp(scope, receive, send)


async def recover_orphaned_eval_runs():
    try:
        async with AsyncSession(get_engine()) as db, db.begin():
            await db.execute(
                text("""
                    UPDATE eval_runs
                    SET status='failed',
                        finished_at=now(),
                        summary_json=COALESCE(summary_json, '{}'::jsonb)
                            || '{"error": "INTERRUPTED_ON_RESTART"}'::jsonb
                    WHERE status='running'
                      AND pg_try_advisory_xact_lock((7002::bigint << 32) | id)
                """)
            )
    except Exception:
        logger.warning("Skipped orphaned eval_runs recovery during startup", exc_info=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await recover_orphaned_eval_runs()
    yield
    if get_engine.cache_info().currsize:
        await get_engine().dispose()
        get_engine.cache_clear()


app = FastAPI(title="AnchorKB", lifespan=lifespan)
app.add_middleware(UploadBodyLimitMiddleware)
install_errors(app)
for router in (
    auth.router,
    dashboard.router,
    kbs.router,
    documents.router,
    graph.router,
    wiki.router,
    chat.router,
    chat_sessions.router,
    evaluation.router,
):
    app.include_router(router, prefix="/api/v1")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        app,
        host="127.0.0.1",
        port=8010,
        loop="asyncio:SelectorEventLoop" if sys.platform == "win32" else "auto",
    )
