"""Paired latency control for simple Agentic test cases, outside the four scored runs."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_engine
from app.schemas.chat import ChatQuery
from app.services.agent.model import Grade, Route
from app.services.agent.service import Providers, QueryRun
from app.services.evaluation.model import EvaluationModel
from app.services.evaluation.runner import case_actor, check_queue, dataset_access


class TwoRoundModel(EvaluationModel):
    """Keep real router/grader calls and usage, overriding only their first routing decisions."""

    forced_round = False

    async def decide(self, schema, instruction, data, limit=256):
        result = await super().decide(schema, instruction, data, limit)
        if schema is Route:
            return result.model_copy(update={"intent": "multi_hop"})
        if schema is Grade and not self.forced_round:
            self.forced_round = True
            return result.model_copy(update={"sufficient": False, "missing": "重新检索并核对原文"})
        return result


async def compare_fast_path(run_pid, user, limit=5):
    async with AsyncSession(get_engine()) as db, db.begin():
        run = (
            await db.execute(
                text("""
            SELECT id,dataset_id FROM eval_runs WHERE public_id=:pid AND status='done'
              AND mode='agentic' AND split='test'
        """),
                {"pid": run_pid},
            )
        ).one()
        keys = await dataset_access(db, run.dataset_id, user)
        await check_queue(db, keys)
        cases = (
            (
                await db.execute(
                    text("""
            SELECT c.* FROM eval_results r JOIN eval_cases c ON c.id=r.case_id
            JOIN query_traces t ON t.id=r.trace_id WHERE r.run_id=:run AND c.category='exact_fact'
              AND t.intent='simple_fact' AND NOT r.acl_leaked AND NOT t.refused ORDER BY c.id LIMIT :n
        """),
                    {"run": run.id, "n": limit},
                )
            )
            .mappings()
            .all()
        )
        measurements = []
        for index, case in enumerate(cases):
            actor, _, pids = await case_actor(db, case)
            request = ChatQuery(query=case.query_text, kb_pids=pids, mode="agentic", strict_cite_check=True)
            pair = {"case_id": case.id}
            arms = [("fast", EvaluationModel), ("forced", TwoRoundModel)]
            for label, factory in reversed(arms) if index % 2 else arms:
                task = await QueryRun.create(actor, request, Providers(model_factory=factory))
                answer = await task.summary()
                await task.guard()
                pair[label + "_ms"] = answer["latency_ms"]
                pair[label + "_rounds"] = sum(s["node"] == "retrieve" for s in answer["route_path"])
                pair[label + "_trace_id"] = task.trace_id
            measurements.append(pair)
        return measurements
