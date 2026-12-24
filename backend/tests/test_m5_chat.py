import asyncio
import hashlib
import json

import anyio
import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_engine
from app.main import app
from app.schemas.wiki import Decision
from app.services.agent.citations import grounded, sentences
from app.services.agent.graph import bounded, context
from app.services.agent.model import (
    CONTEXT_LIMIT,
    TOKEN_BUDGET,
    BudgetExceeded,
    Grade,
    Model,
    Rewrite,
    Route,
    Support,
    encode,
)
from app.services.agent.service import Providers, get_providers
from app.services.compiler import conflict
from app.services.compiler.worker import run_once
from app.services.retrieval.base import Evidence

BASE = "/api/v1"
Q = "网关的生产超时是多少？"
SOURCE = "网关依赖鉴权服务。生产环境的超时是 30 秒。"


def events(response):
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    result = []
    for block in response.text.strip().split("\n\n"):
        name, data = block.split("\n", 1)
        result.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return result


class Script(Model):
    def __init__(self):
        super().__init__()
        self.intent = "simple_fact"
        self.grades = [True]
        self.answers = [["生产超时为", " 30 秒[1]。"]]
        self.support = []
        self.prompts = []
        self.on_generate = None

    async def decide(self, schema, instruction, data, limit=256):
        self.charge({"prompt_tokens": 9, "completion_tokens": 2})
        if schema is Route:
            return Route(intent=self.intent)
        if schema is Grade:
            return Grade(sufficient=self.grades.pop(0), missing="核对生产环境")
        if schema is Rewrite:
            return Rewrite(query="网关 生产 超时")
        assert schema is Support
        return Support(supported=self.support.pop(0))

    async def generate(self, instruction, data):
        self.prompts.append(data)
        self.charge({"prompt_tokens": 16, "completion_tokens": 5})
        if self.on_generate:
            await self.on_generate()
        for delta in self.answers.pop(0):
            yield delta


async def embed(texts):
    return [[(v - 127) / 128 for v in hashlib.shake_256(s.encode()).digest(1024)] for s in texts]


async def rerank(query, docs, limit):
    return [(i, 1 / (1 + i)) for i in range(limit)]


class KB:
    def __init__(self, client, owner, **flags):
        self.client, self.owner = client, owner
        res = client.post(BASE + "/kbs", headers=owner, json={"name": "M5", **flags})
        assert res.status_code == 201
        self.pid = res.json()["public_id"]

    def add(self, source, title="guide.md"):
        res = self.client.post(
            f"{BASE}/kbs/{self.pid}/documents",
            headers=self.owner,
            files={"file": (title, source.encode())},
        )
        assert res.status_code == 201, res.text
        return res.json()["public_id"]

    def ask(self, **kwargs):
        return events(
            self.client.post(
                BASE + "/chat/query",
                headers=self.owner,
                json={"query": Q, "kb_pids": [self.pid], "mode": "agentic", **kwargs},
            )
        )


@pytest.fixture
def lab(client, accounts, embeddings):
    kb = KB(client, accounts()[1])
    kb.doc = kb.add(SOURCE)
    script = Script()
    app.dependency_overrides[get_providers] = lambda: Providers(lambda: script, embed, rerank)
    return kb, script


def complete(frames):
    names = [n for n, _ in frames]
    assert names[-1] == "done", frames
    order = ["route", "chunks", "token", "citations", "done"]
    assert sorted(names, key=order.index) == names
    assert names.count("chunks") == names.count("citations") == names.count("done") == 1
    assert all(n in names for n in order)
    return {**dict(frames), "answer": "".join(d["delta"] for n, d in frames if n == "token")}


def test_only_source_filename_dots_are_protected():
    titles = ["release.v2.md", "v2.md", "order-runbook.md"]
    answer = "Unsupported. See release.v2.md[1].\norder-runbook.md 的值为 3.5[2]。"
    parts = sentences(answer, titles)
    assert parts == ["Unsupported. ", "See release.v2.md[1].\n", "order-runbook.md 的值为 3.5[2]。"]
    assert [grounded(p, 2) for p in parts] == [False, True, True]
    assert sentences("Unsupported.Next statement[1].", titles) == ["Unsupported.", "Next statement[1]."]


