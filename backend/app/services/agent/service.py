import time
from collections.abc import Callable
from contextlib import aclosing
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_engine
from app.core.embeddings import embed_texts
from app.core.errors import APIError
from app.models.content import public_id
from app.services.agent.graph import Agent
from app.services.agent.model import TOKEN_BUDGET, Model, encode
from app.services.agent.retrieval import Retrieval, capabilities, current
from app.services.ingestion import Embedder
from app.services.rbac import require_kbs
from app.services.retrieval.base import RankedChunk
from app.services.retrieval.hybrid import Reranker, hydrate
from app.services.retrieval.rerank import rerank_texts


@dataclass
class Providers:
    model_factory: Callable[[], Model] = Model
    embed: Embedder = embed_texts
    rerank: Reranker = rerank_texts


def get_providers():
    return Providers()


async def save_trace(user, request, trace_id, state, elapsed, model, refs):
    chunks = state["hydrated_chunks"]
    async with AsyncSession(get_engine()) as db, db.begin():
        bases = await require_kbs(db, set(request.kb_pids), user, "viewer")
        allowed = sorted(k.id for k, _ in bases.values())
        # Keep deletion/version switches ordered with the final liveness check and trace insert.
        await db.execute(
            text("""
            SELECT id FROM documents WHERE kb_id=ANY(:allowed) AND public_id=ANY(:docs) ORDER BY id FOR SHARE
        """),
            {"allowed": allowed, "docs": list({h.doc_public_id for h in chunks})},
        )
        if await hydrate(db, allowed, [RankedChunk(h.chunk_id, h.score) for h in chunks]) != chunks:
            raise APIError(409, "EVIDENCE_CHANGED", "原文已变化，请重新提问")
        await db.execute(
            text("""
            INSERT INTO query_traces(public_id,user_id,allowed_kb_ids,mode,query_text,intent,
              route_path,hydrated_chunk_ids,answer_text,citations_json,refused,latency_ms,prompt_tokens,completion_tokens)
            VALUES (:pid,:user,:allowed,:mode,:query,:intent,
                    CAST(:path AS jsonb),:chunks,:answer,CAST(:refs AS jsonb),
                    :refused,:elapsed,:prompt,:completion)
        """),
            {
                "pid": trace_id,
                "user": user,
                "allowed": allowed,
                "mode": request.mode,
                "query": request.query,
                "intent": state["intent"],
                "path": encode(state["route_path"]),
                "chunks": [h.chunk_id for h in chunks],
                "answer": state["answer"],
                "refs": encode(refs),
                "refused": state["refused"],
                "elapsed": elapsed,
                "prompt": model.prompt_tokens,
                "completion": model.completion_tokens,
            },
        )


async def read_trace(user, pid):
    async with AsyncSession(get_engine()) as db, db.begin():
        await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        trace = (
            (
                await db.execute(
                    text("""
            SELECT public_id AS trace_id,user_id,allowed_kb_ids,mode,query_text,intent,route_path,
                hydrated_chunk_ids,citations_json,refused,latency_ms,prompt_tokens,completion_tokens,created_at
            FROM query_traces WHERE user_id=:user AND public_id=:pid
        """),
                    {"pid": pid, "user": user},
                )
            )
            .mappings()
            .first()
        )
        if trace is None:
            raise APIError(404, "NOT_FOUND", "轨迹不存在")
        allowed = trace.allowed_kb_ids
        count = await db.scalar(
            text("SELECT count(*) FROM kb_members WHERE user_id=:user AND kb_id=ANY(:ids)"),
            {"user": user, "ids": allowed},
        )
        if count != len(allowed):
            raise APIError(403, "FORBIDDEN_KB", "无权访问该轨迹")
        hits = await hydrate(db, allowed, [RankedChunk(i, 0) for i in trace.hydrated_chunk_ids])
        if len(hits) != len(trace.hydrated_chunk_ids):
            raise APIError(404, "NOT_FOUND", "轨迹引用的证据已失效")
        result = dict(trace)
        live = {h.chunk_id: h for h in hits}
        result["citations_json"] = [
            {
                **r,
                "doc_public_id": live[r["chunk_id"]].doc_public_id,
                "loc_meta": live[r["chunk_id"]].loc_meta,
            }
            for r in trace.citations_json
        ]
        return result


class QueryRun:
    def __init__(self, user, request, providers, caps):
        self.user = user
        self.request = request
        self.model = providers.model_factory()
        self.trace_id = public_id("trc")
        self.agent = Agent(
            user, request, self.model, Retrieval(providers.embed, providers.rerank), self.trace_id, caps
        )
        self.evidence = []

    @classmethod
    async def create(cls, user, request, providers):
        return cls(user, request, providers, await capabilities(user, request.kb_pids))

    async def guard(self):
        await current(self.user, self.request.kb_pids, self.evidence)

    async def events(self):
        start = time.monotonic()
        state = {
            "user_id": self.user,
            "allowed_kb_ids": list(self.agent.caps),
            "query": self.request.query,
            "intent": "simple_fact",
            "loop_count": 0,
            "regen_count": 0,
            "rewritten_queries": [],
            "hydrated_chunks": [],
            "seen_chunk_ids": [],
            "nav_hints": [],
            "grade_sufficient": False,
            "missing": "",
            "route_path": [{"node": "pre_acl"}],
            "answer": "",
            "citations": [],
            "prefix": "",
            "refused": False,
            "cite_check_status": "refused",
            "sources": [],
            "kb_capabilities": self.agent.caps,
            "token_budget": TOKEN_BUDGET,
            "tokens_used": 0,
        }
        graph = self.agent.graph()
        stream = graph.astream(
            state, config={"recursion_limit": 20}, stream_mode=["values", "custom"], version="v2"
        )
        async with aclosing(stream):
            async for part in stream:
                if part["type"] == "values":
                    state = part["data"]
                elif part["type"] == "custom":
                    kind, data = part["data"]
                    if kind == "chunks":
                        self.evidence = state["hydrated_chunks"]
                    await self.guard()
                    yield kind, data
        self.evidence = state["hydrated_chunks"]
        refs = state["citations"]
        elapsed = round((time.monotonic() - start) * 1000)
        await save_trace(self.user, self.request, self.trace_id, state, elapsed, self.model, refs)
        tail = state["answer"][len(state["prefix"]) :]
        if tail:
            await self.guard()
            yield "token", {"delta": tail}
        await self.guard()
        yield (
            "citations",
            {"citations": refs, "refused": state["refused"], "cite_check_status": state["cite_check_status"]},
        )
        yield (
            "done",
            {
                "trace_id": self.trace_id,
                "latency_ms": elapsed,
                "prompt_tokens": self.model.prompt_tokens,
                "completion_tokens": self.model.completion_tokens,
                "route_path": state["route_path"],
            },
        )

    async def summary(self):
        answer = []
        result = {"mode": self.request.mode}
        async for kind, data in self.events():
            if kind == "token":
                answer.append(data["delta"])
            elif kind in ("citations", "done"):
                result.update(data)
            elif kind == "route":
                result["intent"] = data["intent"]
            elif kind == "chunks":
                result["chunks"] = data["chunks"]
                result["hydrated_chunk_ids"] = [c["chunk_id"] for c in data["chunks"]]
        return dict(result, answer="".join(answer))
