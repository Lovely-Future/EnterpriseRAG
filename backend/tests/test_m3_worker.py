import asyncio
import hashlib
import json
import math
import subprocess
import sys
import time
from functools import partial

import anyio
import psycopg
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_engine
from app.schemas.extraction import Entity
from app.services.compiler.entity_resolver import resolve_entities
from app.services.compiler.worker import run_once

BASE = "/api/v1"


@pytest.fixture(autouse=True)
def isolate_queue(test_schema):
    # The session-wide test schema also contains jobs intentionally left pending by other milestones.
    # Lock those pre-existing rows on a separate connection; the real poller must skip them.
    with psycopg.connect(test_schema) as guard:
        guard.execute("SELECT id FROM ingestion_jobs WHERE status IN ('pending','running') FOR UPDATE")
        yield


@pytest.fixture
def kb(client, accounts, conn):
    _, owner = accounts()
    response = client.post(BASE + "/kbs", headers=owner, json={"name": "M3", "enable_graph": True})
    assert response.status_code == 201
    pid = response.json()["public_id"]
    kid = conn.execute("SELECT id FROM knowledge_bases WHERE public_id=%s", (pid,)).fetchone()[0]
    return pid, kid, owner


def upload(client, kb, body):
    res = client.post(
        f"{BASE}/kbs/{kb[0]}/documents", headers=kb[2], files={"file": ("m3.md", body.encode())}
    )
    assert res.status_code == 201, res.text
    return res.json()["public_id"]


def entity(name):
    return {"name": name, "aliases": [], "entity_type": "service"}


def relation(a, b, q):
    return {"src": a, "dst": b, "rel_type": "uses", "evidence_quote": q}


def claim(a, q):
    return {
        "subject": a,
        "attribute": "mode",
        "value": "ready",
        "scope_condition": "",
        "effective_date": None,
        "evidence_quote": q,
    }


async def vectors(texts):
    return [[(x - 128) / 128 for x in hashlib.shake_256(s.encode()).digest(1024)] for s in texts]


async def one(extractor, embed=vectors):
    async with AsyncSession(get_engine()) as session:
        return await run_once(session, extractor=extractor, embed=embed)


def jobs(conn, kb):
    return conn.execute(
        "SELECT status,error_message FROM ingestion_jobs WHERE kb_id=%s ORDER BY id", (kb[1],)
    ).fetchall()


def test_stale_worker_finishes_after_new_version(client, conn, kb, embeddings):
    pid = upload(client, kb, "old")

    async def exercise():
        entered = asyncio.Event()
        release = asyncio.Event()

        async def extractor(s):
            if s == "old":
                entered.set()
                await release.wait()
            return {"entities": [entity(s)], "relations": [], "claims": [claim(s, s)]}

        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(one(extractor))
            await asyncio.wait_for(entered.wait(), 5)
            try:
                res = await anyio.to_thread.run_sync(
                    partial(
                        client.put,
                        f"{BASE}/documents/{pid}",
                        headers=kb[2],
                        files={"file": ("next.md", b"new")},
                    )
                )
                assert res.status_code == 200
                assert await one(extractor)
            finally:
                release.set()

    client.portal.call(exercise)
    assert jobs(conn, kb) == [("discarded", ""), ("done", "")]
    assert conn.execute("SELECT canonical_name FROM entities WHERE kb_id=%s", (kb[1],)).fetchall() == [
        ("new",)
    ]
    assert conn.execute(
        "SELECT evidence_quote FROM claim_sources s JOIN atomic_claims c ON c.id=s.claim_id WHERE c.kb_id=%s",
        (kb[1],),
    ).fetchall() == [("new",)]


def test_two_workers_merge_by_vector(client, conn, kb, embeddings):
    for name in ("API Gateway", "网关"):
        upload(client, kb, name)

    async def race():
        barrier = asyncio.Barrier(2)

        async def extractor(name):
            await asyncio.wait_for(barrier.wait(), 5)
            return {"entities": [entity(name)], "relations": [], "claims": [claim(name, name)]}

        async def equivalent(texts):
            return [[1.0] + [0.0] * 1023 for _ in texts]

        assert await asyncio.gather(one(extractor, equivalent), one(extractor, equivalent)) == [True, True]

    client.portal.call(race)
    assert jobs(conn, kb) == [("done", ""), ("done", "")]
    rows = conn.execute("SELECT canonical_name,aliases FROM entities WHERE kb_id=%s", (kb[1],)).fetchall()
    assert len(rows) == 1 and {rows[0][0], *rows[0][1]} == {"API Gateway", "网关"}
    assert conn.execute(
        "SELECT count(DISTINCT claim_id),count(*) FROM claim_sources s JOIN atomic_claims c "
        "ON c.id=s.claim_id WHERE c.kb_id=%s",
        (kb[1],),
    ).fetchone() == (1, 2)