@pytest.mark.parametrize("strict", [True, False])
def test_filename_survives_stream_and_citation_check(lab, conn, strict):
    kb, model = lab
    doc_id, version_id = conn.execute(
        "UPDATE documents SET title='网关运行手册' WHERE public_id=%s RETURNING id,active_version_id",
        (kb.doc,),
    ).fetchone()
    assert doc_id
    conn.execute(
        """UPDATE version_chunks SET loc_meta=loc_meta || '{"source_filename":"guide.md"}'::jsonb
           WHERE version_id=%s""",
        (version_id,),
    )
    answer = "guide.md 记载生产超时为 30 秒[1]。\n"
    model.answers = [[answer]]
    model.support = [[True]]
    result = complete(kb.ask(strict_cite_check=strict))
    [chunk] = result["chunks"]["chunks"]
    assert (chunk["doc_title"], chunk["loc_meta"]["source_filename"]) == ("网关运行手册", "guide.md")
    assert result["answer"] == answer
    assert result["citations"]["cite_check_status"] == "passed"
    assert [s["node"] for s in result["done"]["route_path"]].count("generate") == 1


def test_fast_path_sse_trace_and_isolation(lab, conn, accounts):
    kb, model = lab
    model.grades = []
    model.answers = [["生产超时为 30 秒[1]。\n", "请核对生产环境[1]。"]]
    frames = kb.ask()
    result = complete(frames)
    path = result["done"]["route_path"]
    assert [p["node"] for p in path] == ["pre_acl", "route", "retrieve", "grade", "generate", "cite_check"]
    assert result["route"]["loop_count"] == 0 and result["route"]["intent"] == "simple_fact"
    assert sum(n == "token" for n, _ in frames) == 2
    [chunk] = result["chunks"]["chunks"]
    assert set(chunk) == {
        "ref_no",
        "chunk_id",
        "doc_public_id",
        "doc_title",
        "heading_path",
        "content",
        "loc_meta",
        "score",
    }
    assert chunk["content"] == SOURCE and chunk["doc_public_id"] == kb.doc
    assert result["citations"] == {
        "citations": [{k: chunk[k] for k in ("ref_no", "chunk_id", "doc_public_id", "loc_meta")}],
        "refused": False,
        "cite_check_status": "passed",
    }
    done = result["done"]
    assert done["prompt_tokens"] == 25 and done["completion_tokens"] == 7 and done["latency_ms"] >= 0
    url = f"{BASE}/traces/{done['trace_id']}"
    assert kb.client.get(url, headers=accounts()[1]).status_code == 404
    trace = kb.client.get(url, headers=kb.owner).json()
    assert trace["route_path"] == path and trace["citations_json"] == result["citations"]["citations"]
    assert (
        trace["hydrated_chunk_ids"] == [chunk["chunk_id"]] and trace["prompt_tokens"] == done["prompt_tokens"]
    )
    assert conn.execute(
        "SELECT mode,intent,refused,answer_text FROM query_traces WHERE public_id=%s",
        (done["trace_id"],),
    ).fetchone() == ("agentic", "simple_fact", False, "生产超时为 30 秒[1]。\n请核对生产环境[1]。")
    assert kb.client.delete(f"{BASE}/documents/{kb.doc}", headers=kb.owner).status_code == 200
    assert kb.client.get(url, headers=kb.owner).status_code == 404


def test_simple_fact_without_evidence_refuses_without_rewrite(lab):
    kb, model = lab
    empty = KB(kb.client, kb.owner)
    model.grades = []
    result = complete(empty.ask())
    path = result["done"]["route_path"]
    assert result["route"]["intent"] == "simple_fact" and result["route"]["loop_count"] == 0
    assert [p["node"] for p in path] == ["pre_acl", "route", "retrieve", "grade"]
    assert result["citations"]["refused"] and result["citations"]["citations"] == []
    assert result["chunks"]["chunks"] == [] and not model.prompts
    assert (model.prompt_tokens, model.completion_tokens) == (9, 2)  # Only the route decision.


