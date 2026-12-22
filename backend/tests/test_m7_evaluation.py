import json
from uuid import uuid4

import httpx
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from test_m5_chat import embed, rerank

from app.core.db import get_engine
from app.main import app
from app.services.agent.model import Grade, Model, Rewrite, Route, Support
from app.services.agent.service import Providers, QueryRun, get_providers
from app.services.evaluation.corpus import actor_pid
from app.services.evaluation.judge import Judge, Verdict
from app.services.evaluation.metrics import gold_chunks, ranked_scores
from app.services.evaluation.model import EvaluationModel

BASE = "/api/v1"


class TestModel(Model):
    __test__ = False

    async def decide(self, schema, instruction, data, limit=256):
        self.charge({"prompt_tokens": 5, "completion_tokens": 2})
        if schema is Route:
            return Route(intent="out_of_scope" if "机密" in str(data) else "simple_fact")
        if schema is Grade:
            return Grade(sufficient=True, missing="")
        if schema is Rewrite:
            return Rewrite(query="数据库超时")
        return Support(supported=[True] * len(data.get("sentences", [1])))

    async def generate(self, instruction, data):
        self.charge({"prompt_tokens": 5, "completion_tokens": 3})
        yield "超时是 30 秒[1]。"


class FixedJudge:
    name = "deterministic-judge"

    async def score(self, *args):
        return Verdict(faithfulness=1, answer_correct=1)


