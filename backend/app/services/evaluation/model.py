"""Use the normal QA provider and charge format retries to the same case."""

import logging

from pydantic import ValidationError

from app.services.agent.model import Model

logger = logging.getLogger(__name__)


class EvaluationModel(Model):
    async def decide(self, schema, instruction, data, limit=256):
        for attempt in range(3):
            try:
                return await super().decide(schema, instruction, data, limit)
            except ValidationError as exc:
                if exc.title != schema.__name__ or attempt == 2:
                    raise
                logger.warning("Retrying malformed %s JSON for the same case", schema.__name__)
                if attempt == 0:
                    instruction += " Return a single JSON object matching the supplied schema exactly."