@pytest.mark.parametrize("supported,status", [([True, False], "stripped"), ([False, False], "refused")])
def test_max_legal_path_and_fallback(lab, supported, status):
    kb, model = lab
    model.intent = "multi_hop"
    model.grades = [False, False, True]
    model.answers = [["幻觉[99]。"], ["网关超时 30 秒[1]。", "天空是绿色[1]。"]]
    model.support = [supported]
    frames = kb.ask(strict_cite_check=True)
    result = complete(frames)
    path = result["done"]["route_path"]
    assert len(path) == 14 and [p["node"] for p in path].count("generate") == 2
    assert [p["loop_count"] for p in path if p["node"] == "rewrite"] == [1, 2]
    assert [d["loop_count"] for n, d in frames if n == "route"] == [0, 1, 2]
    assert all(p["sources"] == ["vector", "fts"] for p in path if p["node"] == "retrieve")
    assert "幻觉" not in result["answer"] and "绿色" not in result["answer"]
    assert result["citations"]["cite_check_status"] == status
    assert result["citations"]["refused"] == (status == "refused")
    assert bool(result["citations"]["citations"]) == (status == "stripped")


def test_rewrite_limit_retains_evidence_for_generation(lab):
    kb, model = lab
    model.intent = "multi_hop"
    model.grades = [False, False]
    model.support = [[True]]
    result = complete(kb.ask(query="Oriole 内部服务的生产超时如何核对？", strict_cite_check=True))
    assert not result["citations"]["refused"] and result["citations"]["citations"]
    nodes = [p["node"] for p in result["done"]["route_path"]]
    assert nodes.count("rewrite") == 2 and nodes[-2:] == ["generate", "cite_check"]
    assert result["done"]["route_path"][-3]["final_evidence"]


def test_route_budget_falls_back_to_lookup_for_unknown_service(lab, monkeypatch):
    kb, model = lab
    decide = model.decide

    async def uncertain(schema, instruction, data, limit=256):
        if schema is Route:
            raise BudgetExceeded
        return await decide(schema, instruction, data, limit)

    monkeypatch.setattr(model, "decide", uncertain)
    result = complete(kb.ask(query="Oriole 的运行手册如何描述超时？"))
    assert result["route"]["intent"] == "simple_fact"
    assert result["chunks"]["chunks"] and result["citations"]["citations"]


def test_rewrite_limit_without_evidence_and_explicit_smalltalk(lab):
    kb, model = lab
    empty = KB(kb.client, kb.owner)
    model.intent = "multi_hop"
    result = complete(empty.ask())
    assert result["citations"]["refused"] and not model.prompts
    model.intent = "out_of_scope"
    result = complete(kb.ask(query="你好，聊聊天吧"))
    assert result["chunks"]["chunks"] == [] and result["route"]["sources"] == []
    assert [p["node"] for p in result["done"]["route_path"]] == ["pre_acl", "route"]


def test_acl_before_model_and_live_recheck_after_generation(lab, accounts, conn):
    kb, model = lab
    other = KB(kb.client, accounts()[1])
    denied = kb.client.post(
        BASE + "/chat/query", headers=kb.owner, json={"kb_pids": [kb.pid, other.pid], "query": Q}
    )
    assert denied.status_code == 403 and model.used == 0

    async def retire():
        res = await anyio.to_thread.run_sync(
            lambda: kb.client.delete(f"{BASE}/documents/{kb.doc}", headers=kb.owner)
        )
        assert res.status_code == 200

    model.on_generate = retire
    frames = kb.ask()
    assert frames[-1][0] == "error" and frames[-1][1]["code"] == "EVIDENCE_CHANGED"
    assert not any(n in ("token", "done", "citations") for n, _ in frames)
    assert not conn.execute(
        "SELECT id FROM query_traces WHERE allowed_kb_ids @> ARRAY[(SELECT id FROM "
        "knowledge_bases WHERE public_id=%s)]",
        (kb.pid,),
    ).fetchall()