def test_partial_rejection_and_bounded_extraction(client, conn, kb, embeddings):
    chunks = [f"服务{i}已就绪。Ready now!" for i in range(9)]
    upload(client, kb, "\n\n".join(chunks))
    active = peak = 0
    seen = []

    async def extractor(s):
        nonlocal active, peak
        active += 1
        peak = max(active, peak)
        seen.append(s)
        await asyncio.sleep(0.02)
        active -= 1
        return {
            "entities": [entity("服务"), entity("超" * 65)],
            "relations": [relation("服务", "Ghost", "Ready now!"), relation("服务", "服务", "Ready now!")],
            "claims": [claim("服务", "Ready   now!"), claim("服务", "伪引句")],
        }

    client.portal.call(one, extractor)
    assert peak == 4 and sorted(seen) == sorted(chunks)
    [(status, details)] = jobs(conn, kb)
    assert status == "done", details
    rejected = json.loads(details)
    assert len({r["chunk_id"] for r in rejected}) == 9
    assert {r["reason"] for r in rejected} == {
        "entity_too_long",
        "unmatched_endpoint",
        "self_loop",
        "quote_not_found",
    }
    assert len(rejected) == 36
    assert conn.execute("SELECT canonical_name FROM entities WHERE kb_id=%s", (kb[1],)).fetchall() == [
        ("服务",)
    ]
    assert conn.execute("SELECT count(*) FROM relations WHERE kb_id=%s", (kb[1],)).fetchone() == (0,)
    assert conn.execute(
        "SELECT count(*),min(evidence_quote) FROM claim_sources s JOIN atomic_claims c "
        "ON c.id=s.claim_id WHERE c.kb_id=%s",
        (kb[1],),
    ).fetchone() == (9, "Ready now!")


async def pair(s):
    a, b = s.split()[:2]
    return {"entities": [entity(a), entity(b)], "relations": [relation(a, b, s)], "claims": [claim(a, s)]}


@pytest.fixture
def graph_data(client, conn, kb, embeddings):
    pids = [upload(client, kb, s) for s in ("A B primary", "B C second", "A B backup")]
    for _ in pids:
        client.portal.call(one, pair)
    assert jobs(conn, kb) == [("done", "")] * 3
    a = conn.execute("SELECT id FROM entities WHERE kb_id=%s AND canonical_name='A'", (kb[1],)).fetchone()[0]
    return pids, a


def graph(client, kb, a, hops=2, headers=None):
    return client.get(
        f"{BASE}/kbs/{kb[0]}/graph/subgraph",
        params={"entity_id": a, "hops": hops},
        headers=kb[2] if headers is None else headers,
    )


def test_two_hop_live_sources_and_isolation(client, conn, kb, accounts, graph_data):
    _, a = graph_data
    for hops, names, counts in [(1, {"A", "B"}, [2]), (2, {"A", "B", "C"}, [1, 2])]:
        res = graph(client, kb, a, hops)
        assert res.status_code == 200, res.text
        data = res.json()
        assert {n["canonical_name"] for n in data["nodes"]} == names
        assert sorted(len(e["chunk_ids"]) for e in data["edges"]) == counts
        for edge in data["edges"]:
            assert conn.execute(
                "SELECT chunk_id FROM relation_sources WHERE relation_id=%s ORDER BY chunk_id", (edge["id"],)
            ).fetchall() == [(i,) for i in edge["chunk_ids"]]
    _, other = accounts()
    assert graph(client, kb, a, headers=other).status_code == 403
    empty = client.post(BASE + "/kbs", headers=other, json={"name": "other", "enable_graph": True}).json()
    assert graph(client, (empty["public_id"], None, other), a).json() == {"nodes": [], "edges": []}
    assert graph(client, kb, a, 3).status_code == 422


