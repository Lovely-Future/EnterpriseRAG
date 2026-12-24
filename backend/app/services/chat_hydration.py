"""按 trace 批量水合会话轮次中的证据切片。"""

import copy
import logging
import time

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.agent.citations import public_chunks
from app.services.retrieval.base import RankedChunk
from app.services.retrieval.hybrid import hydrate

logger = logging.getLogger(__name__)
MAX_TRACE_PIDS = 300


def collect_trace_pids(turns_list: list[list[dict]]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for turns in turns_list:
        for turn in turns:
            for answer in turn.get("answers") or []:
                pid = answer.get("trace_id") or ""
                if pid and pid not in seen:
                    seen.add(pid)
                    ordered.append(pid)
    if len(ordered) > MAX_TRACE_PIDS:
        ordered = ordered[:MAX_TRACE_PIDS]
        logger.warning("trace 水合数量截断为 %s", MAX_TRACE_PIDS)
    return ordered


async def fetch_traces(db: AsyncSession, user_id: int, trace_pids: list[str]) -> dict[str, dict]:
    if not trace_pids:
        return {}
    rows = (
        await db.execute(
            text("""
            SELECT public_id, allowed_kb_ids, hydrated_chunk_ids, citations_json
            FROM query_traces
            WHERE user_id = :user AND public_id = ANY(:pids)
        """),
            {"user": user_id, "pids": trace_pids},
        )
    ).mappings()
    return {r["public_id"]: dict(r) for r in rows}


async def build_chunk_map(db: AsyncSession, traces: dict[str, dict]) -> dict[int, dict]:
    if not traces:
        return {}
    allowed: set[int] = set()
    ranking: list[RankedChunk] = []
    seen_chunk: set[int] = set()
    for trace in traces.values():
        allowed.update(trace["allowed_kb_ids"])
        for cid in trace["hydrated_chunk_ids"]:
            if cid not in seen_chunk:
                seen_chunk.add(cid)
                ranking.append(RankedChunk(cid, 0.0))
    if not ranking:
        return {}
    hits = await hydrate(db, sorted(allowed), ranking)
    return {h.chunk_id: dict(public_chunks([h])[0]) for h in hits}


def _merge_citations(citations_json: list, chunk_map: dict[int, dict]) -> list[dict]:
    merged = []
    for ref in citations_json:
        item = dict(ref)
        live = chunk_map.get(ref["chunk_id"])
        if live:
            item["doc_public_id"] = live["doc_public_id"]
            item["loc_meta"] = live["loc_meta"]
        merged.append(item)
    return merged


def apply_trace_hydration(turns: list[dict], traces: dict[str, dict], chunk_map: dict[int, dict]) -> list[dict]:
    result = copy.deepcopy(turns)
    for turn in result:
        for answer in turn.get("answers") or []:
            trace = traces.get(answer.get("trace_id") or "")
            if not trace:
                answer["chunks"] = []
                continue
            chunks = []
            for ref_no, cid in enumerate(trace["hydrated_chunk_ids"], start=1):
                chunk = chunk_map.get(cid)
                if chunk:
                    chunks.append({**chunk, "ref_no": ref_no})
            answer["chunks"] = chunks
            answer["citations"] = _merge_citations(trace["citations_json"], chunk_map)
    return result


async def hydrate_session_turns(db: AsyncSession, user_id: int, turns: list[dict]) -> list[dict]:
    pids = collect_trace_pids([turns])
    if not pids:
        return copy.deepcopy(turns)
    start = time.monotonic()
    traces = await fetch_traces(db, user_id, pids)
    trace_ms = (time.monotonic() - start) * 1000
    start = time.monotonic()
    chunk_map = await build_chunk_map(db, traces)
    hydrate_ms = (time.monotonic() - start) * 1000
    logger.info(
        "hydrate_session trace_count=%s chunk_count=%s trace_fetch_ms=%.1f hydrate_ms=%.1f",
        len(pids),
        len(chunk_map),
        trace_ms,
        hydrate_ms,
    )
    return apply_trace_hydration(turns, traces, chunk_map)


async def hydrate_many_sessions(
    db: AsyncSession, user_id: int, sessions_payloads: list[list[dict]]
) -> list[list[dict]]:
    pids = collect_trace_pids(sessions_payloads)
    if not pids:
        return [copy.deepcopy(p) for p in sessions_payloads]
    start = time.monotonic()
    traces = await fetch_traces(db, user_id, pids)
    trace_ms = (time.monotonic() - start) * 1000
    start = time.monotonic()
    chunk_map = await build_chunk_map(db, traces)
    hydrate_ms = (time.monotonic() - start) * 1000
    logger.info(
        "hydrate_many_sessions trace_count=%s session_count=%s chunk_count=%s trace_fetch_ms=%.1f hydrate_ms=%.1f",
        len(pids),
        len(sessions_payloads),
        len(chunk_map),
        trace_ms,
        hydrate_ms,
    )
    return [apply_trace_hydration(turns, traces, chunk_map) for turns in sessions_payloads]