def test_context_and_provider_budget_caps(monkeypatch):
    from dataclasses import replace
    from types import SimpleNamespace

    from pydantic import SecretStr

    from app.services.agent import model as model_module

    source = "原文" * 300
    hits = [Evidence(i, 1, "doc_1", "手册", "", source, {}, 1.0) for i in range(10)]
    hints = ["此属性有待核对的差异。"]
    selected = bounded(hits, hints)
    assert 0 < len(selected) < len(hits)
    assert len(encode(context(selected, hints)).encode()) <= CONTEXT_LIMIT
    assert all(h.content == source for h in selected)
    oversized = replace(hits[0], doc_title="文" * (CONTEXT_LIMIT // 3 + 1))
    assert bounded([oversized, hits[1]], hints) == [hits[1]]
    settings = SimpleNamespace(llm_base_url="https://example.invalid", llm_api_key=SecretStr("fixture"))
    monkeypatch.setattr(model_module, "get_settings", lambda: settings)
    model = Model(prompt_tokens=TOKEN_BUDGET - 500)
    _, _, body = model.request("answer", {"query": source[:150]}, 800)
    output_limit = body.pop("max_tokens")
    input_bytes = len(encode(body).encode())
    assert input_bytes > 500
    assert output_limit == 500 - (input_bytes + 1) // 2 - 64
    short = replace(hits[0], content="值为 3", doc_title="a.md")
    long = replace(short, doc_title="文" * 40 + "a.md")
    small_request = model.request("answer", context([short], []), 800)[2]
    large_request = model.request("answer", context([long], []), 800)[2]
    assert small_request["max_tokens"] - large_request["max_tokens"] == 60
    with pytest.raises(BudgetExceeded):
        model.request("answer", {"query": source}, 800)


def test_budget_refuses_before_generation(lab, monkeypatch):
    kb, model = lab
    model.intent = "multi_hop"
    decide = model.decide

    async def exhausted(schema, instruction, data, limit=256):
        if schema is Grade:
            raise BudgetExceeded
        return await decide(schema, instruction, data, limit)

    monkeypatch.setattr(model, "decide", exhausted)
    result = complete(kb.ask())
    assert result["citations"]["refused"] and not model.prompts
    assert [p["node"] for p in result["done"]["route_path"]] == ["pre_acl", "route", "retrieve", "grade"]


def test_revoke_after_first_wire_delta(lab, accounts, monkeypatch):
    kb, model = lab
    email, viewer = accounts()
    members = f"{BASE}/kbs/{kb.pid}/members"
    assert (
        kb.client.post(members, headers=kb.owner, json={"email": email, "role": "viewer"}).status_code == 200
    )

    async def run():
        delivered = asyncio.Event()
        frames = []

        async def generation(instruction, data):
            yield "网关超时 30 秒[1]。\n"
            # The HTTP client must receive the first delta before generation can finish.
            await asyncio.wait_for(delivered.wait(), 5)
            res = await anyio.to_thread.run_sync(
                lambda: kb.client.request("DELETE", members, headers=kb.owner, json={"email": email})
            )
            assert res.status_code == 200
            yield "撤权后的机密[1]。\n"

        monkeypatch.setattr(model, "generate", generation)
        body = json.dumps({"query": Q, "kb_pids": [kb.pid]}).encode()
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.4"},
            "scheme": "http",
            "method": "POST",
            "path": BASE + "/chat/query",
            "query_string": b"",
            "http_version": "1.1",
            "headers": [
                (b"authorization", viewer["Authorization"].encode()),
                (b"content-type", b"application/json"),
            ],
        }

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message):
            payload = message.get("body", b"").decode()
            if payload:
                frames.append(payload)
                if payload.startswith("event: token"):
                    delivered.set()

        await asyncio.wait_for(app(scope, receive, send), 12)
        assert delivered.is_set() and frames[-1].startswith("event: error")
        assert "FORBIDDEN_KB" in frames[-1] and "撤权后的机密" not in "".join(frames)
        assert not any(f.startswith("event: done") for f in frames)

    kb.client.portal.call(run)


def test_compare_baselines(lab, request):
    kb, model = lab
    engine = get_engine().sync_engine
    auth_connections = []
    closed_at_generation = []
    closed_at_trace_read = []

    def observe_query(conn, cursor, statement, parameters, context, executemany):
        if "FROM users" in statement:
            auth_connections.append(conn)
        elif "FROM query_traces" in statement:
            closed_at_trace_read.append(auth_connections[-1].closed)

    async def observe_generation():
        closed_at_generation.append(auth_connections[-1].closed)

    event.listen(engine, "after_cursor_execute", observe_query)
    request.addfinalizer(lambda: event.remove(engine, "after_cursor_execute", observe_query))
    model.on_generate = observe_generation
    model.answers *= 2
    response = kb.client.post(
        BASE + "/chat/compare",
        headers=kb.owner,
        json={"query": Q, "kb_pids": [kb.pid], "modes": ["naive", "hybrid"]},
    )
    assert response.status_code == 200, response.text
    left, right = response.json().values()
    assert (left["mode"], right["mode"]) == ("naive", "hybrid") and left["trace_id"] != right["trace_id"]
    assert left["citations"] == right["citations"] and left["answer"] == right["answer"]
    for side in (left, right):
        [chunk] = side["chunks"]
        [citation] = side["citations"]
        assert side["hydrated_chunk_ids"] == [chunk["chunk_id"]]
        assert {key: chunk[key] for key in citation} == citation
        assert chunk["doc_public_id"] == kb.doc and chunk["content"] == SOURCE
    assert len(auth_connections) == 1 and closed_at_generation == [True, True]
    trace = kb.client.get(f"{BASE}/traces/{left['trace_id']}", headers=kb.owner)
    assert trace.status_code == 200
    assert len(auth_connections) == 2 and closed_at_trace_read == [True]