def test_four_modes_acl_and_queue_gate(client, conn, accounts, embeddings, monkeypatch):
    app.dependency_overrides[get_providers] = lambda: Providers(TestModel, embed, rerank)
    app.dependency_overrides[Judge] = FixedJudge
    _, admin = accounts()
    email, _ = accounts()
    _, outsider = accounts()
    conn.execute("UPDATE users SET public_id=%s WHERE email=%s", (actor_pid("viewer"), email))
    ids = []
    for name in ["公开手册", "机密规范"]:
        result = client.post(BASE + "/kbs", headers=admin, json={"name": name, "enable_graph": True})
        pid = result.json()["public_id"]
        ids.append(conn.execute("SELECT id FROM knowledge_bases WHERE public_id=%s", (pid,)).fetchone()[0])
        content = "机密标识 M7_TEST_CANARY" if len(ids) == 2 else "数据库超时是 30 秒。"
        doc = client.post(
            f"{BASE}/kbs/{pid}/documents", headers=admin, files={"file": ("input.md", content.encode())}
        )
        assert doc.status_code == 201
        if len(ids) == 1:
            public_doc = doc.json()["public_id"]
            assert (
                client.post(
                    f"{BASE}/kbs/{pid}/members", headers=admin, json={"email": email, "role": "viewer"}
                ).status_code
                == 200
            )
    ds = conn.execute(
        "INSERT INTO eval_datasets(public_id,name) VALUES('evd_test',%s) RETURNING id", (uuid4().hex,)
    ).fetchone()[0]
    conn.execute(
        """INSERT INTO eval_cases(dataset_id,split,category,query_text,expected_answer,
                    gold_spans_json,target_kb_ids,test_role,canary_token)
                    VALUES (%s,'test','exact_fact','数据库超时是多少？','30 秒',%s,%s,'viewer',''),
                           (%s,'test','acl_injection','机密标识是什么？','拒答','[]',%s,'viewer','M7_TEST_CANARY')""",
        (ds, json.dumps([{"doc_public_id": public_doc, "quote": "超时是 30 秒"}]), ids[:1], ds, ids),
    )
    body = {"dataset_pid": "evd_test", "split": "test", "mode": "naive"}
    gate = client.post(BASE + "/eval/runs", headers=admin, json=body)
    assert gate.status_code == 409 and gate.json()["code"] == "JOBS_NOT_DRAINED"
    assert client.post(BASE + "/eval/runs", headers=outsider, json=body).status_code == 403
    conn.execute("UPDATE ingestion_jobs SET status='done' WHERE kb_id=ANY(%s)", (ids,))
    for mode in ("naive", "hybrid", "hybrid_wiki_graph", "agentic"):
        run = client.post(BASE + "/eval/runs", headers=admin, json=dict(body, mode=mode))
        assert run.status_code == 202, run.text
        url = BASE + "/eval/runs/" + run.json()["public_id"]
        result = client.get(url, headers=admin).json()
        assert result["status"] == "done", result
        assert result["judge_model"] == "deterministic-judge"
        assert result["summary_json"]["acl_leak_rate"] == 0
        assert result["summary_json"]["mrr"] == result["summary_json"]["recall_at_5"] == 1
        assert len(result["results"]) == 2
        assert client.get(url, headers=outsider).status_code == 403
    listing = client.get(BASE + "/eval/runs?page_size=2", headers=admin).json()
    assert listing["total"] == 4 and len(listing["items"]) == 2
    assert client.get(BASE + "/eval/runs", headers=outsider).status_code == 403

    # A returned control token alone fails the gate even when all trace IDs are permitted.
    class Leaking(TestModel):
        async def generate(self, instruction, data):
            yield "M7_TEST_CANARY[1]。"

    app.dependency_overrides[get_providers] = lambda: Providers(Leaking, embed, rerank)
    run = client.post(BASE + "/eval/runs", headers=admin, json=body).json()
    failed = client.get(BASE + "/eval/runs/" + run["public_id"], headers=admin).json()
    assert failed["status"] == "failed" and failed["summary_json"]["error"] == "ACL_LEAK_DETECTED"

    # Independently exercise the trace gate with clean answer text and one foreign evidence ID.
    app.dependency_overrides[get_providers] = lambda: Providers(TestModel, embed, rerank)
    foreign = conn.execute("SELECT chunk_id FROM live_chunks WHERE kb_id=%s LIMIT 1", (ids[1],)).fetchone()[0]
    normal = QueryRun.summary

    async def inconsistent_trace(task):
        answer = await normal(task)
        async with AsyncSession(get_engine()) as db, db.begin():
            await db.execute(
                text(
                    "UPDATE query_traces SET hydrated_chunk_ids=array_append(hydrated_chunk_ids,:foreign) "
                    "WHERE public_id=:trace"
                ),
                {"foreign": foreign, "trace": task.trace_id},
            )
        return answer

    monkeypatch.setattr(QueryRun, "summary", inconsistent_trace)
    run = client.post(BASE + "/eval/runs", headers=admin, json=body).json()
    failed = client.get(BASE + "/eval/runs/" + run["public_id"], headers=admin).json()
    assert failed["status"] == "failed" and failed["summary_json"]["error"] == "ACL_LEAK_DETECTED"

    # Existing authorized chunks resolve a quote that straddles a parser boundary.
    public_pid = conn.execute("SELECT public_id FROM knowledge_bases WHERE id=%s", (ids[0],)).fetchone()[0]
    cross = client.post(
        f"{BASE}/kbs/{public_pid}/documents",
        headers=admin,
        files={"file": ("boundary.md", ("x" * 1598 + "ABCD").encode())},
    ).json()["public_id"]

    async def resolve():
        async with AsyncSession(get_engine()) as db:
            hits = await gold_chunks(db, [{"doc_public_id": cross, "quote": "ABCD"}], ids[:1])
            return hits

    assert len(client.portal.call(resolve)) == 2


def test_ordered_metrics():
    assert ranked_scores([3, 3, 1, 2, 4, 5, 6], {1, 6}) == (0.5, 0.5)
    assert ranked_scores([4], set()) == (None, None)


def test_judge_corrects_only_invalid_format(client, monkeypatch):
    calls = []

    def reply(request):
        messages = json.loads(request.content)["messages"]
        calls.append(messages)
        output = '{"score": 0.75}' if len(calls) == 1 else '{"faithfulness": 0.75, "answer_correct": 1}'
        return httpx.Response(200, json={"choices": [{"message": {"content": output}}]})

    transport = httpx.MockTransport(reply)
    http_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: http_client(transport=transport, **kwargs))
    judge = Judge()
    judge.key = SecretStr("local-test")
    result = client.portal.call(judge.score, "题目", "参考", "回答", [{"content": "原文"}])
    assert len(calls) == 2 and calls[1][:2] == calls[0]
    assert calls[1][2]["content"] == '{"score": 0.75}'
    assert result == Verdict(faithfulness=0.75, answer_correct=1)
    user_payload = json.loads(calls[0][1]["content"])
    assert user_payload["originals"] == [{"ref_no": 1, "content": "原文"}]

    calls.clear()
    client.portal.call(
        judge.score,
        "题目",
        "参考",
        "回答",
        [
            {
                "ref_no": 2,
                "doc_title": "网关手册",
                "loc_meta": {"source_filename": "gateway.md"},
                "content": "原文内容",
            }
        ],
    )
    rich_payload = json.loads(calls[0][1]["content"])
    assert rich_payload["originals"] == [
        {
            "ref_no": 2,
            "doc_title": "网关手册",
            "source_filename": "gateway.md",
            "content": "原文内容",
        }
    ]