def test_delete_hides_before_cleanup_and_removes_only_orphans(client, conn, kb, graph_data):
    pids, a = graph_data

    def remove(pid):
        assert client.delete(f"{BASE}/documents/{pid}", headers=kb[2]).status_code == 200

    remove(pids[0])
    before = graph(client, kb, a).json()["edges"]
    assert sorted(len(e["chunk_ids"]) for e in before) == [1, 1]
    client.portal.call(one, pair)
    assert len(graph(client, kb, a).json()["edges"]) == 2
    remove(pids[2])
    assert jobs(conn, kb)[-1][0] == "pending"
    assert graph(client, kb, a).json() == {"nodes": [], "edges": []}
    count = "SELECT count(*) FROM relations WHERE kb_id=%s"
    assert conn.execute(count, (kb[1],)).fetchone() == (2,)
    client.portal.call(one, pair)
    assert jobs(conn, kb)[-1] == ("done", "")
    assert conn.execute(count, (kb[1],)).fetchone() == (1,)
    assert conn.execute("SELECT count(*) FROM atomic_claims WHERE kb_id=%s", (kb[1],)).fetchone() == (1,)


def test_expired_attempt_is_fenced_and_failure_is_bounded(client, conn, kb, embeddings):
    upload(client, kb, "lease race")

    async def race():
        entered = asyncio.Event()
        release = asyncio.Event()

        async def slow(source):
            entered.set()
            await release.wait()
            return {"entities": [entity("stale")], "relations": [], "claims": []}

        async def current(source):
            return {"entities": [entity("current")], "relations": [], "claims": [claim("current", source)]}

        async with asyncio.TaskGroup() as group:
            group.create_task(one(slow))
            await asyncio.wait_for(entered.wait(), 5)
            try:
                conn.execute("UPDATE ingestion_jobs SET locked_until=now() WHERE kb_id=%s", (kb[1],))
                assert await one(current)
            finally:
                release.set()

    client.portal.call(race)
    assert jobs(conn, kb) == [("done", "")]
    assert conn.execute("SELECT canonical_name FROM entities WHERE kb_id=%s", (kb[1],)).fetchall() == [
        ("current",)
    ]
    upload(client, kb, "failed extraction")

    async def unavailable(source):
        raise RuntimeError("private provider error")

    for expected in ("pending", "pending", "failed"):
        assert client.portal.call(one, unavailable)
        status, error = jobs(conn, kb)[-1]
        assert status == expected and "private" not in error
    assert not client.portal.call(one, unavailable)
    assert conn.execute(
        "SELECT attempt FROM ingestion_jobs WHERE kb_id=%s ORDER BY id", (kb[1],)
    ).fetchall() == [(2,), (3,)]


@pytest.mark.parametrize(
    ("name", "kind", "similarity", "merges"),
    [
        ("网关", "流程规范", 0.91, True),
        ("API Gateway v2", "系统服务", 0.86, True),
        ("API Gateway v2", "流程规范", 0.86, False),
        ("网关", "系统服务", 0.86, False),
        ("API Gateway v2", "系统服务", 0.80, False),
    ],
)
def test_resolver_thresholds(client, kb, name, kind, similarity, merges):
    async def check():
        async with AsyncSession(get_engine()) as db, db.begin():
            first = Entity(name="API Gateway", entity_type="系统服务", aliases=["入口"])
            a = await resolve_entities(db, kb[1], [(first, [1.0, 0.0] + [0.0] * 1022)])
            item = Entity(name=name, entity_type=kind, aliases=[])
            b = await resolve_entities(
                db, kb[1], [(item, [similarity, math.sqrt(1 - similarity**2)] + [0.0] * 1022)]
            )
            assert (a[first.name] == b[name]) is merges
            other = Entity(name="入口", entity_type="流程规范", aliases=[])
            c = await resolve_entities(db, kb[1], [(other, [-1.0, 0.0] + [0.0] * 1022)])
            assert c["入口"] == a[first.name]

    client.portal.call(check)