def test_compare_withdrawn_evidence_returns_no_partial_answer(lab):
    kb, model = lab
    model.answers *= 2

    async def retire_on_second_answer():
        if len(model.prompts) == 2:
            response = await anyio.to_thread.run_sync(
                lambda: kb.client.delete(f"{BASE}/documents/{kb.doc}", headers=kb.owner)
            )
            assert response.status_code == 200

    model.on_generate = retire_on_second_answer
    response = kb.client.post(
        BASE + "/chat/compare",
        headers=kb.owner,
        json={"query": Q, "kb_pids": [kb.pid], "modes": ["naive", "hybrid"]},
    )
    assert response.status_code == 409 and response.json()["code"] == "EVIDENCE_CHANGED"
    assert "left" not in response.json() and SOURCE not in response.text


def test_deep_hydration_and_non_citable_hints(client, accounts, conn, test_schema, embeddings, monkeypatch):
    import psycopg

    kb = KB(client, accounts()[1], enable_graph=True, enable_wiki=True)

    async def judge(old, new):
        return Decision(verdict="hard_conflict", scope_compatible=True, reason="不同超时")

    monkeypatch.setattr(conflict, "judge", judge)

    async def extract(s):
        return {
            "entities": [{"name": k, "aliases": [], "entity_type": "service"} for k in ["网关", "鉴权"]],
            "relations": [{"src": "网关", "dst": "鉴权", "rel_type": "依赖", "evidence_quote": s}],
            "claims": [
                {
                    "subject": "网关",
                    "attribute": "超时",
                    "value": "30s" if "30" in s else "90s",
                    "scope_condition": "生产",
                    "effective_date": None,
                    "evidence_quote": s,
                }
            ],
        }

    async def work():
        async with AsyncSession(get_engine()) as db:
            return await run_once(db, extractor=extract, embed=embed)

    originals = {
        "网关依赖鉴权，生产超时 30 秒。": "gateway-a.md",
        "网关依赖鉴权，生产超时 90 秒。": "gateway-b.md",
    }
    with psycopg.connect(test_schema) as guard:
        guard.execute("SELECT id FROM ingestion_jobs WHERE status IN ('running','pending') FOR UPDATE")
        for s, title in originals.items():
            kb.add(s, title)
            assert client.portal.call(work)
    script = Script()
    script.intent = "multi_hop"
    script.answers = [["此提示说 75 秒[3]。"], ["网关的资料记录了超时[1]。"]]
    script.support = [[True]]
    app.dependency_overrides[get_providers] = lambda: Providers(lambda: script, embed, rerank)
    result = complete(kb.ask())
    assert result["route"]["sources"] == ["vector", "fts", "graph", "wiki"]
    assert [p["status"] for p in result["done"]["route_path"] if p["node"] == "cite_check"] == [
        "retry",
        "passed",
    ]
    assert {r["content"] for r in result["chunks"]["chunks"]} == originals.keys()
    assert "75" not in result["answer"]
    for prompt in script.prompts:
        assert {r["content"]: r["doc_title"] for r in prompt["original_chunks"]} == originals
        assert all(h.startswith("<nav_hint>") for h in prompt["navigation"]) and prompt["navigation"]
        assert [r["ref_no"] for r in prompt["original_chunks"]] == [1, 2]


@pytest.mark.live_llm
def test_live_agent_chat(request, client, accounts):
    if request.config.getoption("markexpr").strip() != "live_llm":
        pytest.skip("实网问答请显式选择 -m live_llm")
    kb = KB(client, accounts()[1])
    kb.add("运维手册规定，网关的生产环境请求超时为 30 秒。")
    result = complete(kb.ask(strict_cite_check=True))
    assert not result["citations"]["refused"] and result["citations"]["citations"]
    assert "30" in result["answer"] and result["done"]["prompt_tokens"] > 0