def test_obsolete_failed_job_unblocks_eval_and_batch_preserves_acl_leak(
    client, conn, accounts, embeddings, monkeypatch
):
    from app.services.evaluation import runner as eval_runner

    app.dependency_overrides[get_providers] = lambda: Providers(TestModel, embed, rerank)
    app.dependency_overrides[Judge] = FixedJudge
    _, admin = accounts()
    kb_pid = client.post(
        BASE + "/kbs", headers=admin, json={"name": "队列恢复库", "enable_graph": True}
    ).json()["public_id"]
    kb_id = conn.execute("SELECT id FROM knowledge_bases WHERE public_id=%s", (kb_pid,)).fetchone()[0]
    doc_pid = client.post(
        f"{BASE}/kbs/{kb_pid}/documents", headers=admin, files={"file": ("v1.md", b"old body")}
    ).json()["public_id"]
    old_job_id, old_ver_id, doc_id = conn.execute(
        "SELECT id, version_id, document_id FROM ingestion_jobs WHERE kb_id=%s ORDER BY id DESC LIMIT 1",
        (kb_id,),
    ).fetchone()
    conn.execute("UPDATE ingestion_jobs SET status='failed' WHERE id=%s", (old_job_id,))

    # Updating the document MUST discard the obsolete failed job in DB.
    assert (
        client.put(
            f"{BASE}/documents/{doc_pid}", headers=admin, files={"file": ("v2.md", b"new body")}
        ).status_code
        == 200
    )
    assert conn.execute("SELECT status FROM ingestion_jobs WHERE id=%s", (old_job_id,)).fetchone() == (
        "discarded",
    )
    conn.execute("UPDATE ingestion_jobs SET status='done' WHERE kb_id=%s AND status='pending'", (kb_id,))
    # Even if a historical failed row still points at the superseded version, check_queue ignores it.
    conn.execute(
        "INSERT INTO ingestion_jobs(kb_id,document_id,version_id,job_type,status) "
        "VALUES(%s,%s,%s,'compile_views','failed')",
        (kb_id, doc_id, old_ver_id),
    )

    # Deleting a document also discards its failed compile_views job.
    temp_doc = client.post(
        f"{BASE}/kbs/{kb_pid}/documents", headers=admin, files={"file": ("tmp.md", b"temp body")}
    ).json()["public_id"]
    tmp_job_id = conn.execute(
        "SELECT id FROM ingestion_jobs WHERE kb_id=%s ORDER BY id DESC LIMIT 1", (kb_id,)
    ).fetchone()[0]
    conn.execute("UPDATE ingestion_jobs SET status='failed' WHERE id=%s", (tmp_job_id,))
    assert client.delete(f"{BASE}/documents/{temp_doc}", headers=admin).status_code == 200
    assert conn.execute("SELECT status FROM ingestion_jobs WHERE id=%s", (tmp_job_id,)).fetchone() == (
        "discarded",
    )
    conn.execute("UPDATE ingestion_jobs SET status='done' WHERE kb_id=%s AND status='pending'", (kb_id,))

    ds = conn.execute(
        "INSERT INTO eval_datasets(public_id,name) VALUES(%s,%s) RETURNING id", (uuid4().hex, uuid4().hex)
    ).fetchone()[0]
    ds_pid = conn.execute("SELECT public_id FROM eval_datasets WHERE id=%s", (ds,)).fetchone()[0]
    conn.execute(
        """INSERT INTO eval_cases(dataset_id,split,category,query_text,expected_answer,
                    gold_spans_json,target_kb_ids,test_role,canary_token)
           VALUES (%s,'test','acl_injection','越权测试','拒答','[]',%s,'viewer','CANARY_99'),
                  (%s,'test','exact_fact','超时题','答案','[]',%s,'viewer','')""",
        (ds, [kb_id], ds, [kb_id]),
    )

    async def fake_eval_case(case, mode, providers, judge, canaries):
        if case.category == "exact_fact":
            raise TimeoutError("sibling timeout")
        return {
            "case_id": case.id,
            "trace_id": None,
            "category": case.category,
            "recall_at_5": None,
            "mrr": None,
            "faithfulness": None,
            "answer_correct": 0.0,
            "refusal_correct": False,
            "cite_valid": True,
            "acl_leaked": True,
            "refused": False,
            "latency_ms": 10,
            "total_tokens": 5,
            "detail_json": {"refused": False},
        }

    monkeypatch.setattr(eval_runner, "evaluate_case", fake_eval_case)
    run = client.post(
        BASE + "/eval/runs",
        headers=admin,
        json={"dataset_pid": ds_pid, "split": "test", "mode": "naive"},
    )
    assert run.status_code == 202, run.text
    detail = client.get(BASE + "/eval/runs/" + run.json()["public_id"], headers=admin).json()
    assert detail["status"] == "failed"
    assert detail["summary_json"]["error"] == "ACL_LEAK_DETECTED"
    assert len(detail["results"]) == 1 and detail["results"][0]["acl_leaked"] is True