def test_incremental_compile_keeps_source_and_cleans_removed_chunk(client, conn, kb, embeddings):
    pid = upload(client, kb, "A B old\n\nB C stable")
    assert client.portal.call(one, pair)
    previous = conn.execute(
        "SELECT r.id,s.chunk_id FROM relation_sources s JOIN relations r ON r.id=s.relation_id "
        "WHERE r.kb_id=%s AND s.evidence_quote='B C stable'",
        (kb[1],),
    ).fetchone()
    assert previous
    response = client.put(
        f"{BASE}/documents/{pid}", headers=kb[2], files={"file": ("revised.md", b"B C stable\n\nC D new")}
    )
    assert response.status_code == 200
    seen = []

    async def changed(s):
        seen.append(s)
        return await pair(s)

    assert client.portal.call(one, changed)
    assert seen == ["C D new"]
    rows = conn.execute(
        "SELECT r.id,s.chunk_id,s.evidence_quote FROM relation_sources s JOIN relations r "
        "ON r.id=s.relation_id WHERE r.kb_id=%s",
        (kb[1],),
    ).fetchall()
    assert (*previous, "B C stable") in rows and {r[2] for r in rows} == {"B C stable", "C D new"}


def test_capabilities_disabled_before_poll(client, conn, kb, embeddings):
    upload(client, kb, "disabled compilation")
    assert client.patch(f"{BASE}/kbs/{kb[0]}", headers=kb[2], json={"enable_graph": False}).status_code == 200

    async def unexpected(s):
        pytest.fail("disabled knowledge base reached the extraction provider")

    assert client.portal.call(one, unexpected)
    assert jobs(conn, kb) == [("done", "")]
    assert conn.execute(
        "SELECT compile_status FROM document_versions v JOIN documents d ON d.id=v.document_id "
        "WHERE d.kb_id=%s",
        (kb[1],),
    ).fetchone() == ("skipped",)


def test_standalone_worker_drains_retired_document(client, conn, kb, embeddings):
    pid = upload(client, kb, "retired before compilation")
    assert client.delete(f"{BASE}/documents/{pid}", headers=kb[2]).status_code == 200
    worker = subprocess.Popen([sys.executable, "-m", "app.worker"])
    try:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and jobs(conn, kb)[-1][0] != "done":
            assert worker.poll() is None
            time.sleep(0.05)
        assert jobs(conn, kb) == [("discarded", ""), ("done", "")]
    finally:
        worker.terminate()
        worker.wait(timeout=10)


def test_worker_main_catches_transient_error_and_retries(monkeypatch):
    import asyncio
    from contextlib import asynccontextmanager

    from app import worker as worker_mod

    class DummyEngine:
        disposed = False

        async def dispose(self):
            self.disposed = True

    engine = DummyEngine()
    calls = 0
    sleeps = []

    @asynccontextmanager
    async def fake_session(_engine):
        yield object()

    async def fake_run_once(_db):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("transient db error")
        if calls == 2:
            return False
        raise asyncio.CancelledError()

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(worker_mod, "get_engine", lambda: engine)
    monkeypatch.setattr(worker_mod, "AsyncSession", fake_session)
    monkeypatch.setattr(worker_mod, "run_once", fake_run_once)
    monkeypatch.setattr(worker_mod.asyncio, "sleep", fake_sleep)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(worker_mod.main())
    assert calls == 3 and sleeps == [2, 1] and engine.disposed is True


@pytest.mark.live_llm
def test_real_extraction_writes_grounded_facts(request, client, conn, kb, embeddings):
    if request.config.getoption("markexpr").strip() != "live_llm":
        pytest.skip("实网测试请显式选择 -m live_llm")
    source = "API Gateway 依赖 Auth Service 完成鉴权。API Gateway 的生产环境请求超时为 30 秒。"
    upload(client, kb, source)

    async def run():
        async with AsyncSession(get_engine()) as db:
            assert await run_once(db)

    client.portal.call(run)
    assert jobs(conn, kb)[0][0] == "done", jobs(conn, kb)
    for table, parent, fk in [
        ("relation_sources", "relations", "relation_id"),
        ("claim_sources", "atomic_claims", "claim_id"),
    ]:
        quotes = conn.execute(
            f"SELECT evidence_quote FROM {table} s JOIN {parent} p ON s.{fk}=p.id WHERE kb_id=%s", (kb[1],)
        ).fetchall()
        assert quotes and all(q in source for (q,) in quotes)
