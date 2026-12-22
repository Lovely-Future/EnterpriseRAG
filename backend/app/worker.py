import asyncio
import logging

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import configure_event_loop, get_engine
from app.services.compiler.worker import run_once

logger = logging.getLogger(__name__)


async def main():
    engine = get_engine()
    try:
        while True:
            try:
                async with AsyncSession(engine) as db:
                    worked = await run_once(db)
            except Exception:
                logger.exception("Worker loop error; retrying in 2s")
                await asyncio.sleep(2)
                continue
            if not worked:
                await asyncio.sleep(1)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    configure_event_loop()
    asyncio.run(main())
