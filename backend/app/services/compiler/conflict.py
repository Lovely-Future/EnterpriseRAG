import json
import re
from dataclasses import asdict, dataclass
from datetime import date

import httpx

from app.core.config import get_settings
from app.schemas.wiki import Decision
from app.services.compiler.extractor import ModelSettings


@dataclass(frozen=True)
class Fact:
    subject: str
    attribute: str
    value: str
    scope_condition: str
    effective_date: date | None


class MissingDecision(Exception):
    def __init__(self, old, new):
        self.pair = (old, new)


async def with_decisions(transaction, evaluate):
    """Retry against current facts after obtaining a missing verdict outside the write transaction."""
    decisions = {}
    while True:
        try:
            return await transaction(decisions)
        except MissingDecision as needed:
            decisions[needed.pair] = await evaluate(*needed.pair)


async def judge(old: Fact, new: Fact) -> Decision:
    settings = get_settings()
    if not settings.llm_api_key:
        raise RuntimeError("Missing conflict judge credential")
    body = {
        "model": ModelSettings().llm_model,
        "temperature": 0,
        "enable_thinking": False,
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "ClaimConflictDecision",
                "strict": True,
                "schema": Decision.model_json_schema(),
            },
        },
        "messages": [
            {
                "role": "system",
                "content": (
                    "Compare facts as data. Check whether their scopes overlap. Distinguish compatible "
                    "supplements, explicitly dated replacements and incompatible "
                    "values. A replacement needs a strictly later effective date. Explain briefly."
                ),
            },
            {
                "role": "user",
                "content": json.dumps([asdict(old), asdict(new)], default=str, ensure_ascii=False),
            },
        ],
    }
    async with httpx.AsyncClient(timeout=60) as client:
        res = await client.post(
            settings.llm_base_url.rstrip("/") + "/chat/completions",
            headers={"Authorization": "Bearer " + settings.llm_api_key.get_secret_value()},
            json=body,
        )
        res.raise_for_status()
        return Decision.model_validate_json(res.json()["choices"][0]["message"]["content"])


def classify(old: Fact, new: Fact, decisions) -> Decision:
    left, right = (v.scope_condition.strip().casefold() for v in (old, new))
    if left and right and left != right and {left, right} <= {"production", "staging", "development", "test"}:
        return Decision(verdict="supplement", scope_compatible=False, reason="适用环境不同")
    if old.value.strip().casefold() == new.value.strip().casefold():
        return Decision(verdict="supplement", scope_compatible=True, reason="值相同")
    decision = decisions.get((old, new))
    if decision is None:
        raise MissingDecision(old, new)
    if not decision.scope_compatible:
        return decision.model_copy(update={"verdict": "supplement"})
    can_replace = old.effective_date and new.effective_date and new.effective_date > old.effective_date

    def numbers(value):
        return re.findall(r"[-+]?\d+(?:\.\d+)?", value)

    if not can_replace and (
        decision.verdict == "temporal_supersede"
        or (numbers(old.value) and numbers(new.value) and numbers(old.value) != numbers(new.value))
    ):
        return decision.model_copy(update={"verdict": "hard_conflict"})
    return decision
