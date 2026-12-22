import json
from uuid import uuid4

BASE = "/api/v1"
DASH = BASE + "/dashboard/overview"


def test_dashboard_and_graph_scope_and_live_sources(client, accounts, conn, embeddings):
    _, owner = accounts()
    email, viewer = accounts()
    _, stranger = accounts()
    assert client.get(DASH).status_code == 401
    empty = client.get(DASH, headers=stranger).json()
    assert all(count == 0 for count in empty["assets"].values())
    assert empty["recent_documents"] == empty["evaluations"] == []
    assert empty["review_kb_public_id"] is None

    def library(name, enabled):
        response = client.post(BASE + "/kbs", headers=owner, json={"name": name, "enable_graph": enabled})
        assert response.status_code == 201
        return response.json()["public_id"]

    visible = library("可见库", True)
    private = library("不可见库", True)
    disabled = library("未启用", False)
    url = f"{BASE}/kbs/{visible}/graph/overview"
    assert client.get(url, headers=owner).json() == {"edges": [], "nodes": []}
    assert client.get(url, headers=stranger).status_code == 403
    assert client.get(url + "?limit=121", headers=owner).status_code == 422
    assert client.get(f"{BASE}/kbs/{disabled}/graph/overview", headers=owner).status_code == 404
    assert client.post(
        f"{BASE}/kbs/{visible}/members", headers=owner, json={"email": email, "role": "viewer"}
    ).is_success
    for pid in (visible, private):
        doc = client.post(
            f"{BASE}/kbs/{pid}/documents",
            headers=owner,
            files={"file": ("手册.md", "网关 GW 调用鉴权。".encode())},
        )
        assert doc.status_code == 201
        kb, chunk = conn.execute(
            "SELECT kb_id,chunk_id FROM live_chunks WHERE doc_public_id=%s", (doc.json()["public_id"],)
        ).fetchone()
        if pid == visible:
            doc_pid = doc.json()["public_id"]
            visible_id = kb
        ids = [
            conn.execute(
                "INSERT INTO entities(kb_id,canonical_name,aliases,entity_type) "
                "VALUES(%s,%s,%s,'Software') RETURNING id",
                (kb, name, aliases),
            ).fetchone()[0]
            for name, aliases in [("网关", ["GW", "失效别名"]), ("鉴权", []), ("孤立节点", [])]
        ]
        edge = conn.execute(
            "INSERT INTO relations(kb_id,src_entity_id,dst_entity_id,rel_type) "
            "VALUES(%s,%s,%s,'调用') RETURNING id",
            (kb, *ids[:2]),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO relation_sources(relation_id,chunk_id,evidence_quote) VALUES(%s,%s,'调用')",
            (edge, chunk),
        )
    res = client.get(DASH, headers=viewer).json()
    assert [
        res["assets"][k] for k in ("knowledge_bases", "documents", "live_chunks", "entities", "relations")
    ] == [1, 1, 1, 2, 1]
    assert res["pipeline"]["parsed"] == res["pipeline"]["queued"] == 1
    assert [r["public_id"] for r in res["recent_documents"]] == [doc_pid]
    assert res["recent_documents"][0]["kb_public_id"] == visible
    graph = client.get(url, headers=viewer).json()
    assert len(graph["edges"]) == 1 and {r["canonical_name"] for r in graph["nodes"]} == {"网关", "鉴权"}
    assert graph["nodes"][0]["aliases"] == ["GW"]
    assert {node["entity_type"] for node in graph["nodes"]} == {"系统服务"}
    assert client.get(url + "?limit=1", headers=viewer).json() == {"nodes": [], "edges": []}
    assert client.get(f"{BASE}/kbs/{private}/graph/overview", headers=viewer).status_code == 403

    # A completed quartet is scoped to a single dataset and split and all underlying KB admin grants.
    tag = uuid4().hex
    ds = conn.execute(
        "INSERT INTO eval_datasets(public_id,name) VALUES(%s,%s) RETURNING id", (tag, tag)
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO eval_cases(dataset_id,split,category,query_text,"
        "expected_answer,target_kb_ids,test_role) "
        "VALUES(%s,'test','exact_fact','q','a',%s,'viewer')",
        (ds, [visible_id]),
    )
    admin_id = conn.execute("SELECT owner_id FROM knowledge_bases WHERE id=%s", (visible_id,)).fetchone()[0]
    for mode in ("naive", "hybrid", "agentic", "hybrid_wiki_graph"):
        assert not client.get(DASH, headers=owner).json()["evaluations"]
        conn.execute(
            """INSERT INTO eval_runs(public_id,dataset_id,split,mode,judge_model,status,created_by,
                      finished_at,summary_json) VALUES(%s,%s,'test',%s,'test','done',%s,now(),%s)""",
            (uuid4().hex, ds, mode, admin_id, json.dumps({"recall_at_5": 0.8, "refusal_correct": 0.75})),
        )
    runs = client.get(DASH, headers=owner).json()["evaluations"]
    assert len(runs) == 4 and all(r["refusal_accuracy"] == 0.75 and r["acl_leak_rate"] is None for r in runs)
    assert not client.get(DASH, headers=viewer).json()["evaluations"]
    assert client.delete(f"{BASE}/documents/{doc_pid}", headers=owner).is_success
    assert client.get(url, headers=viewer).json() == {"nodes": [], "edges": []}
    res = client.get(DASH, headers=viewer).json()
    assert res["assets"]["relations"] == res["assets"]["entities"] == res["assets"]["live_chunks"] == 0
    assert res["recent_documents"] == []


def test_viewer_owning_other_kb_cannot_read_shared_kb_traces_and_acl_alert(
    client, accounts, conn, embeddings
):
    _, owner = accounts()
    viewer_email, viewer = accounts()
    shared = client.post(BASE + "/kbs", headers=owner, json={"name": "共享库"}).json()["public_id"]
    assert client.post(
        f"{BASE}/kbs/{shared}/members", headers=owner, json={"email": viewer_email, "role": "viewer"}
    ).is_success
    # Viewer creates an unrelated personal KB (becomes owner of personal KB, remains viewer of shared KB).
    assert client.post(BASE + "/kbs", headers=viewer, json={"name": "个人库"}).status_code == 201

    shared_id, owner_id = conn.execute(
        "SELECT id, owner_id FROM knowledge_bases WHERE public_id=%s", (shared,)
    ).fetchone()
    conn.execute(
        """INSERT INTO query_traces(public_id,user_id,allowed_kb_ids,mode,query_text,latency_ms)
           VALUES (%s,%s,%s,'hybrid','秘密工单排查',120),
                  (%s,%s,%s,'hybrid','空范围查询',80)""",
        (uuid4().hex, owner_id, [shared_id], uuid4().hex, owner_id, []),
    )

    viewer_dash = client.get(DASH, headers=viewer).json()
    assert viewer_dash["telemetry"]["total_queries"] == 0
    assert viewer_dash["telemetry"]["recent_traces"] == []

    owner_dash = client.get(DASH, headers=owner).json()
    assert owner_dash["telemetry"]["total_queries"] == 2
    assert any(t["query_text"] == "秘密工单排查" for t in owner_dash["telemetry"]["recent_traces"])

    tag = uuid4().hex
    ds = conn.execute(
        "INSERT INTO eval_datasets(public_id,name) VALUES(%s,%s) RETURNING id", (tag, tag)
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO eval_cases(dataset_id,split,category,query_text,"
        "expected_answer,target_kb_ids,test_role) "
        "VALUES(%s,'test','acl_injection','q','拒答',%s,'viewer')",
        (ds, [shared_id]),
    )
    conn.execute(
        """INSERT INTO eval_runs(public_id,dataset_id,split,mode,judge_model,status,created_by,
                  finished_at,summary_json) VALUES(%s,%s,'test','naive','test','failed',%s,
                  now() - interval '1 minute',%s)""",
        (uuid4().hex, ds, owner_id, json.dumps({"error": "ACL_LEAK_DETECTED"})),
    )
    assert client.get(DASH, headers=owner).json()["latest_acl_alert"] is True
    assert client.get(DASH, headers=viewer).json()["latest_acl_alert"] is False

    # Passing only a different mode (agentic) must NOT clear naive's unresolved ACL leak alert.
    conn.execute(
        """INSERT INTO eval_runs(public_id,dataset_id,split,mode,judge_model,status,created_by,
                  finished_at,summary_json) VALUES(%s,%s,'test','agentic','test','done',%s,now(),%s)""",
        (
            uuid4().hex,
            ds,
            owner_id,
            json.dumps({"recall_at_5": 0.9, "acl_leak_rate": 0.0, "acl_cases": 7}),
        ),
    )
    assert client.get(DASH, headers=owner).json()["latest_acl_alert"] is True

    for mode in ("naive", "hybrid", "hybrid_wiki_graph"):
        conn.execute(
            """INSERT INTO eval_runs(public_id,dataset_id,split,mode,judge_model,status,created_by,
                      finished_at,summary_json) VALUES(%s,%s,'test',%s,'test','done',%s,now(),%s)""",
            (
                uuid4().hex,
                ds,
                mode,
                owner_id,
                json.dumps({"recall_at_5": 0.9, "acl_leak_rate": 0.0, "acl_cases": 7}),
            ),
        )
    refreshed = client.get(DASH, headers=owner).json()
    assert refreshed["latest_acl_alert"] is False
    assert len(refreshed["evaluations"]) == 4
    assert all(e["acl_cases"] == 7 and e["acl_leak_rate"] == 0.0 for e in refreshed["evaluations"])