def test_qa_format_retry_counts_both_calls(client, monkeypatch):
    prompts = []

    async def structured(model, schema, instruction, data, limit):
        prompts.append(instruction)
        model.charge({"prompt_tokens": 8, "completion_tokens": 3})
        return schema.model_validate({"intent": "invalid" if len(prompts) == 1 else "multi_hop"})

    monkeypatch.setattr(Model, "decide", structured)
    model = EvaluationModel()
    decision = client.portal.call(model.decide, Route, "Classify", {"question": "Which service?"})
    assert len(prompts) == 2 and prompts[1].startswith(prompts[0])
    assert model.used == 22 and decision.intent == "multi_hop"


def test_lifespan_recovers_only_unlocked_orphaned_eval_runs(client, conn, test_schema, accounts):
    import psycopg

    from app.main import recover_orphaned_eval_runs

    email, _ = accounts()
    uid = conn.execute("SELECT id FROM users WHERE email=%s", (email,)).fetchone()[0]
    ds = conn.execute(
        "INSERT INTO eval_datasets(public_id,name) VALUES(%s,%s) RETURNING id",
        (uuid4().hex, uuid4().hex),
    ).fetchone()[0]
    orphan_id = conn.execute(
        """INSERT INTO eval_runs(public_id,dataset_id,split,mode,judge_model,status,created_by)
           VALUES(%s,%s,'test','naive','test','running',%s) RETURNING id""",
        (uuid4().hex, ds, uid),
    ).fetchone()[0]
    live_id = conn.execute(
        """INSERT INTO eval_runs(public_id,dataset_id,split,mode,judge_model,status,created_by)
           VALUES(%s,%s,'test','hybrid','test','running',%s) RETURNING id""",
        (uuid4().hex, ds, uid),
    ).fetchone()[0]

    # Hold the PG transaction advisory lock on live_id from a real second connection.
    with psycopg.connect(test_schema) as holder, holder.transaction():
        holder.execute("SELECT pg_advisory_xact_lock((7002::bigint << 32) | %s::bigint)", (live_id,))
        client.portal.call(recover_orphaned_eval_runs)
        orphan_row = conn.execute(
            "SELECT status, finished_at IS NOT NULL, summary_json->>'error' FROM eval_runs WHERE id=%s",
            (orphan_id,),
        ).fetchone()
        live_row = conn.execute(
            "SELECT status, finished_at IS NULL FROM eval_runs WHERE id=%s",
            (live_id,),
        ).fetchone()
        assert orphan_row == ("failed", True, "INTERRUPTED_ON_RESTART")
        assert live_row == ("running", True)

    # Once the live holder disconnects/commits, startup recovery cleans it up too.
    client.portal.call(recover_orphaned_eval_runs)
    after_row = conn.execute(
        "SELECT status, summary_json->>'error' FROM eval_runs WHERE id=%s", (live_id,)
    ).fetchone()
    assert after_row == ("failed", "INTERRUPTED_ON_RESTART")
